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
from jjkingcode.common.raster_formats import is_srtm_hgt_meta, normalize_srtm_hgt_name
from .gis_constants import MAX_RASTER_CACHE_BYTES, MAX_RASTER_TILE_CACHE_BYTES, RASTER_SUFFIXES
from .tile_cache import ByteLruCache

_MIN_OVERVIEW_PIXELS = 4_000_000
_MAX_OVERVIEW_RAW_BYTES = 64 * 1024 * 1024
_MAX_CONCURRENT_OVERVIEWS = 1
_MAX_CACHED_OVERVIEWS = 128
_DEFAULT_PERSISTENT_OVERVIEW_BYTES = 512 * 1024 * 1024
_MAX_SKIP_OVERVIEWS = 512


def default_persistent_overview_dir() -> Path:
    configured = os.environ.get("JJKINGCODE_RASTER_CACHE_DIR", "").strip()
    if configured:
        return Path(configured) / "overviews"
    return Path.home() / ".jjkingcode" / "raster_cache" / "overviews"


def _format_limit(limit_bytes: int) -> str:
    if limit_bytes >= 1024 * 1024 * 1024:
        return f"{max(1, limit_bytes // (1024 * 1024 * 1024))}GiB"
    if limit_bytes >= 1024 * 1024:
        return f"{max(1, limit_bytes // (1024 * 1024))}MiB"
    return f"{limit_bytes}B"


class RasterCache:
    def __init__(
        self,
        *,
        max_source_bytes=MAX_RASTER_CACHE_BYTES,
        max_tile_bytes=MAX_RASTER_TILE_CACHE_BYTES,
        max_overview_bytes=_DEFAULT_PERSISTENT_OVERVIEW_BYTES,
        max_slice_bytes=512 * 1024 * 1024,
        overview_dir: Path | None = None,
    ):
        self._temporary = tempfile.TemporaryDirectory(prefix="jjkingcode-raster-cache-")
        self.root = Path(self._temporary.name)
        os.chmod(self.root, 0o700)
        self._persistent_overviews = overview_dir is not None
        if overview_dir is not None:
            self.overviews_dir = Path(overview_dir)
            self.overviews_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.overviews_dir, 0o700)
        else:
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
        self._tile_cache = ByteLruCache(max_tile_bytes)
        self._overviews: OrderedDict[str, dict] = OrderedDict()
        self._overview_bytes = 0
        self._overviews_building: set[str] = set()
        self._overview_skip: OrderedDict[str, float] = OrderedDict()
        self._slices: OrderedDict[str, dict] = OrderedDict()
        self._slice_bytes = 0
        self._lock = threading.RLock()
        if self._persistent_overviews:
            self._load_persistent_overviews()

    @staticmethod
    def _token(key):
        return hashlib.sha256(json.dumps(key, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    def _remove_source(self, token, entry):
        self._sources.pop(token, None)
        self._source_bytes -= entry["size"]
        path = entry["path"]
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        if path.parent != self.root:
            shutil.rmtree(path.parent, ignore_errors=True)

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
    def source(self, key, *, size_bytes, sha256, opener, suffix: str = ".tif", filename: str | None = None):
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
                        if safe_suffix == ".hgt" and filename and is_srtm_hgt_meta(filename, size_bytes):
                            subdir = self.root / token
                            subdir.mkdir(exist_ok=True)
                            os.chmod(subdir, 0o700)
                            final_path = subdir / normalize_srtm_hgt_name(filename)
                        else:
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
        return self._tile_cache.get(key)

    def save_tile(self, key, data):
        self._tile_cache.put(key, data)

    def _load_persistent_overviews(self) -> None:
        if not self.overviews_dir.is_dir():
            return
        entries: list[tuple[int, str, Path, int]] = []
        for path in self.overviews_dir.iterdir():
            if path.name.startswith(".") and path.name.endswith(".part.tif"):
                path.unlink(missing_ok=True)
                continue
            if not path.is_file() or not path.name.endswith(".ovr.tif"):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            token = path.name[:-len(".ovr.tif")]
            entries.append((st.st_mtime_ns, token, path, st.st_size))
        entries.sort(key=lambda item: (item[0], item[1]))
        for _mtime, token, path, size in entries:
            self._overviews[token] = {"path": path, "size": size}
            self._overview_bytes += size
        while self._overviews and (
            self._overview_bytes > self.max_overview_bytes or len(self._overviews) > _MAX_CACHED_OVERVIEWS
        ):
            _, evicted = self._overviews.popitem(last=False)
            self._overview_bytes -= evicted["size"]
            evicted["path"].unlink(missing_ok=True)

    def _record_overview_skip(self, token: str) -> None:
        with self._lock:
            self._overview_skip[token] = time.monotonic()
            self._overview_skip.move_to_end(token)
            while len(self._overview_skip) > _MAX_SKIP_OVERVIEWS:
                self._overview_skip.popitem(last=False)

    def _get_overview_locked(self, token: str) -> Path | None:
        entry = self._overviews.get(token)
        if entry is not None and entry["path"].is_file():
            self._overviews.move_to_end(token)
            if self._persistent_overviews:
                try:
                    os.utime(entry["path"], None)
                except OSError:
                    pass
            return entry["path"]
        if entry is not None:
            self._overviews.pop(token)
            self._overview_bytes -= entry["size"]
        return None

    def get_overview(self, key) -> Path | None:
        token = self._token(["ovr-v2", key])
        with self._lock:
            return self._get_overview_locked(token)

    def overview_status(self, key) -> dict[str, bool]:
        token = self._token(["ovr-v2", key])
        with self._lock:
            ready = self._get_overview_locked(token) is not None
            building = token in self._overviews_building
            return {"building": building, "ready": ready}

    def _build_overview_file(self, token: str, source_path: Path, pixels: int) -> Path | None:
        staging = self.overviews_dir / f".{token}.{uuid.uuid4().hex[:8]}.part.tif"
        final_path = self.overviews_dir / f"{token}.ovr.tif"
        try:
            import numpy as np
            import rasterio
            from rasterio.enums import MaskFlags, Resampling
            from rasterio.transform import from_bounds
            from rasterio.windows import Window

            def source_version():
                info = source_path.stat()
                return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

            version_before = source_version()
            with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF",
                              GDAL_VRT_ENABLE_PYTHON="NO", GDAL_TIFF_INTERNAL_MASK=True):
                with rasterio.open(source_path, "r", sharing=False) as ds:
                    real_pixels = ds.width * ds.height
                    if real_pixels <= _MIN_OVERVIEW_PIXELS or ds.crs is None or all(bool(ds.overviews(b)) for b in range(1, ds.count + 1)):
                        self._record_overview_skip(token)
                        return None
                    if not (ds.transform.b == 0 and ds.transform.d == 0 and ds.transform.e < 0):
                        self._record_overview_skip(token)
                        return None
                    norm_nodata = {("nan" if (isinstance(v, float) and math.isnan(v)) else v) for v in ds.nodatavals}
                    if len(set(ds.dtypes)) > 1 or len(norm_nodata) > 1:
                        self._record_overview_skip(token)
                        return None
                    max_dim = 2048
                    budget = min(self.max_overview_bytes, _MAX_OVERVIEW_RAW_BYTES)
                    bytes_per_pixel = ds.count * np.dtype(ds.dtypes[0]).itemsize
                    scale = min(1.0, max_dim / max(ds.width, ds.height),
                                math.sqrt(budget / (ds.width * ds.height * bytes_per_pixel)))
                    if scale >= 0.9:
                        self._record_overview_skip(token)
                        return None
                    ow = max(1, int(ds.width * scale))
                    oh = max(1, int(ds.height * scale))
                    if ow * oh * bytes_per_pixel > budget:
                        self._record_overview_skip(token)
                        return None
                    try:
                        colormap = ds.colormap(1)
                    except ValueError:
                        colormap = None
                    is_discrete = bool(colormap) or (ds.dtypes[0] in {"uint8", "int8"} and ds.count == 1)
                    resamp = Resampling.nearest if is_discrete else Resampling.average
                    has_internal_mask = any(
                        MaskFlags.per_dataset in flags and MaskFlags.alpha not in flags
                        for flags in ds.mask_flag_enums
                    )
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
                        is_strip = not ds.profile.get("tiled") and ds.block_shapes[0][0] <= 16
                        if is_strip and ds.height > oh * 2:
                            ys = np.linspace(0, ds.height - 1, oh, dtype=int)
                            buf = np.empty((ds.count, oh, ow), dtype=ds.dtypes[0])
                            mask_buf = np.empty((oh, ow), dtype=np.uint8) if has_internal_mask else None
                            for row_idx, y_src in enumerate(ys):
                                win_row = Window(0, int(y_src), ds.width, 1)
                                buf[:, row_idx, :] = ds.read(
                                    window=win_row,
                                    out_shape=(ds.count, 1, ow),
                                    resampling=Resampling.nearest,
                                )[:, 0, :]
                                if mask_buf is not None:
                                    mask_buf[row_idx, :] = ds.dataset_mask(
                                        window=win_row,
                                        out_shape=(1, ow),
                                        resampling=Resampling.nearest,
                                    )[0, :]
                            dst.write(buf)
                            if mask_buf is not None:
                                dst.write_mask(mask_buf)
                        else:
                            bh, bw = ds.block_shapes[0]
                            total_blocks = ((ds.height + bh - 1) // bh) * ((ds.width + bw - 1) // bw) * ds.count
                            read_resamp = Resampling.nearest if total_blocks > 2048 else resamp
                            dst.write(ds.read(out_shape=(ds.count, oh, ow), resampling=read_resamp))
                            if has_internal_mask:
                                dst.write_mask(ds.dataset_mask(out_shape=(oh, ow), resampling=Resampling.nearest))
                        dst.scales = ds.scales
                        dst.offsets = ds.offsets
                        dst.colorinterp = ds.colorinterp
                        if colormap:
                            dst.write_colormap(1, colormap)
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
        token = self._token(["ovr-v2", key])
        with self._lock:
            existing = self._get_overview_locked(token)
            if existing is not None:
                return existing
            if token in self._overview_skip:
                return None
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
            self._tile_cache.clear()
            self._overviews.clear()
            self._overviews_building.clear()
            self._overview_skip.clear()
            self._slices.clear()
            self._source_bytes = self._overview_bytes = self._slice_bytes = 0
            self._temporary.cleanup()
