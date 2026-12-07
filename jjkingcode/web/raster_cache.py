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
    def __init__(self, *, max_source_bytes=MAX_RASTER_CACHE_BYTES, max_tile_bytes=MAX_RASTER_TILE_CACHE_BYTES, max_overview_bytes=256 * 1024 * 1024):
        self._temporary = tempfile.TemporaryDirectory(prefix="jjkingcode-raster-cache-")
        self.root = Path(self._temporary.name)
        os.chmod(self.root, 0o700)
        self.overviews_dir = self.root / "overviews"
        self.overviews_dir.mkdir(exist_ok=True)
        os.chmod(self.overviews_dir, 0o700)
        self.max_source_bytes = max_source_bytes
        self.max_tile_bytes = max_tile_bytes
        self.max_overview_bytes = max_overview_bytes
        self._sources = OrderedDict()
        self._source_bytes = 0
        self._tiles = OrderedDict()
        self._tile_bytes = 0
        self._overviews: OrderedDict[str, dict] = OrderedDict()
        self._overview_bytes = 0
        self._overviews_building: set[str] = set()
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

    def get_overview(self, key) -> Path | None:
        token = self._token(["ovr", key])
        with self._lock:
            entry = self._overviews.get(token)
            if entry is not None and entry["path"].is_file():
                self._overviews.move_to_end(token)
                return entry["path"]
            if entry is not None:
                self._overviews.pop(token, None)
                self._overview_bytes -= entry["size"]
            return None

    def _build_overview_file(self, token: str, source_path: Path, pixels: int) -> Path | None:
        try:
            import rasterio
            from rasterio.enums import Resampling
            from rasterio.transform import from_bounds
        except ImportError:
            with self._lock:
                self._overviews_building.discard(token)
            return None

        staging = self.overviews_dir / f".{token}.{uuid.uuid4().hex[:8]}.part.tif"
        final_path = self.overviews_dir / f"{token}.ovr.tif"
        try:
            with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF"):
                with rasterio.open(source_path, "r", sharing=False) as ds:
                    if ds.crs is None or all(bool(ds.overviews(b)) for b in range(1, ds.count + 1)):
                        return None
                    if not (ds.transform.b == 0 and ds.transform.d == 0 and ds.transform.e < 0):
                        return None
                    max_dim = 2048 if pixels <= 100_000_000 else 1024
                    scale = min(1.0, max_dim / max(ds.width, ds.height))
                    if scale >= 0.9:
                        return None
                    ow = max(1, int(round(ds.width * scale)))
                    oh = max(1, int(round(ds.height * scale)))
                    is_discrete = ds.dtypes[0] in {"uint8", "int8"} and ds.count == 1
                    try:
                        if bool(ds.colormap(1)):
                            is_discrete = True
                    except Exception:
                        pass
                    resamp = Resampling.nearest if is_discrete else Resampling.average
                    data = ds.read(out_shape=(ds.count, oh, ow), resampling=resamp)
                    prof = {
                        "driver": "GTiff",
                        "tiled": True,
                        "blockxsize": min(256, max(16, (ow + 15) // 16 * 16)),
                        "blockysize": min(256, max(16, (oh + 15) // 16 * 16)),
                        "compress": "DEFLATE",
                        "width": ow,
                        "height": oh,
                        "count": ds.count,
                        "dtype": ds.dtypes[0],
                        "crs": ds.crs,
                        "transform": from_bounds(*ds.bounds, ow, oh),
                        "nodata": ds.nodata,
                    }
                    with rasterio.open(staging, "w", **prof) as dst:
                        dst.write(data)
                        dst.scales = ds.scales
                        dst.offsets = ds.offsets
                        levels = [lv for lv in (2, 4, 8) if ow // lv >= 16 and oh // lv >= 16]
                        if levels:
                            dst.build_overviews(levels, resamp)
            os.chmod(staging, 0o444)
            os.replace(staging, final_path)
            ovr_size = final_path.stat().st_size
            with self._lock:
                if not self.overviews_dir.exists():
                    try:
                        os.unlink(final_path)
                    except FileNotFoundError:
                        pass
                    return None
                while self._overviews and (self._overview_bytes + ovr_size > self.max_overview_bytes or len(self._overviews) >= 16):
                    _, evicted = self._overviews.popitem(last=False)
                    self._overview_bytes -= evicted["size"]
                    try:
                        os.unlink(evicted["path"])
                    except FileNotFoundError:
                        pass
                self._overviews[token] = {"path": final_path, "size": ovr_size}
                self._overview_bytes += ovr_size
            return final_path
        except Exception:
            try:
                os.unlink(staging)
            except FileNotFoundError:
                pass
            return None
        finally:
            with self._lock:
                self._overviews_building.discard(token)

    def ensure_overview(self, key, source_path: Path, *, pixels: int, sync: bool = False) -> Path | None:
        if pixels <= 4_000_000:
            return None
        token = self._token(["ovr", key])
        with self._lock:
            existing = self._overviews.get(token)
            if existing is not None and existing["path"].is_file():
                self._overviews.move_to_end(token)
                return existing["path"]
            if token in self._overviews_building:
                return None
            self._overviews_building.add(token)

        if sync:
            return self._build_overview_file(token, source_path, pixels)
        thread = threading.Thread(
            target=self._build_overview_file,
            args=(token, source_path, pixels),
            daemon=True,
        )
        thread.start()
        return None

    def close(self):
        with self._lock:
            self._sources.clear()
            self._tiles.clear()
            self._overviews.clear()
            self._overviews_building.clear()
            self._source_bytes = self._tile_bytes = self._overview_bytes = 0
            self._temporary.cleanup()
