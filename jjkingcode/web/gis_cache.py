"""Private, atomic tile cache; unexpired entries are never evicted to bypass policy."""
from contextlib import contextmanager
import hashlib
import json
import math
import os
import re
import stat
import struct
import threading
import time
import uuid
from email.utils import parsedate_to_datetime

from jjkingcode.common.media import MediaError
from .gis_http import validate_tile
from .gis_providers import TILE_MAX_BYTES
from .workspace import Workspace

CACHE_MAX_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 4096
_RESERVATION = TILE_MAX_BYTES + 4096
_NAME = re.compile(r"^[a-f0-9]{64}\.tile$")


def cache_lifetime(headers, provider, now):
    control = headers.get("cache-control", "").lower()
    directives = {part.strip().split("=", 1)[0]: part.strip().split("=", 1)[1].strip('"') if "=" in part else "" for part in control.split(",") if part.strip()}
    if any(name in directives for name in ("no-store", "no-cache")) or headers.get("vary", "").strip() == "*":
        if provider == "osm":
            raise MediaError("OSM响应要求不缓存或重新验证，当前缓存策略不能满足，已暂停该请求", code="gis_cache_policy", status=503)
        return 0
    try:
        age = max(0, int(headers.get("age") or "0"))
        if "max-age" in directives:
            lifetime = max(0, int(directives["max-age"]) - age)
            if lifetime > 10 * 365 * 86400:
                raise MediaError("地图缓存有效期超出受管预算，未忽略上游策略", code="gis_cache_policy", status=503)
            if lifetime <= 0 and provider == "osm":
                return 86400
            return lifetime
        if headers.get("expires"):
            expires = parsedate_to_datetime(headers["expires"]).timestamp()
            origin = parsedate_to_datetime(headers["date"]).timestamp() if headers.get("date") else now
            return max(0, expires - origin - age)
    except (ValueError, TypeError, OverflowError):
        if provider == "osm":
            raise MediaError("OSM缓存头无效，未绕过上游缓存策略", code="gis_cache_policy", status=503)
        return 0
    return 7 * 86400 if provider == "osm" else 3600


class GisCache:
    def __init__(self, *, workspace=None, max_bytes=CACHE_MAX_BYTES, clock=time.time):
        self.workspace = workspace
        self.max_bytes = max_bytes
        self.clock = clock
        self.lock = threading.RLock()
        self.reserved = 0
        self._index: dict[str, tuple[int, float]] | None = None
        self._used_bytes = 0

    def _ensure_index_locked(self, fd: int) -> dict[str, tuple[int, float]]:
        if self._index is not None:
            return self._index
        idx: dict[str, tuple[int, float]] = {}
        used = 0
        now = self.clock()
        for name in os.listdir(fd):
            if not _NAME.fullmatch(name):
                raise MediaError("地图缓存目录包含未知文件，未清理或覆盖", code="gis_cache_invalid", status=503)
            try:
                metadata, _, size = self._read(fd, name)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise MediaError("地图缓存损坏，未擅自清理", code="gis_cache_invalid", status=503) from exc
            if metadata["expires_at"] <= now:
                os.unlink(name, dir_fd=fd)
            else:
                idx[name] = (size, float(metadata["expires_at"]))
                used += size
        self._index = idx
        self._used_bytes = used
        return idx

    @contextmanager
    def directory(self):
        workspace = self.workspace or Workspace()
        _, fd = workspace._directory(("gis_cache",), create=True)
        try:
            yield fd
        finally:
            os.close(fd)

    def _read(self, fd, name):
        descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 4 < info.st_size <= _RESERVATION:
                raise MediaError("地图缓存文件类型或预算无效", code="gis_cache_invalid", status=503)
            data = source.read(_RESERVATION + 1)
        length = struct.unpack(">I", data[:4])[0]
        if not 0 < length <= 4092 or 4 + length >= len(data):
            raise MediaError("地图缓存元数据无效", code="gis_cache_invalid", status=503)
        metadata = json.loads(data[4:4 + length])
        if not isinstance(metadata, dict) or type(metadata.get("expires_at")) not in {int, float} or not math.isfinite(metadata["expires_at"]):
            raise MediaError("地图缓存有效期无效", code="gis_cache_invalid", status=503)
        payload = data[4 + length:]
        if metadata["sha256"] != hashlib.sha256(payload).hexdigest():
            raise MediaError("地图缓存摘要不一致", code="gis_cache_invalid", status=503)
        validate_tile(payload, metadata["content_type"])
        return metadata, payload, info.st_size

    def get(self, key):
        if not isinstance(key, str) or not _NAME.fullmatch(key + ".tile"):
            raise MediaError("无效地图缓存标识", code="gis_cache_invalid", status=400)
        name = key + ".tile"
        with self.lock, self.directory() as fd:
            try:
                metadata, data, size = self._read(fd, name)
            except FileNotFoundError:
                if self._index is not None:
                    removed = self._index.pop(name, None)
                    if removed is not None:
                        self._used_bytes = max(0, self._used_bytes - removed[0])
                return None
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise MediaError("地图缓存损坏或不可读取", code="gis_cache_invalid", status=503) from exc
            if metadata["expires_at"] <= self.clock():
                os.unlink(name, dir_fd=fd)
                if self._index is not None:
                    removed = self._index.pop(name, None)
                    if removed is not None:
                        self._used_bytes = max(0, self._used_bytes - removed[0])
                return None
            if self._index is not None:
                prev = self._index.get(name)
                if prev is None:
                    self._index[name] = (size, float(metadata["expires_at"]))
                    self._used_bytes += size
            return data, metadata["content_type"], metadata["expires_at"]

    @contextmanager
    def reserve(self):
        with self.lock, self.directory() as fd:
            idx = self._ensure_index_locked(fd)
            now = self.clock()
            expired = [name for name, (_sz, exp) in idx.items() if exp <= now]
            for name in expired:
                size, _ = idx.pop(name)
                self._used_bytes = max(0, self._used_bytes - size)
                try:
                    os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
            used, count = self._used_bytes, len(idx)
            if used + self.reserved + _RESERVATION > self.max_bytes or count + self.reserved // _RESERVATION >= MAX_ENTRIES:
                raise MediaError("地图缓存预算不足；保留未过期瓦片，已暂停新出站请求", code="gis_cache_full", status=503)
            disk = os.fstatvfs(fd)
            if disk.f_bavail * disk.f_frsize < self.reserved + _RESERVATION + 16 * 1024 * 1024:
                raise MediaError("地图缓存磁盘空间不足，已暂停新出站请求", code="gis_cache_full", status=507)
            self.reserved += _RESERVATION
        try:
            yield
        finally:
            with self.lock:
                self.reserved -= _RESERVATION

    def put(self, key, data, mime, expires_at):
        if not isinstance(key, str) or not _NAME.fullmatch(key + ".tile") or type(expires_at) not in {int, float} or not math.isfinite(expires_at):
            raise MediaError("无效地图缓存标识或有效期", code="gis_cache_invalid", status=400)
        validate_tile(data, mime)
        if expires_at <= self.clock():
            return
        metadata = json.dumps({"expires_at": expires_at, "content_type": mime, "sha256": hashlib.sha256(data).hexdigest()}, allow_nan=False).encode()
        payload = struct.pack(">I", len(metadata)) + metadata + data
        if len(payload) > _RESERVATION:
            raise MediaError("地图缓存条目超过预算", code="gis_cache_invalid", status=503)
        with self.lock, self.directory() as fd:
            name, temporary = key + ".tile", ".tile-" + uuid.uuid4().hex
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=fd)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                # Entries are single immutable files; publication cannot leave a half pair.
                os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                os.unlink(temporary, dir_fd=fd)
                os.fsync(fd)
                if self._index is not None:
                    prev = self._index.get(name)
                    if prev is not None:
                        self._used_bytes = max(0, self._used_bytes - prev[0])
                    self._index[name] = (len(payload), float(expires_at))
                    self._used_bytes += len(payload)
            finally:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass
