"""Temporary, owner-scoped verified raster sources and bounded tile results."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import uuid

from jjkingcode.common.media import MediaError
from .gis_constants import MAX_RASTER_CACHE_BYTES, MAX_RASTER_TILE_CACHE_BYTES, RASTER_SUFFIXES

_MIN_OVERVIEW_PIXELS = 4_000_000
_MAX_OVERVIEW_RAW_BYTES = 64 * 1024 * 1024
_MAX_CONCURRENT_OVERVIEWS = 1
_MAX_CACHED_OVERVIEWS = 16


def _format_limit(limit_bytes: int) -> str:
    if limit_bytes >= 1024 * 1024 * 1024:
        return f"{max(1, limit_bytes // (1024 * 1024 * 1024))}GiB"
    if limit_bytes >= 1024 * 1024:
        return f"{max(1, limit_bytes // (1024 * 1024))}MiB"
    return f"{limit_bytes}B"


class RasterCache:
    def __init__(self, *, max_source_bytes=MAX_RASTER_CACHE_BYTES, max_tile_bytes=MAX_RASTER_TILE_CACHE_BYTES, max_overview_bytes=256 * 1024 * 1024, max_slice_bytes=512 * 1024 * 1024):
        self._temporary = tempfile.TemporaryDirectory(prefix="jjkingcode-raster-cache-")
        self.root = Path(self._temporary.name)
        os.chmod(self.root, 0o700)
        self.overviews_dir = self.root / "overviews"
        self.overviews_dir.mkdir(exist_ok=True)
        os.chmod(self.overviews_dir, 0o700)
        self.slices_dir = self.root / "slices"
        self.slices_dir.mkdir(exist_ok=True)
        os.chmod(self.slices_dir, 0o700)
        self.max_source_bytes = max_source_bytes
        self.max_tile_bytes = max_tile_bytes
        self.max_overview_bytes = max_overview_bytes
        self.max_slice_bytes = max_slice_bytes
        self._sources = OrderedDict()
        self._source_bytes = 0
        self._tiles = OrderedDict()
        self._tile_bytes = 0
        self._overviews: OrderedDict[str, dict] = OrderedDict()
        self._overview_bytes = 0
        self._overviews_building: set[str] = set()
        self._slices: OrderedDict[str, dict] = OrderedDict()
        self._slice_bytes = 0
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
    def source(self, key, *, size_bytes, sha256, opener, suffix: str = ".tif"):
        safe_suffix = suffix.lower() if isinstance(suffix, str) and suffix.lower() in RASTER_SUFFIXES else ".tif"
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
                        final_path = self.root / f"{token}{safe_suffix}"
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

    def _get_overview_locked(self, token: str) -> Path | None:
        entry = self._overviews.get(token)
        if entry is not None and entry["path"].is_file():
            self._overviews.move_to_end(token)
            return entry["path"]
        if entry is not None:
            self._overviews.pop(token)
            self._overview_bytes -= entry["size"]
        return None

    def get_overview(self, key) -> Path | None:
        token = self._token(["ovr", key])
        with self._lock:
            return self._get_overview_locked(token)

    def _build_overview_file(self, token: str, source_path: Path, pixels: int) -> Path | None:
        staging = self.overviews_dir / f".{token}.{uuid.uuid4().hex[:8]}.part.tif"
        final_path = self.overviews_dir / f"{token}.ovr.tif"
        try:
            import numpy as np
            import rasterio
            from rasterio.enums import MaskFlags, Resampling
            from rasterio.transform import from_bounds

            def source_version():
                info = source_path.stat()
                return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

            version_before = source_version()
            with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF",
                              GDAL_VRT_ENABLE_PYTHON="NO", GDAL_TIFF_INTERNAL_MASK=True):
                with rasterio.open(source_path, "r", sharing=False) as ds:
                    if ds.crs is None or all(bool(ds.overviews(b)) for b in range(1, ds.count + 1)):
                        return None
                    if not (ds.transform.b == 0 and ds.transform.d == 0 and ds.transform.e < 0):
                        return None
                    max_dim = 2048 if pixels <= 100_000_000 else 1024
                    budget = min(self.max_overview_bytes, _MAX_OVERVIEW_RAW_BYTES)
                    bytes_per_pixel = ds.count * np.dtype(ds.dtypes[0]).itemsize
                    scale = min(1.0, max_dim / max(ds.width, ds.height),
                                math.sqrt(budget / (ds.width * ds.height * bytes_per_pixel)))
                    if scale >= 0.9:
                        return None
                    ow = max(1, int(ds.width * scale))
                    oh = max(1, int(ds.height * scale))
                    if ow * oh * bytes_per_pixel > budget:
                        return None
                    try:
                        colormap = ds.colormap(1)
                    except ValueError:
                        colormap = None
                    is_discrete = bool(colormap) or (ds.dtypes[0] in {"uint8", "int8"} and ds.count == 1)
                    resamp = Resampling.nearest if is_discrete else Resampling.average
                    prof = {
                        "driver": "GTiff",
                        "tiled": True,
                        "blockxsize": min(256, max(16, (ow + 15) // 16 * 16)),
                        "blockysize": min(256, max(16, (oh + 15) // 16 * 16)),
                        "compress": "DEFLATE",
                        "interleave": "band",
                        "width": ow,
                        "height": oh,
                        "count": ds.count,
                        "dtype": ds.dtypes[0],
                        "crs": ds.crs,
                        "transform": from_bounds(*ds.bounds, ow, oh),
                        "nodata": ds.nodata,
                    }
                    with rasterio.open(staging, "w", **prof) as dst:
                        for band in ds.indexes:
                            dst.write(ds.read(band, out_shape=(oh, ow), resampling=resamp), band)
                        dst.scales = ds.scales
                        dst.offsets = ds.offsets
                        dst.colorinterp = ds.colorinterp
                        if colormap:
                            dst.write_colormap(1, colormap)
                        if any(MaskFlags.per_dataset in flags and MaskFlags.alpha not in flags
                               for flags in ds.mask_flag_enums):
                            dst.write_mask(ds.dataset_mask(out_shape=(oh, ow), resampling=Resampling.nearest))
                        levels = [lv for lv in (2, 4, 8) if ow // lv >= 16 and oh // lv >= 16]
                        if levels:
                            dst.build_overviews(levels, resamp)
            if source_version() != version_before:
                return None
            ovr_size = staging.stat().st_size
            if not 0 < ovr_size <= self.max_overview_bytes:
                return None
            os.chmod(staging, 0o444)
            with self._lock:
                if not self.overviews_dir.is_dir():
                    return None
                while self._overviews and (self._overview_bytes + ovr_size > self.max_overview_bytes
                                           or len(self._overviews) >= _MAX_CACHED_OVERVIEWS):
                    _, evicted = self._overviews.popitem(last=False)
                    self._overview_bytes -= evicted["size"]
                    evicted["path"].unlink(missing_ok=True)
                os.replace(staging, final_path)
                self._overviews[token] = {"path": final_path, "size": ovr_size}
                self._overview_bytes += ovr_size
            return final_path
        except Exception:
            return None  # The raster worker can render without a cached overview.
        finally:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
            finally:
                with self._lock:
                    self._overviews_building.discard(token)

    def ensure_overview(self, key, source_path: Path, *, pixels: int, sync: bool = False) -> Path | None:
        if pixels <= _MIN_OVERVIEW_PIXELS or self.max_overview_bytes <= 0:
            return None
        token = self._token(["ovr", key])
        with self._lock:
            existing = self._get_overview_locked(token)
            if existing is not None:
                return existing
            if (not self.overviews_dir.is_dir() or token in self._overviews_building
                    or len(self._overviews_building) >= _MAX_CONCURRENT_OVERVIEWS):
                return None
            self._overviews_building.add(token)

        if sync:
            return self._build_overview_file(token, source_path, pixels)
        thread = threading.Thread(
            target=self._build_overview_file,
            args=(token, source_path, pixels),
            daemon=True,
        )
        try:
            thread.start()
        except RuntimeError:
            with self._lock:
                self._overviews_building.discard(token)
        return None

    def get_or_build_slice(self, key, source_path: Path, *, variable: str | None = None, time_index: int = 0) -> tuple[Path, dict]:
        from .temporal_raster import materialize_slice_geotiff

        token = self._token(["slice", key, variable or "", int(time_index)])
        with self._lock:
            existing = self._slices.get(token)
            if existing is not None and existing["path"].is_file():
                self._slices.move_to_end(token)
                return existing["path"], existing["meta"]
            if existing is not None:
                self._slices.pop(token, None)
                self._slice_bytes -= existing["size"]

        try:
            slice_path, meta = materialize_slice_geotiff(
                source_path,
                self.slices_dir,
                token,
                variable=variable,
                time_index=time_index,
            )
        except ValueError as exc:
            raise MediaError(str(exc), code="invalid_raster", status=422) from exc
        except Exception as exc:
            raise MediaError(f"无法读取时空栅格切片：{exc}", code="invalid_raster", status=422) from exc

        slice_size = slice_path.stat().st_size
        with self._lock:
            if not self.slices_dir.exists():
                try:
                    os.unlink(slice_path)
                except FileNotFoundError:
                    pass
                return slice_path, meta
            while self._slices and (self._slice_bytes + slice_size > self.max_slice_bytes or len(self._slices) >= 64):
                _, evicted = self._slices.popitem(last=False)
                self._slice_bytes -= evicted["size"]
                try:
                    os.unlink(evicted["path"])
                except FileNotFoundError:
                    pass
            self._slices[token] = {"path": slice_path, "size": slice_size, "meta": meta}
            self._slice_bytes += slice_size
        return slice_path, meta

    def close(self):
        with self._lock:
            self._sources.clear()
            self._tiles.clear()
            self._overviews.clear()
            self._overviews_building.clear()
            self._slices.clear()
            self._source_bytes = self._tile_bytes = self._overview_bytes = self._slice_bytes = 0
            self._temporary.cleanup()
