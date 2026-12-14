"""Inspect and render one local TIFF in a bounded, disposable GIS process."""
from __future__ import annotations

import atexit
import base64
from collections import OrderedDict
import io
import json
import math
import os
from pathlib import Path
import struct
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
_user_site = os.environ.get("JJKINGCODE_USER_SITE", "").strip()
if _user_site and Path(_user_site).is_dir() and _user_site not in sys.path:
    sys.path.append(_user_site)

from jjkingcode.common.raster_display import alpha_policy, calibrate, continuous_rgb, rgba_with_mask  # noqa: E402
from jjkingcode.common.raster_formats import (  # noqa: E402
    has_jp2_magic,
    has_tiff_magic,
    is_aaigrid_header,
    is_srtm_hgt_meta,
    is_usgs_dem_header,
)
from jjkingcode.web.gis_constants import (  # noqa: E402
    DIRECT_RASTER_SUFFIXES,
    MAX_ASCII_DEM_BYTES,
    MAX_MAP_ZOOM,
    MAX_RASTER_CACHE_BYTES,
    MAX_RASTER_PIXELS,
    MAX_RASTER_REQUEST_BYTES,
    MAX_RASTER_SOURCE_BYTES,
)

_RasterFileKey = tuple[str, int, int, int, int]
_QUANTILE_CACHE: OrderedDict[tuple[object, ...], object] = OrderedDict()
_QUANTILE_CACHE_MAX = 64
_OVERVIEW_CACHE: OrderedDict[tuple[_RasterFileKey, int], object] = OrderedDict()
_OVERVIEW_CACHE_MAX = 24
_DATASET_CACHE: OrderedDict[_RasterFileKey, object] = OrderedDict()
_DATASET_CACHE_MAX = 8
SPARSE_INSPECT_PIXEL_THRESHOLD = 4_000_000
NATIVE_TILE_PIXEL_THRESHOLD = 20_000_000
MAX_VRT_BYTES = 4 * 1024 * 1024
_RGB_STRETCH_MODES = frozenset({"native", "per_channel", "shared", "fixed"})


def _close_cached_datasets() -> None:
    while _DATASET_CACHE:
        _, ds = _DATASET_CACHE.popitem(last=False)
        try:
            ds.close()
        except Exception:
            pass


atexit.register(_close_cached_datasets)


def _file_key(path: Path) -> _RasterFileKey:
    st = path.stat()
    return str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


def _open_cached_dataset(path: Path, rasterio, *, key: _RasterFileKey | None = None):
    if key is None:
        key = _file_key(path)
    cached = _DATASET_CACHE.get(key)
    if cached is not None and not getattr(cached, "closed", False):
        _DATASET_CACHE.move_to_end(key)
        return cached
    if cached is not None:
        _DATASET_CACHE.pop(key, None)

    for existing_key in [k for k in _DATASET_CACHE if k[0] == str(path)]:
        old_ds = _DATASET_CACHE.pop(existing_key, None)
        if old_ds is not None:
            try:
                old_ds.close()
            except Exception:
                pass

    ds = rasterio.open(path, "r", sharing=False)
    try:
        _validate_dataset(ds)
    except Exception:
        try:
            ds.close()
        except Exception:
            pass
        raise
    while len(_DATASET_CACHE) >= _DATASET_CACHE_MAX:
        _, evicted = _DATASET_CACHE.popitem(last=False)
        try:
            evicted.close()
        except Exception:
            pass
    _DATASET_CACHE[key] = ds
    return ds


def _has_colormap(dataset, band_num: int) -> bool:
    try:
        return bool(dataset.colormap(band_num))
    except Exception:
        return False


def _is_continuous_resampling(dataset, band_numbers: list[int]) -> bool:
    for number in band_numbers:
        if _has_colormap(dataset, number):
            return False
    if len(band_numbers) == 1:
        idx = band_numbers[0] - 1
        if (
            dataset.dtypes[idx] in {"uint8", "int8"}
            and dataset.scales[idx] == 1.0
            and dataset.offsets[idx] == 0.0
        ):
            return False
    return True


class RasterFailure(Exception):
    def __init__(self, message: str, code: str = "invalid_raster", status: int = 422):
        self.message, self.code, self.status = message, code, status


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise RasterFailure("GeoTIFF包含非有限空间元数据")
    return number


MAX_TILE_ZOOM = MAX_MAP_ZOOM


def _is_tiled(dataset) -> bool:
    return bool(dataset.profile.get("tiled"))


def _xml_local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def validate_safe_vrt(vrt_path: Path, allowed_root: Path | None) -> None:
    """Validate a local project VRT: disallow external/virtual URLs, symlinks, pixel functions, and root escapes."""
    from defusedxml.ElementTree import fromstring

    if allowed_root is None or not allowed_root.is_dir():
        raise RasterFailure("VRT 虚拟栅格仅允许在项目工作区内读取本地源影像", "unsafe_vrt", 422)
    root_resolved = allowed_root.resolve()
    try:
        if vrt_path.stat().st_size > MAX_VRT_BYTES:
            raise RasterFailure("VRT 文件体积超过安全限制", "raster_too_large", 413)
        with vrt_path.open("rb") as fh:
            raw_bytes = fh.read(MAX_VRT_BYTES + 1)
    except OSError as exc:
        raise RasterFailure("VRT 文件不可读取", "invalid_raster", 422) from exc
    if len(raw_bytes) > MAX_VRT_BYTES:
        raise RasterFailure("VRT 文件体积超过安全限制", "raster_too_large", 413)
    try:
        doc = fromstring(raw_bytes, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except Exception as exc:
        raise RasterFailure(f"VRT XML 解析失败：{exc}", "unsafe_vrt", 422) from exc
    if _xml_local_tag(doc.tag) != "VRTDataset":
        raise RasterFailure("文件不是有效的 GDAL VRTDataset", "invalid_raster", 422)

    source_count = 0
    for elem in doc.iter():
        ltag = _xml_local_tag(elem.tag)
        if ltag in {"PixelFunctionType", "PixelFunctionLanguage", "PixelFunctionCode", "PixelFunctionArguments"}:
            raise RasterFailure("出于安全限制，不支持包含 PixelFunction 的 VRT 栅格", "unsafe_vrt", 422)
        if elem.attrib.get("subClass") == "VRTDerivedRasterBand":
            raise RasterFailure("出于安全限制，不支持 VRTDerivedRasterBand", "unsafe_vrt", 422)
        if ltag == "SourceFilename":
            source_count += 1
            if source_count > 256:
                raise RasterFailure("VRT 引用源影像数量超过安全限制", "unsafe_vrt", 422)
            text = (elem.text or "").strip()
            low = text.lower()
            if not text or "://" in low or low.startswith("/vsi"):
                raise RasterFailure("VRT 不允许引用远程 URL 或 GDAL 虚拟文件系统路径", "unsafe_vrt", 422)
            rel_flag = elem.attrib.get("relativeToVRT", "0") == "1"
            cand = (vrt_path.parent / text) if rel_flag else Path(text)
            if not rel_flag and not cand.is_absolute():
                raise RasterFailure("VRT 非相对路径必须为绝对路径或设置 relativeToVRT='1'", "unsafe_vrt", 422)
            try:
                resolved = cand.resolve()
            except OSError as exc:
                raise RasterFailure("VRT 引用的源影像路径无效", "unsafe_vrt", 422) from exc
            if resolved != root_resolved and root_resolved not in resolved.parents:
                raise RasterFailure("VRT 不允许引用项目目录之外的影像文件", "unsafe_vrt", 422)
            # Check no symlink along segments inside root_resolved
            rel_parts = resolved.relative_to(root_resolved).parts
            cur = root_resolved
            for part in rel_parts:
                cur = cur / part
                if cur.is_symlink():
                    raise RasterFailure("VRT 不允许通过符号链接访问源文件", "unsafe_vrt", 422)
            if not resolved.is_file():
                raise RasterFailure(f"VRT 引用的源影像不存在：{text}", "invalid_raster", 422)


def _validate_sibling_prj(path: Path, allowed_root: Path | None) -> None:
    if allowed_root is None or not allowed_root.is_dir():
        return
    root_resolved = allowed_root.resolve()
    for ext in (".prj", ".PRJ"):
        cand = path.with_suffix(ext)
        if not cand.exists() and not cand.is_symlink():
            continue
        if cand.is_symlink():
            raise RasterFailure("ASCII Grid 伴随 .prj 文件不允许为符号链接", "unsafe_vrt", 422)
        try:
            resolved = cand.resolve()
        except OSError as exc:
            raise RasterFailure("ASCII Grid 伴随 .prj 文件路径无效", "invalid_raster", 422) from exc
        if resolved != root_resolved and root_resolved not in resolved.parents:
            raise RasterFailure("ASCII Grid 伴随 .prj 文件不允许超出项目目录", "unsafe_vrt", 422)


def _path(value, *, allowed_root: str | None = None):
    if not isinstance(value, str):
        raise RasterFailure("栅格输入无效")
    path = Path(value)
    suffix = path.suffix.lower()
    if suffix not in DIRECT_RASTER_SUFFIXES:
        raise RasterFailure("栅格输入无效")
    try:
        info = path.lstat()
    except OSError as exc:
        raise RasterFailure("栅格文件不可用") from exc
    import stat
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_RASTER_SOURCE_BYTES:
        raise RasterFailure("栅格文件大小或文件类型超出安全限制", "raster_too_large", 413)
    root_p = Path(allowed_root) if isinstance(allowed_root, str) and allowed_root else None
    if suffix == ".jp2":
        with path.open("rb") as source:
            head = source.read(12)
        if not has_jp2_magic(head):
            raise RasterFailure("文件不是有效 JPEG2000 (.jp2)", "invalid_raster", 422)
    elif suffix == ".vrt":
        validate_safe_vrt(path, root_p)
    elif suffix == ".hgt":
        if not is_srtm_hgt_meta(path.name, info.st_size):
            raise RasterFailure("SRTM .hgt 文件名或字节大小不符合标准瓦片格式（如 N32E120.hgt）", "invalid_raster", 422)
    elif suffix == ".asc":
        if info.st_size > MAX_ASCII_DEM_BYTES:
            raise RasterFailure("ASCII Grid 高程文件体积超过 256 MiB 安全限制", "raster_too_large", 413)
        with path.open("rb") as source:
            head = source.read(1024)
        if not is_aaigrid_header(head):
            raise RasterFailure("文件不是有效的 Esri ASCII Grid (.asc) 栅格", "invalid_raster", 422)
        _validate_sibling_prj(path, root_p)
    elif suffix == ".dem":
        with path.open("rb") as source:
            head = source.read(1024)
        if not has_tiff_magic(head):
            if info.st_size > MAX_ASCII_DEM_BYTES:
                raise RasterFailure("文本高程文件体积超过 256 MiB 安全限制", "raster_too_large", 413)
            if not (is_usgs_dem_header(head) or is_aaigrid_header(head)):
                raise RasterFailure("文件不是可识别的 GeoTIFF、USGSDEM 或 ASCII Grid 高程文件", "invalid_raster", 422)
            _validate_sibling_prj(path, root_p)
    else:
        with path.open("rb") as source:
            if not has_tiff_magic(source.read(4)):
                raise RasterFailure("文件不是有效TIFF")
    return path


def _validate_dataset(dataset):
    if dataset.driver not in {"GTiff", "VRT", "JP2OpenJPEG", "USGSDEM", "SRTMHGT", "AAIGrid"} or not 1 <= dataset.count <= 64:
        raise RasterFailure("不支持的栅格驱动或波段数量")
    if not 1 <= dataset.width <= 1_000_000 or not 1 <= dataset.height <= 1_000_000:
        raise RasterFailure("栅格尺寸超出安全限制", "raster_too_large", 413)
    pixels = dataset.width * dataset.height
    if pixels > MAX_RASTER_PIXELS:
        raise RasterFailure("栅格像元数量超出安全限制", "raster_too_large", 413)
    return pixels


def _read_float_samples(dataset, band_ids, *, masked, **kwargs):
    import numpy as np

    values = dataset.read(band_ids, masked=masked, **kwargs)
    if masked and np.iscomplexobj(values):
        raise RasterFailure("复数栅格需先显式提取幅度或相位")
    values = values.astype("float64", copy=False)
    return values.filled(np.nan) if masked else values


def _sample_dataset_bands(dataset, band_ids: list[int], grid_n: int = 16, patch_px: int = 4, *, masked=False) -> dict[int, object]:
    """Sample band values quickly using internal overviews or sparse window reads."""
    import numpy as np
    from rasterio.enums import Resampling
    from rasterio.windows import Window

    if not band_ids:
        return {}
    has_overviews = all(bool(dataset.overviews(b)) for b in band_ids)
    if has_overviews or dataset.width * dataset.height <= SPARSE_INSPECT_PIXEL_THRESHOLD:
        sample_h, sample_w = min(dataset.height, 256), min(dataset.width, 256)
        arr = _read_float_samples(
            dataset, band_ids, masked=masked,
            out_shape=(len(band_ids), sample_h, sample_w), resampling=Resampling.nearest,
        )
        return {b: arr[i] for i, b in enumerate(band_ids)}

    chunks: list[list[object]] = [[] for _ in band_ids]
    if _is_tiled(dataset):
        pw = min(patch_px, dataset.width)
        ph = min(patch_px, dataset.height)
        xs = np.linspace(0, max(0, dataset.width - pw), min(grid_n, dataset.width), dtype=int)
        ys = np.linspace(0, max(0, dataset.height - ph), min(grid_n, dataset.height), dtype=int)
        for y in ys:
            for x in xs:
                block = _read_float_samples(dataset, band_ids, masked=masked, window=Window(int(x), int(y), pw, ph))
                for i in range(len(band_ids)):
                    chunks[i].append(block[i].ravel())
    else:
        rows_n = min(24, dataset.height)
        out_w = min(dataset.width, 256)
        ys = np.linspace(0, dataset.height - 1, rows_n, dtype=int)
        for y in ys:
            row_arr = _read_float_samples(
                dataset, band_ids, masked=masked,
                window=Window(0, int(y), dataset.width, 1),
                out_shape=(len(band_ids), 1, out_w),
                resampling=Resampling.nearest,
            )
            for i in range(len(band_ids)):
                chunks[i].append(row_arr[i].ravel())

    return {
        b: np.concatenate(chunks[i]) if chunks[i] else np.empty(0, dtype="float64")
        for i, b in enumerate(band_ids)
    }


def _resolve_alpha_and_mask(dataset, band_ids: list[int]) -> tuple[int | None, bool]:
    """Identify a safe alpha band or per-dataset internal mask without guessing."""
    from rasterio.enums import MaskFlags

    alpha_band, ignore_alpha, _conflict = alpha_policy(dataset, band_ids)
    if alpha_band is not None:
        return alpha_band, False
    if ignore_alpha:
        return None, False
    has_internal_mask = any(
        MaskFlags.per_dataset in dataset.mask_flag_enums[b - 1]
        and MaskFlags.alpha not in dataset.mask_flag_enums[b - 1]
        for b in band_ids
    )
    return None, has_internal_mask


def _is_uint8_native_rgb(dataset, band_ids: list[int]) -> bool:
    return all(
        dataset.dtypes[band - 1] == "uint8"
        and dataset.scales[band - 1] == 1.0
        and dataset.offsets[band - 1] == 0.0
        for band in band_ids
    )


def _sample_valid_rgb_values(dataset, band_ids: list[int]):
    import numpy as np

    alpha_band, _has_mask = _resolve_alpha_and_mask(dataset, band_ids)
    sample_ids = list(dict.fromkeys([*band_ids, *([alpha_band] if alpha_band is not None else [])]))
    sampled = _sample_dataset_bands(dataset, sample_ids, masked=True)
    raw = np.stack([sampled[band] for band in band_ids])
    valid = np.all(np.isfinite(raw), axis=0)
    for channel, band in enumerate(band_ids):
        nodata = dataset.nodatavals[band - 1]
        if nodata is not None and not (isinstance(nodata, float) and math.isnan(float(nodata))):
            valid &= raw[channel] != nodata
    if alpha_band is not None:
        alpha_samples = sampled[alpha_band]
        valid &= np.isfinite(alpha_samples) & (alpha_samples > 0)
    try:
        calibrated, _ = calibrate(dataset, band_ids, raw, valid)
    except ValueError as exc:
        raise RasterFailure("RGB 波段校准参数无效", "invalid_raster_render", 422) from exc
    return calibrated, valid


def _shared_rgb_range(
    dataset,
    file_key: _RasterFileKey,
    band_ids: list[int],
    *,
    percentiles: tuple[float, float] = (2.0, 98.0),
    respect_uint8_native: bool = True,
) -> tuple[float, float]:
    import numpy as np

    pct = (float(percentiles[0]), float(percentiles[1]))
    if respect_uint8_native and pct == (2.0, 98.0) and _is_uint8_native_rgb(dataset, band_ids):
        return 0.0, 255.0

    # The shared range is invariant under reordering the three channels.
    key = (file_key, "shared", tuple(sorted(band_ids)), pct)
    if key in _QUANTILE_CACHE:
        _QUANTILE_CACHE.move_to_end(key)
        return _QUANTILE_CACHE[key]  # type: ignore[return-value]

    calibrated, valid = _sample_valid_rgb_values(dataset, band_ids)
    values = calibrated[:, valid]
    if values.size:
        with np.errstate(over="ignore", invalid="ignore"):
            low, high = map(float, np.percentile(values, list(pct)))
        if not math.isfinite(low) or not math.isfinite(high):
            low, high = float(values.min()), float(values.max())
    else:
        # Sparse samples can miss small valid regions. Keep their tile pixels
        # visible in neutral gray rather than making up per-channel bounds.
        low = high = 0.0
    limits = _QUANTILE_CACHE[key] = (low, high)
    if len(_QUANTILE_CACHE) > _QUANTILE_CACHE_MAX:
        _QUANTILE_CACHE.popitem(last=False)
    return limits


def _per_channel_rgb_ranges(
    dataset,
    file_key: _RasterFileKey,
    band_ids: list[int],
    *,
    percentiles: tuple[float, float] = (2.0, 98.0),
) -> list[tuple[float, float]]:
    import numpy as np

    pct = (float(percentiles[0]), float(percentiles[1]))
    key = (file_key, "per_channel", tuple(band_ids), pct)
    if key in _QUANTILE_CACHE:
        _QUANTILE_CACHE.move_to_end(key)
        return _QUANTILE_CACHE[key]  # type: ignore[return-value]

    calibrated, valid = _sample_valid_rgb_values(dataset, band_ids)
    ranges: list[tuple[float, float]] = []
    for channel in range(len(band_ids)):
        vals = calibrated[channel, valid]
        if vals.size:
            with np.errstate(over="ignore", invalid="ignore"):
                low, high = map(float, np.percentile(vals, list(pct)))
            if not math.isfinite(low) or not math.isfinite(high):
                low, high = float(vals.min()), float(vals.max())
        else:
            low = high = 0.0
        ranges.append((low, high))
    _QUANTILE_CACHE[key] = ranges
    if len(_QUANTILE_CACHE) > _QUANTILE_CACHE_MAX:
        _QUANTILE_CACHE.popitem(last=False)
    return ranges


def _per_channel_rgb_uint8(values, limits_list: list[tuple[float, float]]):
    import numpy as np

    channels = [
        continuous_rgb(values[channel : channel + 1], limits_list[channel], gamma=1)[:, :, 0]
        for channel in range(3)
    ]
    return np.stack(channels, axis=2)


def _read_coarse_band_grid(dataset, band_ids: list[int], col_off: int, row_off: int, width: int, height: int, grid_n: int = 20) -> dict[int, object]:
    """Read a spatially aligned coarse grid across one dataset window in a single multi-band pass."""
    import numpy as np
    from rasterio.enums import Resampling
    from rasterio.windows import Window

    if not band_ids:
        return {}
    width = max(1, min(width, dataset.width - col_off))
    height = max(1, min(height, dataset.height - row_off))
    if _is_tiled(dataset):
        rows_n = min(grid_n, height)
        cols_n = min(grid_n, width)
        xs = np.linspace(col_off, col_off + width - 1, cols_n, dtype=int)
        ys = np.linspace(row_off, row_off + height - 1, rows_n, dtype=int)
        grids = {b: np.empty((rows_n, cols_n), dtype="float64") for b in band_ids}
        for r, y in enumerate(ys):
            for c, x in enumerate(xs):
                cell = _read_float_samples(dataset, band_ids, masked=True, window=Window(int(x), int(y), 1, 1))
                for i, b in enumerate(band_ids):
                    grids[b][r, c] = cell[i, 0, 0]
    else:
        rows_n = min(24, height)
        cols_n = min(width, 96)
        ys = np.linspace(row_off, row_off + height - 1, rows_n, dtype=int)
        grids = {b: np.empty((rows_n, cols_n), dtype="float64") for b in band_ids}
        for r, y in enumerate(ys):
            row_arr = _read_float_samples(
                dataset, band_ids, masked=True,
                window=Window(col_off, int(y), width, 1),
                out_shape=(len(band_ids), 1, cols_n),
                resampling=Resampling.nearest,
            )
            for i, b in enumerate(band_ids):
                grids[b][r, :] = row_arr[i, 0, :]

    for b in band_ids:
        arr = grids[b]
        nd = dataset.nodatavals[b - 1]
        mask = np.isfinite(arr)
        if nd is not None and not (isinstance(nd, float) and math.isnan(nd)):
            mask &= (arr != float(nd))
        scaled = arr * dataset.scales[b - 1] + dataset.offsets[b - 1]
        grids[b] = np.where(mask & np.isfinite(scaled), scaled, np.nan)
    return grids


def _inspect(path: Path, rasterio):
    import numpy as np
    from rasterio.warp import transform_bounds
    dataset = _open_cached_dataset(path, rasterio)
    if True:
        pixels = _validate_dataset(dataset)
        sampled_bands = _sample_dataset_bands(dataset, list(range(1, dataset.count + 1)))
        bands = []
        for index in range(dataset.count):
            nodata = dataset.nodatavals[index]
            nodata_is_nan = nodata is not None and math.isnan(float(nodata))
            scale = _finite(dataset.scales[index])
            offset = _finite(dataset.offsets[index])
            arr = sampled_bands[index + 1]
            valid_mask = np.isfinite(arr)
            if nodata is not None and not nodata_is_nan:
                valid_mask &= (arr != float(nodata))
            valid_vals = arr[valid_mask] * scale + offset
            valid_vals = valid_vals[np.isfinite(valid_vals)]
            valid_pixels = int(valid_vals.size)
            if valid_pixels > 0:
                min_value = _finite(valid_vals.min())
                max_value = _finite(valid_vals.max())
                p2_val, p98_val = np.percentile(valid_vals, [2, 98])
                p2 = _finite(p2_val)
                p98 = _finite(p98_val)
            else:
                min_value = max_value = p2 = p98 = None
            raw_desc = (dataset.descriptions[index]
                        if dataset.descriptions and index < len(dataset.descriptions) else None)
            bands.append({
                "index": index + 1,
                "dtype": dataset.dtypes[index],
                "color_interpretation": dataset.colorinterp[index].name,
                "unit": dataset.units[index],
                "scale": scale,
                "offset": offset,
                "nodata": None if nodata is None or nodata_is_nan else _finite(nodata),
                "nodata_is_nan": nodata_is_nan,
                "description": raw_desc[:120] if raw_desc else None,
                "min_value": min_value,
                "max_value": max_value,
                "p2": p2,
                "p98": p98,
                "valid_pixels": valid_pixels,
            })
        try:
            bounds_wgs84 = [_finite(value) for value in transform_bounds(dataset.crs, "EPSG:4326", *dataset.bounds, densify_pts=21)] if dataset.crs else None
        except Exception:
            bounds_wgs84 = None
        return {
            "driver": dataset.driver, "width": dataset.width, "height": dataset.height, "pixel_count": pixels,
            "crs": dataset.crs.to_string() if dataset.crs else None,
            "bounds": [_finite(value) for value in dataset.bounds], "bounds_wgs84": bounds_wgs84,
            "transform": [_finite(value) for value in tuple(dataset.transform)[:6]],
            "bands": bands,
        }


def _png(rgba):
    try:
        from PIL import Image
        buf = io.BytesIO()
        Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG", compress_level=1)
        return buf.getvalue()
    except Exception:
        def chunk(kind, data):
            return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data) & 0xffffffff)
        height, width, _channels = rgba.shape
        rows = b"".join(b"\x00" + rgba[row].tobytes() for row in range(height))
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b"")


def _palette(values, name):
    import numpy as np
    anchors = {
        "viridis": [(68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98), (253, 231, 37)],
        "RdYlGn": [(165, 0, 38), (244, 109, 67), (255, 255, 191), (166, 217, 106), (0, 104, 55)],
        "terrain": [(51, 51, 153), (44, 123, 182), (171, 217, 233), (255, 255, 191), (166, 217, 106), (26, 150, 65), (166, 97, 26), (255, 255, 255)],
        "hot": [(0, 0, 0), (230, 0, 0), (255, 210, 0), (255, 255, 255)],
        "gray": [(0, 0, 0), (255, 255, 255)],
    }[name]
    stops = np.linspace(0, 1, len(anchors))
    channels = [np.interp(values, stops, [color[channel] for color in anchors]) for channel in range(3)]
    return channels


_WORLD_MERCATOR = 20037508.342789244
_MERCATOR_LAT_LIMIT = 85.05112877980659
_GCJ_AXIS = 6378245.0
_GCJ_ECCENTRICITY = 0.006693421622965943


def _outside_china_np(lon, lat):
    return (lon < 72.004) | (lon > 137.8347) | (lat < 0.8293) | (lat > 55.8271)


def _wgs_to_gcj_np(lon, lat):
    import numpy as np
    outside = _outside_china_np(lon, lat)
    x = lon - 105.0
    y = lat - 35.0
    shared = (20.0 * np.sin(6.0 * x * math.pi) + 20.0 * np.sin(2.0 * x * math.pi)) * (2.0 / 3.0)
    north = (
        -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * np.sqrt(np.abs(x))
        + shared
        + (20.0 * np.sin(y * math.pi) + 40.0 * np.sin(y * math.pi / 3.0)) * (2.0 / 3.0)
        + (160.0 * np.sin(y * math.pi / 12.0) + 320.0 * np.sin(y * math.pi / 30.0)) * (2.0 / 3.0)
    )
    east = (
        300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * np.sqrt(np.abs(x))
        + shared
        + (20.0 * np.sin(x * math.pi) + 40.0 * np.sin(x * math.pi / 3.0)) * (2.0 / 3.0)
        + (150.0 * np.sin(x * math.pi / 12.0) + 300.0 * np.sin(x * math.pi / 30.0)) * (2.0 / 3.0)
    )
    lat_rad = np.radians(lat)
    magic = 1.0 - _GCJ_ECCENTRICITY * (np.sin(lat_rad) ** 2)
    sqrt_magic = np.sqrt(magic)
    d_lat = north * 180.0 / ((_GCJ_AXIS * (1.0 - _GCJ_ECCENTRICITY)) / (magic * sqrt_magic) * math.pi)
    d_lon = east * 180.0 / (_GCJ_AXIS / sqrt_magic * np.cos(lat_rad) * math.pi)
    return np.where(outside, lon, lon + d_lon), np.where(outside, lat, lat + d_lat)


def _gcj_to_wgs_np(lon, lat):
    import numpy as np
    outside = _outside_china_np(lon, lat)
    guess_lon = lon.copy()
    guess_lat = lat.copy()
    for _ in range(6):
        proj_lon, proj_lat = _wgs_to_gcj_np(guess_lon, guess_lat)
        err_lon = proj_lon - lon
        err_lat = proj_lat - lat
        guess_lon = np.where(outside, lon, guess_lon - err_lon)
        guess_lat = np.where(outside, lat, guess_lat - err_lat)
        if float(max(np.abs(err_lon).max(), np.abs(err_lat).max())) < 1e-10:
            break
    return guess_lon, guess_lat


def _mercator_to_lonlat_np(mx, my):
    import numpy as np
    lon = mx * (180.0 / _WORLD_MERCATOR)
    lat = np.degrees(2.0 * np.arctan(np.exp(my * (math.pi / _WORLD_MERCATOR))) - math.pi / 2.0)
    return lon, lat


def _lonlat_to_mercator_np(lon, lat):
    import numpy as np
    clamped_lat = np.clip(lat, -_MERCATOR_LAT_LIMIT, _MERCATOR_LAT_LIMIT)
    mx = lon * (_WORLD_MERCATOR / 180.0)
    my = np.log(np.tan(math.pi / 4.0 + np.radians(clamped_lat) / 2.0)) * (_WORLD_MERCATOR / math.pi)
    return mx, my


def _fixed_tile(dataset, rendering, grid, *, sample_xy=None):
    """Map tile centers to source pixels, then read the same raw masks as Read."""
    import numpy as np
    from rasterio.windows import Window
    from rasterio.warp import transform
    from jjkingcode.common.raster_display import calibrate, continuous_rgb, display_inputs, read_raw_band, rgba_with_mask
    from jjkingcode.web.viz_protocol import FixedRasterDisplay

    style = FixedRasterDisplay.model_validate(rendering).model_dump(exclude_none=True)
    bands = style["bands"]
    if max(bands) > dataset.count:
        raise ValueError("display band exceeds file band count")
    if sample_xy is None:
        rows, cols = np.indices((256, 256), dtype=np.float64)
        x, y = grid * (cols.ravel() + 0.5, rows.ravel() + 0.5)
    else:
        x, y = sample_xy
    if dataset.crs.to_epsg() != 3857:
        x, y = transform("EPSG:3857", dataset.crs, x.tolist(), y.tolist())
    px, py = ~dataset.transform * (np.asarray(x), np.asarray(y))
    indexes = np.flatnonzero(np.isfinite(px) & np.isfinite(py) & (px >= 0) & (py >= 0)
                             & (px < dataset.width) & (py < dataset.height))
    columns, lines = px[indexes].astype(int), py[indexes].astype(int)
    chunks = ((dataset.width + 127) // 128) * (lines // 128) + columns // 128
    order = np.argsort(chunks, kind="stable")
    boundaries = np.flatnonzero(np.diff(chunks[order])) + 1
    starts = np.split(order, boundaries) if indexes.size else []
    if len(starts) > 512:
        raise RasterFailure("当前瓦片跨越过多源像元窗口；请放大地图或预先导出预览影像", "raster_tile_budget", 422)
    windows = []
    for group in starts:
        gx, gy = columns[group], lines[group]
        left, top = int(gx.min()), int(gy.min())
        window = Window(left, top, int(gx.max()) - left + 1, int(gy.max()) - top + 1)
        windows.append((indexes[group], gx - left, gy - top, window))

    def sample(index, *, ignore_alpha=False):
        target = np.full(256 * 256, np.nan, dtype=np.float64)
        for positions, gx, gy, window in windows:
            raw = read_raw_band(dataset, index, window=window, ignore_alpha=ignore_alpha)
            target[positions] = raw[gy, gx]
        return target.reshape((256, 256))

    raw, valid, alpha, _, _ = display_inputs(dataset, bands, sample, mask=style.get("mask"))
    data, _ = calibrate(dataset, bands, raw, valid, calibration=style["calibration"])
    return _png(rgba_with_mask(continuous_rgb(data, style["range"], style["gamma"]), alpha, valid))


def _tile(path: Path, rasterio, request):
    import numpy as np
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.warp import reproject, transform_bounds
    from rasterio.windows import Window, bounds as win_bounds, from_bounds as win_from_bounds
    z, x, y = request["z"], request["x"], request["y"]
    if type(z) is not int or type(x) is not int or type(y) is not int or not 0 <= z <= MAX_TILE_ZOOM or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
        raise RasterFailure("瓦片坐标超出XYZ范围", "invalid_raster_tile", 400)
    rendering = request["rendering"]
    datum = request.get("datum", "wgs84")
    if datum not in {"wgs84", "gcj02"}:
        raise RasterFailure("瓦片坐标系基准无效", "invalid_raster_render", 400)
    if not isinstance(rendering, dict) or rendering.get("mode") not in {"singleband", "rgb", "fixed"}:
        raise RasterFailure("栅格渲染参数无效", "invalid_raster_render", 400)
    overview_path = request.get("overview_path")
    file_key = _file_key(path)
    dataset = _open_cached_dataset(path, rasterio, key=file_key)
    if True:
        _validate_dataset(dataset)
        if dataset.crs is None:
            raise RasterFailure("该影像缺少坐标系（CRS），无法在地图上定位。", "raster_crs_required", 422)
        world = _WORLD_MERCATOR
        span = 2 * world / (2 ** z)
        west, east = -world + x * span, -world + (x + 1) * span
        north, south = world - y * span, world - (y + 1) * span
        target_transform = from_bounds(west, south, east, north, 256, 256)

        mx_wgs = my_wgs = None
        w_west, w_south, w_east, w_north = west, south, east, north
        dst_shape = (256, 256)
        dst_transform = target_transform
        if datum == "gcj02":
            cols_g, rows_g = np.meshgrid(
                np.arange(256, dtype=np.float64) + 0.5,
                np.arange(256, dtype=np.float64) + 0.5,
            )
            px_span = span / 256.0
            mx_gcj = west + cols_g * px_span
            my_gcj = north - rows_g * px_span
            lon_gcj, lat_gcj = _mercator_to_lonlat_np(mx_gcj, my_gcj)
            if not np.all(_outside_china_np(lon_gcj, lat_gcj)):
                lon_wgs, lat_wgs = _gcj_to_wgs_np(lon_gcj, lat_gcj)
                mx_wgs, my_wgs = _lonlat_to_mercator_np(lon_wgs, lat_wgs)
                pad = max(px_span, 1.0)
                w_west = max(-world, float(mx_wgs.min()) - pad)
                w_east = min(world, float(mx_wgs.max()) + pad)
                w_south = max(-world, float(my_wgs.min()) - pad)
                w_north = min(world, float(my_wgs.max()) + pad)
                if w_east <= w_west:
                    w_east = min(world, w_west + px_span)
                if w_north <= w_south:
                    w_north = min(world, w_south + px_span)
                dst_shape = (264, 264)
                dst_transform = from_bounds(w_west, w_south, w_east, w_north, dst_shape[1], dst_shape[0])

        if rendering["mode"] == "fixed":
            try:
                sample_xy = (mx_wgs.ravel(), my_wgs.ravel()) if mx_wgs is not None else None
                return _fixed_tile(dataset, rendering, target_transform, sample_xy=sample_xy)
            except ValueError as exc:
                raise RasterFailure("固定显示方案无效或不适用于此栅格", "invalid_raster_render", 422) from exc

        src_b = transform_bounds("EPSG:3857", dataset.crs, w_west, w_south, w_east, w_north, densify_pts=8)
        cl_left = max(src_b[0], dataset.bounds.left)
        cl_bottom = max(src_b[1], dataset.bounds.bottom)
        cl_right = min(src_b[2], dataset.bounds.right)
        cl_top = min(src_b[3], dataset.bounds.top)
        if not (math.isfinite(cl_left) and math.isfinite(cl_bottom) and math.isfinite(cl_right) and math.isfinite(cl_top)) \
                or cl_left >= cl_right or cl_bottom >= cl_top:
            return _png(np.zeros((256, 256, 4), dtype="uint8"))

        src_win = win_from_bounds(cl_left, cl_bottom, cl_right, cl_top, transform=dataset.transform)
        src_win_pixels = max(0.0, float(src_win.width)) * max(0.0, float(src_win.height))
        col_off = max(0, min(dataset.width - 1, int(math.floor(src_win.col_off))))
        row_off = max(0, min(dataset.height - 1, int(math.floor(src_win.row_off))))
        col_end = max(col_off + 1, min(dataset.width, int(math.ceil(src_win.col_off + src_win.width))))
        row_end = max(row_off + 1, min(dataset.height, int(math.ceil(src_win.row_off + src_win.height))))
        win_w = col_end - col_off
        win_h = row_end - row_off
        is_north_up = dataset.transform.b == 0 and dataset.transform.d == 0 and dataset.transform.e < 0

        def _reproject_block_array(ds, band_numbers, read_arr, mask_raw, ds_alpha, wb, resamp):
            n_bands = len(band_numbers)
            src_h, src_w = read_arr.shape[1], read_arr.shape[2]
            data = np.empty((n_bands, src_h, src_w), dtype=np.float64)
            alpha_255 = None
            if ds_alpha is not None:
                alpha_raw = read_arr[n_bands].astype(np.float64, copy=False)
                alpha_dtype = np.dtype(ds.dtypes[ds_alpha - 1])
                alpha_max = float(np.iinfo(alpha_dtype).max) if alpha_dtype.kind in "ui" else 1.0
                alpha_255 = np.where(
                    np.isfinite(alpha_raw) & (alpha_raw > 0),
                    np.clip(alpha_raw / alpha_max, 0.0, 1.0) * 255.0,
                    0.0,
                )
            for idx, number in enumerate(band_numbers):
                chan = read_arr[idx].astype(np.float64, copy=False)
                nd = ds.nodatavals[number - 1]
                bad = ~np.isfinite(chan)
                if nd is not None and not (isinstance(nd, float) and math.isnan(float(nd))):
                    bad |= chan == float(nd)
                if alpha_255 is not None:
                    bad |= alpha_255 <= 0.0
                if mask_raw is not None:
                    bad |= mask_raw == 0
                scaled = chan * float(ds.scales[number - 1]) + float(ds.offsets[number - 1])
                bad |= ~np.isfinite(scaled)
                data[idx] = np.where(bad, np.nan, scaled)

            src_tf = from_bounds(*wb, src_w, src_h)
            dst_data = np.full((n_bands, dst_shape[0], dst_shape[1]), np.nan, dtype=np.float64)
            reproject(
                source=data,
                destination=dst_data,
                src_transform=src_tf,
                src_crs=ds.crs,
                src_nodata=np.nan,
                dst_transform=dst_transform,
                dst_crs="EPSG:3857",
                dst_nodata=np.nan,
                resampling=resamp,
                num_threads=1,
            )
            dst_data[~np.isfinite(dst_data)] = np.nan

            dst_alpha = None
            if alpha_255 is not None:
                dst_alpha = np.zeros(dst_shape, dtype=np.float64)
                reproject(
                    source=alpha_255,
                    destination=dst_alpha,
                    src_transform=src_tf,
                    src_crs=ds.crs,
                    src_nodata=None,
                    dst_transform=dst_transform,
                    dst_crs="EPSG:3857",
                    dst_nodata=0.0,
                    resampling=Resampling.bilinear,
                    num_threads=1,
                )
                dst_alpha = np.where(np.isfinite(dst_alpha), np.clip(dst_alpha, 0.0, 255.0), 0.0)
            return [dst_data[i] for i in range(n_bands)], dst_alpha

        def _read_window_for_tile(ds, band_numbers, *, c0, r0, ww, wh, mode_kind, resamp):
            ds_alpha, ds_mask = _resolve_alpha_and_mask(ds, band_numbers)
            read_ids = list(band_numbers) + ([ds_alpha] if ds_alpha is not None else [])
            wb = win_bounds(Window(c0, r0, ww, wh), ds.transform)
            mask_raw = None

            if mode_kind == "direct":
                oh = min(wh, max(dst_shape[0], 320)) if wh > 384 else wh
                ow = min(ww, max(dst_shape[1], 384)) if ww > 384 else ww
                arr = ds.read(
                    read_ids,
                    window=Window(c0, r0, ww, wh),
                    out_shape=(len(read_ids), oh, ow),
                    resampling=resamp,
                )
                if ds_mask:
                    mask_raw = ds.dataset_mask(
                        window=Window(c0, r0, ww, wh),
                        out_shape=(oh, ow),
                        resampling=Resampling.nearest,
                    )
            elif mode_kind == "scanline":
                oh = min(wh, 320)
                ow = min(ww, 384)
                ys = np.linspace(r0, r0 + wh - 1, oh, dtype=int)
                arr = np.empty((len(read_ids), oh, ow), dtype=np.float64)
                if ds_mask:
                    mask_raw = np.empty((oh, ow), dtype=np.uint8)
                for row_idx, y_src in enumerate(ys):
                    win_row = Window(c0, int(y_src), ww, 1)
                    arr[:, row_idx, :] = ds.read(
                        read_ids,
                        window=win_row,
                        out_shape=(len(read_ids), 1, ow),
                        resampling=Resampling.nearest,
                    )[:, 0, :]
                    if ds_mask and mask_raw is not None:
                        mask_raw[row_idx, :] = ds.dataset_mask(
                            window=win_row,
                            out_shape=(1, ow),
                            resampling=Resampling.nearest,
                        )[0, :]
            else:
                # Bounded block-grid sampling for tiled rasters without overviews exceeding budget.
                rows_n = min(24, wh)
                cols_n = min(24, ww)
                xs = np.linspace(c0, c0 + ww - 1, cols_n, dtype=int)
                ys = np.linspace(r0, r0 + wh - 1, rows_n, dtype=int)
                arr = np.empty((len(read_ids), rows_n, cols_n), dtype=np.float64)
                if ds_mask:
                    mask_raw = np.empty((rows_n, cols_n), dtype=np.uint8)
                for row_idx, y_src in enumerate(ys):
                    for col_idx, x_src in enumerate(xs):
                        cell_win = Window(int(x_src), int(y_src), 1, 1)
                        arr[:, row_idx, col_idx] = ds.read(read_ids, window=cell_win)[:, 0, 0]
                        if ds_mask and mask_raw is not None:
                            mask_raw[row_idx, col_idx] = ds.dataset_mask(window=cell_win)[0, 0]
                if len(band_numbers) > 1 or True:
                    # Also populate _OVERVIEW_CACHE for full-extent tiled queries if appropriate (handled below).
                    pass

            return _reproject_block_array(ds, band_numbers, arr, mask_raw, ds_alpha, wb, resamp)

        def render_bands_with_alpha(band_numbers: list[int], *, continuous: bool) -> tuple[list[object], object | None]:
            for number in band_numbers:
                if type(number) is not int or not 1 <= number <= dataset.count:
                    raise RasterFailure("栅格波段编号无效", "invalid_raster_render", 400)
            resamp = Resampling.bilinear if continuous else Resampling.nearest
            has_overviews = all(bool(dataset.overviews(number)) for number in band_numbers)
            ds_alpha, ds_mask = _resolve_alpha_and_mask(dataset, band_numbers)

            if not is_north_up:
                out = []
                for number in band_numbers:
                    target = np.full(dst_shape, np.nan, dtype="float64")
                    nodata = dataset.nodatavals[number - 1]
                    reproject(
                        source=rasterio.band(dataset, number), destination=target,
                        src_transform=dataset.transform, src_crs=dataset.crs, src_nodata=nodata,
                        dst_transform=dst_transform, dst_crs="EPSG:3857", dst_nodata=np.nan,
                        resampling=resamp, num_threads=1,
                    )
                    target = target * dataset.scales[number - 1] + dataset.offsets[number - 1]
                    target[~np.isfinite(target)] = np.nan
                    out.append(target)
                dst_alpha = None
                if ds_alpha is not None:
                    alpha_dtype = np.dtype(dataset.dtypes[ds_alpha - 1])
                    alpha_max = float(np.iinfo(alpha_dtype).max) if alpha_dtype.kind in "ui" else 1.0
                    dst_alpha = np.zeros(dst_shape, dtype=np.float64)
                    reproject(
                        source=rasterio.band(dataset, ds_alpha), destination=dst_alpha,
                        src_transform=dataset.transform, src_crs=dataset.crs, src_nodata=None,
                        dst_transform=dst_transform, dst_crs="EPSG:3857", dst_nodata=0.0,
                        resampling=Resampling.bilinear, num_threads=1,
                    )
                    dst_alpha = np.where(np.isfinite(dst_alpha), np.clip(dst_alpha / alpha_max * 255.0, 0.0, 255.0), 0.0)
                return out, dst_alpha

            if has_overviews:
                return _read_window_for_tile(
                    dataset, band_numbers, c0=col_off, r0=row_off, ww=win_w, wh=win_h,
                    mode_kind="direct", resamp=resamp,
                )

            if isinstance(overview_path, str):
                try:
                    ovr_ds = _open_cached_dataset(_path(overview_path), rasterio)
                    if ovr_ds.count >= max(band_numbers) and ovr_ds.crs == dataset.crs:
                        sx = ovr_ds.width / dataset.width
                        sy = ovr_ds.height / dataset.height
                        ovr_win_w = win_w * sx
                        ovr_win_h = win_h * sy
                        if max(ovr_win_w, ovr_win_h) >= dst_shape[0] * 0.85:
                            o_c0 = max(0, min(ovr_ds.width - 1, int(math.floor(col_off * sx))))
                            o_r0 = max(0, min(ovr_ds.height - 1, int(math.floor(row_off * sy))))
                            o_c1 = max(o_c0 + 1, min(ovr_ds.width, int(math.ceil(col_end * sx))))
                            o_r1 = max(o_r0 + 1, min(ovr_ds.height, int(math.ceil(row_end * sy))))
                            return _read_window_for_tile(
                                ovr_ds, band_numbers, c0=o_c0, r0=o_r0, ww=o_c1 - o_c0, wh=o_r1 - o_r0,
                                mode_kind="direct", resamp=resamp,
                            )
                except Exception:
                    pass

            tiled = _is_tiled(dataset)
            block_h, block_w = dataset.block_shapes[band_numbers[0] - 1]
            if not tiled and block_h <= 16:
                mode_kind = "direct" if win_h <= 384 else "scanline"
                return _read_window_for_tile(
                    dataset, band_numbers, c0=col_off, r0=row_off, ww=win_w, wh=win_h,
                    mode_kind=mode_kind, resamp=resamp,
                )

            blocks_x = (max(1, win_w) + max(1, block_w) - 1) // max(1, block_w)
            blocks_y = (max(1, win_h) + max(1, block_h) - 1) // max(1, block_h)
            if src_win_pixels <= NATIVE_TILE_PIXEL_THRESHOLD and blocks_x * blocks_y <= 256:
                return _read_window_for_tile(
                    dataset, band_numbers, c0=col_off, r0=row_off, ww=win_w, wh=win_h,
                    mode_kind="direct", resamp=resamp,
                )

            total_pixels = dataset.width * dataset.height
            if src_win_pixels >= 0.45 * total_pixels:
                grids = {}
                missing = []
                for number in band_numbers:
                    key = file_key, number
                    if key in _OVERVIEW_CACHE:
                        grids[number] = _OVERVIEW_CACHE[key]
                        _OVERVIEW_CACHE.move_to_end(key)
                    else:
                        missing.append(number)
                if missing:
                    new_grids = _read_coarse_band_grid(dataset, missing, 0, 0, dataset.width, dataset.height, grid_n=24)
                    grids.update(new_grids)
                    for number, coarse in new_grids.items():
                        _OVERVIEW_CACHE[file_key, number] = coarse
                        if len(_OVERVIEW_CACHE) > _OVERVIEW_CACHE_MAX:
                            _OVERVIEW_CACHE.popitem(last=False)
                out = []
                for number in band_numbers:
                    coarse = grids[number]
                    target = np.full(dst_shape, np.nan, dtype="float64")
                    reproject(
                        source=coarse, destination=target,
                        src_transform=from_bounds(*dataset.bounds, coarse.shape[1], coarse.shape[0]),
                        src_crs=dataset.crs, src_nodata=np.nan,
                        dst_transform=dst_transform, dst_crs="EPSG:3857", dst_nodata=np.nan,
                        resampling=resamp, num_threads=1,
                    )
                    target[~np.isfinite(target)] = np.nan
                    out.append(target)
                return out, None

            return _read_window_for_tile(
                dataset, band_numbers, c0=col_off, r0=row_off, ww=win_w, wh=win_h,
                mode_kind="block_grid", resamp=resamp,
            )

        def _resample_gcj(grid_arr, *, bilinear: bool):
            if mx_wgs is None:
                return grid_arr
            fx = (mx_wgs - w_west) / (w_east - w_west) * dst_shape[1] - 0.5
            fy = (w_north - my_wgs) / (w_north - w_south) * dst_shape[0] - 0.5
            if not bilinear:
                col_i = np.clip(np.rint(fx).astype(int), 0, dst_shape[1] - 1)
                row_i = np.clip(np.rint(fy).astype(int), 0, dst_shape[0] - 1)
                return grid_arr[row_i, col_i]

            fx_c = np.clip(fx, 0.0, dst_shape[1] - 1.0)
            fy_c = np.clip(fy, 0.0, dst_shape[0] - 1.0)
            x0 = np.floor(fx_c).astype(int)
            y0 = np.floor(fy_c).astype(int)
            x1 = np.minimum(x0 + 1, dst_shape[1] - 1)
            y1 = np.minimum(y0 + 1, dst_shape[0] - 1)
            dx = fx_c - x0
            dy = fy_c - y0

            v00 = grid_arr[y0, x0]
            v01 = grid_arr[y0, x1]
            v10 = grid_arr[y1, x0]
            v11 = grid_arr[y1, x1]
            w00 = (1.0 - dx) * (1.0 - dy)
            w01 = dx * (1.0 - dy)
            w10 = (1.0 - dx) * dy
            w11 = dx * dy

            num = np.zeros_like(fx_c, dtype=np.float64)
            wsum = np.zeros_like(fx_c, dtype=np.float64)
            for val, wt in ((v00, w00), (v01, w01), (v10, w10), (v11, w11)):
                finite = np.isfinite(val)
                num += np.where(finite, wt * val, 0.0)
                wsum += np.where(finite, wt, 0.0)
            return np.where(wsum > 0.0, num / np.where(wsum > 0.0, wsum, 1.0), np.nan)

        rgba = np.zeros((256, 256, 4), dtype="uint8")
        if rendering["mode"] == "singleband":
            if set(rendering) != {"mode", "band", "range", "palette"}:
                raise RasterFailure("单波段渲染参数无效", "invalid_raster_render", 400)
            band, limits, palette = rendering["band"], rendering["range"], rendering["palette"]
            if not isinstance(limits, list) or len(limits) != 2 or palette not in {"viridis", "RdYlGn", "terrain", "hot", "gray"}:
                raise RasterFailure("单波段渲染参数无效", "invalid_raster_render", 400)
            low, high = map(_finite, limits)
            if low >= high:
                raise RasterFailure("显示范围必须有限且递增", "invalid_raster_render", 400)
            continuous = _is_continuous_resampling(dataset, [band])
            band_grids, alpha_grid = render_bands_with_alpha([band], continuous=continuous)
            values = _resample_gcj(band_grids[0], bilinear=continuous)
            valid = np.isfinite(values)
            alpha_u8 = np.full(valid.shape, 255, dtype=np.uint8)
            if alpha_grid is not None:
                alpha_resamp = _resample_gcj(alpha_grid, bilinear=True)
                alpha_u8 = np.rint(np.clip(np.nan_to_num(alpha_resamp, nan=0.0), 0.0, 255.0)).astype(np.uint8)
                valid &= alpha_u8 > 0
            scaled = np.clip((values - low) / (high - low), 0, 1)
            for channel, colors in enumerate(_palette(scaled, palette)):
                rgba[:, :, channel] = np.where(valid, colors, 0).astype("uint8")
            rgba[:, :, 3] = np.where(valid, alpha_u8, 0).astype("uint8")
        else:
            keys = set(rendering)
            if not ({"mode", "bands"} <= keys <= {"mode", "bands", "stretch", "clip", "range"}) \
                    or not isinstance(rendering["bands"], list) or len(rendering["bands"]) != 3 \
                    or len(set(rendering["bands"])) != 3:
                raise RasterFailure("RGB渲染必须指定三个不同波段", "invalid_raster_render", 400)
            band_ids = rendering["bands"]
            stretch = rendering.get("stretch")
            if stretch is None:
                stretch = "native" if _is_uint8_native_rgb(dataset, band_ids) else "per_channel"
            if stretch not in _RGB_STRETCH_MODES:
                raise RasterFailure("RGB拉伸方式无效", "invalid_raster_render", 400)

            clip_raw = rendering.get("clip")
            if clip_raw is not None:
                if not isinstance(clip_raw, (list, tuple)) or len(clip_raw) != 2:
                    raise RasterFailure("RGB百分位裁剪参数无效", "invalid_raster_render", 400)
                clip_lo, clip_hi = _finite(clip_raw[0]), _finite(clip_raw[1])
                if not (0.0 <= clip_lo < clip_hi <= 100.0):
                    raise RasterFailure("RGB百分位裁剪范围必须满足 0 <= low < high <= 100", "invalid_raster_render", 400)
                percentiles = (clip_lo, clip_hi)
            else:
                percentiles = (2.0, 98.0)

            fixed_limits = None
            if stretch == "fixed":
                raw_range = rendering.get("range")
                if not isinstance(raw_range, (list, tuple)) or len(raw_range) != 2:
                    raise RasterFailure("固定范围拉伸需要提供递增的 [min, max]", "invalid_raster_render", 400)
                f_lo, f_hi = _finite(raw_range[0]), _finite(raw_range[1])
                if f_lo >= f_hi:
                    raise RasterFailure("固定范围必须有限且递增", "invalid_raster_render", 400)
                fixed_limits = (f_lo, f_hi)

            continuous = _is_continuous_resampling(dataset, band_ids)
            band_grids, alpha_grid = render_bands_with_alpha(band_ids, continuous=continuous)
            values = np.stack([_resample_gcj(item, bilinear=continuous) for item in band_grids])
            valid = np.all(np.isfinite(values), axis=0)
            alpha_u8 = np.full(valid.shape, 255, dtype=np.uint8)
            if alpha_grid is not None:
                alpha_resamp = _resample_gcj(alpha_grid, bilinear=True)
                alpha_u8 = np.rint(np.clip(np.nan_to_num(alpha_resamp, nan=0.0), 0.0, 255.0)).astype(np.uint8)
                valid &= alpha_u8 > 0

            if stretch == "native":
                rgb_u8 = continuous_rgb(values, (0.0, 255.0), gamma=1)
            elif stretch == "fixed":
                assert fixed_limits is not None
                rgb_u8 = continuous_rgb(values, fixed_limits, gamma=1)
            elif stretch == "shared":
                limits = _shared_rgb_range(dataset, file_key, band_ids, percentiles=percentiles, respect_uint8_native=False)
                rgb_u8 = continuous_rgb(values, limits, gamma=1)
            else:
                limits_list = _per_channel_rgb_ranges(dataset, file_key, band_ids, percentiles=percentiles)
                rgb_u8 = _per_channel_rgb_uint8(values, limits_list)
            rgba = rgba_with_mask(rgb_u8, alpha_u8, valid)
        return _png(rgba)


def _point(path: Path, rasterio, request):
    import numpy as np
    from rasterio.windows import Window
    from rasterio.warp import transform
    longitude, latitude = request["longitude"], request["latitude"]
    if not math.isfinite(longitude) or not math.isfinite(latitude) or not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
        raise RasterFailure("点查坐标必须是有限WGS84经纬度", "invalid_raster_point", 400)
    dataset = _open_cached_dataset(path, rasterio)
    if True:
        _validate_dataset(dataset)
        if dataset.crs is None:
            raise RasterFailure("该影像缺少坐标系（CRS），无法在地图上定位。", "raster_crs_required", 422)
        xs, ys = transform("EPSG:4326", dataset.crs, [longitude], [latitude])
        if not math.isfinite(xs[0]) or not math.isfinite(ys[0]):
            raise RasterFailure("点查坐标无法转换到栅格CRS", "invalid_raster_point", 422)
        row, column = dataset.index(xs[0], ys[0])
        if not 0 <= row < dataset.height or not 0 <= column < dataset.width:
            return {"inside": False, "column": column, "row": row, "crs": dataset.crs.to_string(), "bands": []}
        bands = []
        for index in range(dataset.count):
            value = dataset.read(index + 1, window=Window(column, row, 1, 1), masked=True)[0, 0]
            nodata = bool(np.ma.is_masked(value))
            raw = None if nodata else value.item()
            if raw is not None and (isinstance(raw, float) and not math.isfinite(raw)):
                raw, nodata = None, True
            physical = None if raw is None else _finite(raw * dataset.scales[index] + dataset.offsets[index])
            bands.append({"band": index + 1, "raw_value": raw, "physical_value": physical,
                          "unit": dataset.units[index], "is_nodata": nodata})
        return {"inside": True, "column": column, "row": row, "crs": dataset.crs.to_string(), "bands": bands}


def _zonal(path: Path, rasterio, request):
    import numpy as np
    from pyproj import Transformer
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask
    from rasterio.transform import from_bounds
    from rasterio.windows import Window, bounds as win_bounds, from_bounds as win_from_bounds
    import shapely
    from shapely.geometry import shape
    import shapely.ops

    geom_raw = request.get("geometry")
    if not isinstance(geom_raw, dict):
        raise RasterFailure("区域统计几何无效", "invalid_zonal_geometry", 400)
    try:
        geom = shapely.force_2d(shape(geom_raw))
    except Exception as exc:
        raise RasterFailure("区域统计多边形无法解析", "invalid_zonal_geometry", 400) from exc
    if geom is None or geom.is_empty or geom.geom_type not in {"Polygon", "MultiPolygon"}:
        raise RasterFailure("区域统计仅支持 Polygon 或 MultiPolygon 几何", "invalid_zonal_geometry", 400)
    n_pts = int(shapely.get_num_coordinates(geom))
    if n_pts > 20_000:
        raise RasterFailure("区域统计多边形顶点数超过 20,000 上限", "invalid_zonal_geometry", 400)
    gx0, gy0, gx1, gy1 = (float(v) for v in geom.bounds)
    if not all(math.isfinite(v) for v in (gx0, gy0, gx1, gy1)) or gx0 < -180.001 or gx1 > 180.001 or gy0 < -90.001 or gy1 > 90.001:
        raise RasterFailure("区域统计多边形必须为有效 WGS84 经纬度范围", "invalid_zonal_geometry", 400)

    dataset = _open_cached_dataset(path, rasterio)
    _validate_dataset(dataset)
    if dataset.crs is None:
        raise RasterFailure("栅格缺少已定义CRS，无法执行区域统计", "raster_crs_required", 422)

    req_bands = request.get("bands")
    if req_bands is None:
        band_ids = list(range(1, min(dataset.count, 16) + 1))
    else:
        if not isinstance(req_bands, list) or not 1 <= len(req_bands) <= 16:
            raise RasterFailure("区域统计波段参数无效", "invalid_raster_render", 400)
        band_ids = []
        for b in req_bands:
            if type(b) is not int or not 1 <= b <= dataset.count:
                raise RasterFailure("区域统计波段编号无效", "invalid_raster_render", 400)
            if b not in band_ids:
                band_ids.append(b)

    transformer = Transformer.from_crs("EPSG:4326", dataset.crs, always_xy=True)
    reproj_geom = shapely.ops.transform(lambda xs, ys: transformer.transform(xs, ys), geom)
    if not reproj_geom.is_valid:
        try:
            repaired = shapely.make_valid(reproj_geom)
            if not repaired.is_empty:
                reproj_geom = repaired
        except Exception:
            pass
    rb = reproj_geom.bounds
    if not all(math.isfinite(v) for v in rb):
        raise RasterFailure("多边形投影至栅格 CRS 后坐标无效", "invalid_zonal_geometry", 422)

    cl_left = max(rb[0], dataset.bounds.left)
    cl_bottom = max(rb[1], dataset.bounds.bottom)
    cl_right = min(rb[2], dataset.bounds.right)
    cl_top = min(rb[3], dataset.bounds.top)
    if cl_left >= cl_right or cl_bottom >= cl_top:
        return {
            "crs": dataset.crs.to_string(),
            "intersects": False,
            "sampled": False,
            "all_touched_used": False,
            "bands": [],
        }

    src_win = win_from_bounds(cl_left, cl_bottom, cl_right, cl_top, transform=dataset.transform)
    col_off = max(0, min(dataset.width - 1, int(math.floor(src_win.col_off))))
    row_off = max(0, min(dataset.height - 1, int(math.floor(src_win.row_off))))
    col_end = max(col_off + 1, min(dataset.width, int(math.ceil(src_win.col_off + src_win.width))))
    row_end = max(row_off + 1, min(dataset.height, int(math.ceil(src_win.row_off + src_win.height))))
    win_w = col_end - col_off
    win_h = row_end - row_off
    if win_w <= 0 or win_h <= 0:
        return {
            "crs": dataset.crs.to_string(),
            "intersects": False,
            "sampled": False,
            "all_touched_used": False,
            "bands": [],
        }

    win = Window(col_off, row_off, win_w, win_h)
    max_zonal_pixels = 16_000_000
    sampled = (win_w * win_h) > max_zonal_pixels
    if sampled:
        scale = min(1.0, 4096.0 / max(win_w, win_h))
        out_w = max(1, int(round(win_w * scale)))
        out_h = max(1, int(round(win_h * scale)))
        while out_w * out_h > max_zonal_pixels:
            out_w = max(1, out_w // 2)
            out_h = max(1, out_h // 2)
    else:
        out_w, out_h = win_w, win_h

    wb = win_bounds(win, dataset.transform)
    win_transform = from_bounds(*wb, out_w, out_h)
    all_touched = bool(request.get("all_touched", False))
    poly_mask = geometry_mask(
        [reproj_geom],
        out_shape=(out_h, out_w),
        transform=win_transform,
        invert=True,
        all_touched=all_touched,
    )
    all_touched_used = all_touched
    if not all_touched and int(poly_mask.sum()) == 0:
        poly_mask = geometry_mask(
            [reproj_geom],
            out_shape=(out_h, out_w),
            transform=win_transform,
            invert=True,
            all_touched=True,
        )
        if int(poly_mask.sum()) > 0:
            all_touched_used = True

    total_pixels = int(poly_mask.sum())
    if total_pixels == 0:
        return {
            "crs": dataset.crs.to_string(),
            "intersects": False,
            "sampled": sampled,
            "all_touched_used": all_touched_used,
            "bands": [],
        }

    band_results: list[dict] = []
    for b in band_ids:
        idx = b - 1
        if sampled:
            resamp = Resampling.average if _is_continuous_resampling(dataset, [b]) else Resampling.nearest
            raw = dataset.read(b, window=win, out_shape=(out_h, out_w), resampling=resamp)
        else:
            raw = dataset.read(b, window=win)
        vals = raw[poly_mask].astype("float64", copy=False)
        nd = dataset.nodatavals[idx]
        valid_mask = np.isfinite(vals)
        if nd is not None and not (isinstance(nd, float) and math.isnan(float(nd))):
            valid_mask &= (vals != float(nd))
        scaled = vals[valid_mask] * float(dataset.scales[idx]) + float(dataset.offsets[idx])
        scaled = scaled[np.isfinite(scaled)]
        valid_pixels = int(scaled.size)
        valid_ratio = round(valid_pixels / total_pixels, 4) if total_pixels > 0 else 0.0
        raw_desc = (dataset.descriptions[idx] if dataset.descriptions and idx < len(dataset.descriptions) else None)
        entry = {
            "band": b,
            "description": raw_desc[:120] if raw_desc else None,
            "unit": dataset.units[idx],
            "total_pixels": total_pixels,
            "valid_pixels": valid_pixels,
            "valid_ratio": valid_ratio,
            "min": None,
            "max": None,
            "mean": None,
            "std": None,
            "sum": None,
            "p10": None,
            "p25": None,
            "p50": None,
            "p75": None,
            "p90": None,
        }
        if valid_pixels > 0:
            pcts = np.percentile(scaled, [10, 25, 50, 75, 90])
            entry.update({
                "min": _finite(scaled.min()),
                "max": _finite(scaled.max()),
                "mean": _finite(scaled.mean()),
                "std": _finite(scaled.std()),
                "sum": _finite(scaled.sum()),
                "p10": _finite(pcts[0]),
                "p25": _finite(pcts[1]),
                "p50": _finite(pcts[2]),
                "p75": _finite(pcts[3]),
                "p90": _finite(pcts[4]),
            })
        band_results.append(entry)

    return {
        "crs": dataset.crs.to_string(),
        "intersects": True,
        "sampled": sampled,
        "all_touched_used": all_touched_used,
        "bands": band_results,
    }


def _run(request):
    if not isinstance(request, dict) or not isinstance(request.get("path"), str):
        raise RasterFailure("栅格请求无效")
    allowed_root = request.get("allowed_root")
    if allowed_root is not None and not isinstance(allowed_root, str):
        raise RasterFailure("栅格请求无效")
    path = _path(request["path"], allowed_root=allowed_root)
    try:
        import rasterio
    except ImportError as exc:
        raise RasterFailure("当前环境缺少 rasterio，暂无法预览栅格。", "raster_not_ready", 503) from exc
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_PAM_ENABLED="NO", GDAL_VRT_ENABLE_PYTHON="NO", PROJ_NETWORK="OFF"):
        mode = request.get("mode", "info")
        keys = set(request)
        if mode == "info" and {"mode", "path"} <= keys <= {"mode", "path", "allowed_root"}:
            return _inspect(path, rasterio)
        if mode == "tile" and {"mode", "path", "z", "x", "y", "rendering"} <= keys <= {"mode", "path", "z", "x", "y", "rendering", "datum", "overview_path", "allowed_root"}:
            return {"png": base64.b64encode(_tile(path, rasterio, request)).decode("ascii")}
        if mode == "point" and {"mode", "path", "longitude", "latitude"} <= keys <= {"mode", "path", "longitude", "latitude", "allowed_root"} \
                and isinstance(request["longitude"], (int, float)) and not isinstance(request["longitude"], bool) \
                and isinstance(request["latitude"], (int, float)) and not isinstance(request["latitude"], bool):
            return _point(path, rasterio, request)
        if mode == "zonal" and {"mode", "path", "geometry"} <= keys <= {"mode", "path", "geometry", "bands", "all_touched", "allowed_root"}:
            return _zonal(path, rasterio, request)
    raise RasterFailure("栅格处理模式或参数无效")


def _handle_payload(raw_bytes: bytes) -> str:
    try:
        if len(raw_bytes) > MAX_RASTER_REQUEST_BYTES:
            raise RasterFailure("栅格请求参数超过限制", "invalid_raster", 400)
        request = json.loads(raw_bytes)
        response = _run(request)
    except RasterFailure as exc:
        response = {"error": exc.message, "code": exc.code, "status": exc.status}
    except Exception:
        response = {"error": "GeoTIFF无效或处理资源超过安全限制", "code": "invalid_raster", "status": 422}
    return json.dumps(response, ensure_ascii=False, allow_nan=False)


def main():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MAX_RASTER_CACHE_BYTES, MAX_RASTER_CACHE_BYTES))
        if "--loop" not in sys.argv[1:]:
            resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
    except ImportError:
        pass
    if "--loop" in sys.argv[1:]:
        while True:
            line = sys.stdin.buffer.readline(MAX_RASTER_REQUEST_BYTES + 2)
            if not line:
                break
            sys.stdout.write(_handle_payload(line.rstrip(b"\r\n")) + "\n")
            sys.stdout.flush()
        return
    sys.stdout.write(_handle_payload(sys.stdin.buffer.read(MAX_RASTER_REQUEST_BYTES + 1)))


if __name__ == "__main__":
    main()
