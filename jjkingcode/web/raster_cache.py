"""Temporary, owner-scoped verified raster sources and bounded tile results."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import uuid

from jjkingcode.common.media import MediaError
from .gis_constants import MAX_RASTER_CACHE_BYTES, MAX_RASTER_TILE_CACHE_BYTES


def _format_limit(limit_bytes: int) -> str:
    if limit_bytes >= 1024 * 1024 * 1024:
        return f"{max(1, limit_bytes // (1024 * 1024 * 1024))}GiB"
    if limit_bytes >= 1024 * 1024:
        return f"{max(1, limit_bytes // (1024 * 1024))}MiB"
    return f"{limit_bytes}B"


class RasterCache:
    def __init__(self, *, max_source_bytes=MAX_RASTER_CACHE_BYTES, max_tile_bytes=MAX_RASTER_TILE_CACHE_BYTES):
        self._temporary = tempfile.TemporaryDirectory(prefix="jjkingcode-raster-cache-")
        self.root = Path(self._temporary.name)
        os.chmod(self.root, 0o700)
        self.max_source_bytes = max_source_bytes
        self.max_tile_bytes = max_tile_bytes
        self._sources = OrderedDict()
        self._source_bytes = 0
        self._tiles = OrderedDict()
        self._tile_bytes = 0
        self._lock = threading.RLock()

    @staticmethod
    def _token(key):
        return hashlib.sha256(json.dumps(key, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    def _remove_source(self, token, entry):
        self._sources.pop(token, None)
        self._source_bytes -= entry["size"]
        try:
            os.unlink(entry["path"])
        except FileNotFoundError:
            pass

    def _expire(self, now):
        for token, entry in list(self._sources.items()):
            if not entry["active"] and now - entry["last"] > 600:
                self._remove_source(token, entry)

    def _reserve(self, size):
        for token, entry in list(self._sources.items()):
            if self._source_bytes + size <= self.max_source_bytes and len(self._sources) < 32:
                break
            if not entry["active"]:
                self._remove_source(token, entry)
        if self._source_bytes + size > self.max_source_bytes or len(self._sources) >= 32:
            raise MediaError("栅格临时缓存预算已满，请稍后重试", code="raster_cache_busy", status=503)
        try:
            free = shutil.disk_usage(self.root).free
        except OSError as exc:
            raise MediaError("栅格临时缓存不可用", code="raster_cache_unavailable", status=503) from exc
        if free < size + 16 * 1024 * 1024:
            raise MediaError("栅格临时缓存磁盘空间不足", code="raster_cache_full", status=507)

    @contextmanager
    def source(self, key, *, size_bytes, sha256, opener):
        if size_bytes <= 0:
            raise MediaError("GeoTIFF文件为空", code="invalid_raster", status=422)
        if size_bytes > self.max_source_bytes:
            raise MediaError(f"GeoTIFF超过{_format_limit(self.max_source_bytes)}栅格缓存预算", code="raster_too_large", status=413)
        token = self._token(key)
        entry = None
        with self._lock:
            now = time.monotonic()
            self._expire(now)
            existing = self._sources.get(token)
            if existing is not None:
                existing["active"] += 1
                existing["last"] = now
                self._sources.move_to_end(token)
                entry = existing

        if entry is None:
            staging = self.root / f".{token}.{uuid.uuid4().hex[:8]}.part"
            source = opener()
            checksum, total = hashlib.sha256(), 0
            try:
                descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except Exception:
                source.close()
                raise
            try:
                with source, os.fdopen(descriptor, "wb") as output:
                    while data := source.read(512 * 1024):
                        total += len(data)
                        if total > size_bytes:
                            raise MediaError("栅格文件大小已变化，未缓存", code="input_version_conflict", status=409)
                        checksum.update(data)
                        output.write(data)
                    if total != size_bytes or checksum.hexdigest() != sha256:
                        raise MediaError("栅格文件版本校验失败，未缓存", code="input_version_conflict", status=409)
                    output.flush()
                    os.fchmod(output.fileno(), 0o400)
                    os.fsync(output.fileno())
                with self._lock:
                    now = time.monotonic()
                    self._expire(now)
                    existing = self._sources.get(token)
                    if existing is not None:
                        try:
                            os.unlink(staging)
                        except FileNotFoundError:
                            pass
                        existing["active"] += 1
                        existing["last"] = now
                        self._sources.move_to_end(token)
                        entry = existing
                    else:
                        self._reserve(total)
                        final_path = self.root / f"{token}.tif"
                        os.replace(staging, final_path)
                        entry = {"path": final_path, "size": total, "active": 1, "last": now}
                        self._sources[token] = entry
                        self._source_bytes += total
            except Exception:
                try:
                    os.unlink(staging)
                except FileNotFoundError:
                    pass
                raise

        try:
            yield entry["path"]
        finally:
            with self._lock:
                current = self._sources.get(token)
                if current is entry:
                    current["active"] -= 1
                    current["last"] = time.monotonic()

    def tile(self, key):
        with self._lock:
            value = self._tiles.get(key)
            if value is not None:
                self._tiles.move_to_end(key)
            return value

    def save_tile(self, key, data):
        if len(data) > 1024 * 1024 or len(data) > self.max_tile_bytes:
            return
        with self._lock:
            previous = self._tiles.pop(key, None)
            if previous is not None:
                self._tile_bytes -= len(previous)
            while self._tiles and self._tile_bytes + len(data) > self.max_tile_bytes:
                _, removed = self._tiles.popitem(last=False)
                self._tile_bytes -= len(removed)
            self._tiles[key] = data
            self._tile_bytes += len(data)

    def close(self):
        with self._lock:
            self._sources.clear()
            self._tiles.clear()
            self._source_bytes = self._tile_bytes = 0
            self._temporary.cleanup()
