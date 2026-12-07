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
import re
import struct
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
_user_site = os.environ.get("JJKINGCODE_USER_SITE", "").strip()
if _user_site and Path(_user_site).is_dir() and _user_site not in sys.path:
    sys.path.append(_user_site)

from jjkingcode.web.gis_constants import (
    MAX_MAP_ZOOM,
    MAX_RASTER_CACHE_BYTES,
    MAX_RASTER_PIXELS,
    MAX_RASTER_SOURCE_BYTES,
    RASTER_SUFFIXES,
)

_QUANTILE_CACHE: OrderedDict[tuple[str, int, int, tuple[int, ...]], tuple[tuple[float, float], ...]] = OrderedDict()
_QUANTILE_CACHE_MAX = 64
_OVERVIEW_CACHE: OrderedDict[tuple[str, int, int, int], object] = OrderedDict()
_OVERVIEW_CACHE_MAX = 24
_DATASET_CACHE: OrderedDict[tuple[str, int, int, int, int], object] = OrderedDict()
_DATASET_CACHE_MAX = 8
SPARSE_INSPECT_PIXEL_THRESHOLD = 4_000_000
NATIVE_TILE_PIXEL_THRESHOLD = 20_000_000


def _close_cached_datasets() -> None:
    while _DATASET_CACHE:
        _, ds = _DATASET_CACHE.popitem(last=False)
        try:
            ds.close()
        except Exception:
            pass


atexit.register(_close_cached_datasets)


def _open_cached_dataset(path: Path, rasterio):
    st = path.stat()
    key = (str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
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


def _path(value):
    if not isinstance(value, str):
        raise RasterFailure("栅格输入无效")
    path = Path(value)
    if path.suffix.lower() not in RASTER_SUFFIXES:
        raise RasterFailure("栅格输入无效")
    try:
        info = path.lstat()
    except OSError as exc:
        raise RasterFailure("GeoTIFF不可用") from exc
    import stat
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_RASTER_SOURCE_BYTES:
        raise RasterFailure("GeoTIFF大小或文件类型超出安全限制", "raster_too_large", 413)
    with path.open("rb") as source:
        if source.read(4) not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
            raise RasterFailure("文件不是有效TIFF")
    return path


def _validate_dataset(dataset):
    if dataset.driver != "GTiff" or not 1 <= dataset.count <= 64:
        raise RasterFailure("不支持的栅格驱动或波段数量")
    if not 1 <= dataset.width <= 1_000_000 or not 1 <= dataset.height <= 1_000_000:
        raise RasterFailure("栅格尺寸超出安全限制", "raster_too_large", 413)
    pixels = dataset.width * dataset.height
    if pixels > MAX_RASTER_PIXELS:
        raise RasterFailure("栅格像元数量超出安全限制", "raster_too_large", 413)
    return pixels


def _sample_dataset_bands(dataset, band_ids: list[int], grid_n: int = 16, patch_px: int = 4) -> dict[int, object]:
    """Sample band values quickly using internal overviews or sparse window reads."""
    import numpy as np
    from rasterio.enums import Resampling
    from rasterio.windows import Window

    if not band_ids:
        return {}
    has_overviews = all(bool(dataset.overviews(b)) for b in band_ids)
    if has_overviews or dataset.width * dataset.height <= SPARSE_INSPECT_PIXEL_THRESHOLD:
        sample_h, sample_w = min(dataset.height, 256), min(dataset.width, 256)
        arr = dataset.read(
            band_ids,
            out_shape=(len(band_ids), sample_h, sample_w),
            resampling=Resampling.nearest,
        ).astype("float64", copy=False)
        return {b: arr[i] for i, b in enumerate(band_ids)}

    chunks: list[list[object]] = [[] for _ in band_ids]
    if _is_tiled(dataset):
        pw = min(patch_px, dataset.width)
        ph = min(patch_px, dataset.height)
        xs = np.linspace(0, max(0, dataset.width - pw), min(grid_n, dataset.width), dtype=int)
        ys = np.linspace(0, max(0, dataset.height - ph), min(grid_n, dataset.height), dtype=int)
        for y in ys:
            for x in xs:
                block = dataset.read(band_ids, window=Window(int(x), int(y), pw, ph)).astype("float64", copy=False)
                for i in range(len(band_ids)):
                    chunks[i].append(block[i].ravel())
    else:
        rows_n = min(24, dataset.height)
        out_w = min(dataset.width, 256)
        ys = np.linspace(0, dataset.height - 1, rows_n, dtype=int)
        for y in ys:
            row_arr = dataset.read(
                band_ids,
                window=Window(0, int(y), dataset.width, 1),
                out_shape=(len(band_ids), 1, out_w),
                resampling=Resampling.nearest,
            ).astype("float64", copy=False)
            for i in range(len(band_ids)):
                chunks[i].append(row_arr[i].ravel())

    return {
        b: np.concatenate(chunks[i]) if chunks[i] else np.empty(0, dtype="float64")
        for i, b in enumerate(band_ids)
    }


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
                cell = dataset.read(band_ids, window=Window(int(x), int(y), 1, 1)).astype("float64", copy=False)
                for i, b in enumerate(band_ids):
                    grids[b][r, c] = cell[i, 0, 0]
    else:
        rows_n = min(24, height)
        cols_n = min(width, 96)
        ys = np.linspace(row_off, row_off + height - 1, rows_n, dtype=int)
        grids = {b: np.empty((rows_n, cols_n), dtype="float64") for b in band_ids}
        for r, y in enumerate(ys):
            row_arr = dataset.read(
                band_ids,
                window=Window(col_off, int(y), width, 1),
                out_shape=(len(band_ids), 1, cols_n),
                resampling=Resampling.nearest,
            ).astype("float64", copy=False)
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
            "driver": "GTiff", "width": dataset.width, "height": dataset.height, "pixel_count": pixels,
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
    dataset = _open_cached_dataset(path, rasterio)
    if True:
        _validate_dataset(dataset)
        if dataset.crs is None:
            raise RasterFailure("栅格缺少已定义CRS；不会猜测坐标系", "raster_crs_required", 422)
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

        def render_bands(band_numbers: list[int], *, continuous: bool) -> list[object]:
            for number in band_numbers:
                if type(number) is not int or not 1 <= number <= dataset.count:
                    raise RasterFailure("栅格波段编号无效", "invalid_raster_render", 400)
            resamp = Resampling.bilinear if continuous else Resampling.nearest
            has_overviews = all(bool(dataset.overviews(number)) for number in band_numbers)
            if has_overviews or src_win_pixels <= NATIVE_TILE_PIXEL_THRESHOLD or not is_north_up:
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
                return out

            if isinstance(overview_path, str):
                try:
                    ovr_ds = _open_cached_dataset(_path(overview_path), rasterio)
                    if ovr_ds.count >= max(band_numbers) and ovr_ds.crs == dataset.crs:
                        out = []
                        for number in band_numbers:
                            target = np.full(dst_shape, np.nan, dtype="float64")
                            nodata = ovr_ds.nodatavals[number - 1]
                            reproject(
                                source=rasterio.band(ovr_ds, number), destination=target,
                                src_transform=ovr_ds.transform, src_crs=ovr_ds.crs, src_nodata=nodata,
                                dst_transform=dst_transform, dst_crs="EPSG:3857", dst_nodata=np.nan,
                                resampling=resamp, num_threads=1,
                            )
                            target = target * ovr_ds.scales[number - 1] + ovr_ds.offsets[number - 1]
                            target[~np.isfinite(target)] = np.nan
                            out.append(target)
                        return out
                except Exception:
                    pass

            total_pixels = dataset.width * dataset.height
            if src_win_pixels >= 0.45 * total_pixels:
                st = path.stat()
                missing = [
                    number for number in band_numbers
                    if (str(path), st.st_mtime_ns, st.st_size, number) not in _OVERVIEW_CACHE
                ]
                if missing:
                    coarse_missing = _read_coarse_band_grid(
                        dataset, missing, 0, 0, dataset.width, dataset.height, grid_n=24,
                    )
                    for number in missing:
                        o_key = (str(path), st.st_mtime_ns, st.st_size, number)
                        _OVERVIEW_CACHE[o_key] = coarse_missing[number]
                        if len(_OVERVIEW_CACHE) > _OVERVIEW_CACHE_MAX:
                            _OVERVIEW_CACHE.popitem(last=False)
                out = []
                for number in band_numbers:
                    o_key = (str(path), st.st_mtime_ns, st.st_size, number)
                    coarse = _OVERVIEW_CACHE[o_key]
                    _OVERVIEW_CACHE.move_to_end(o_key)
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
                return out

            coarse_win = _read_coarse_band_grid(
                dataset, band_numbers, col_off, row_off, win_w, win_h, grid_n=20,
            )
            b_left, b_bottom, b_right, b_top = win_bounds(Window(col_off, row_off, win_w, win_h), dataset.transform)
            out = []
            for number in band_numbers:
                coarse = coarse_win[number]
                target = np.full(dst_shape, np.nan, dtype="float64")
                reproject(
                    source=coarse, destination=target,
                    src_transform=from_bounds(b_left, b_bottom, b_right, b_top, coarse.shape[1], coarse.shape[0]),
                    src_crs=dataset.crs, src_nodata=np.nan,
                    dst_transform=dst_transform, dst_crs="EPSG:3857", dst_nodata=np.nan,
                    resampling=resamp, num_threads=1,
                )
                target[~np.isfinite(target)] = np.nan
                out.append(target)
            return out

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
            values = _resample_gcj(render_bands([band], continuous=continuous)[0], bilinear=continuous)
            valid = np.isfinite(values)
            scaled = np.clip((values - low) / (high - low), 0, 1)
            for channel, colors in enumerate(_palette(scaled, palette)):
                rgba[:, :, channel] = np.where(valid, colors, 0).astype("uint8")
            rgba[:, :, 3] = valid.astype("uint8") * 255
        else:
            if set(rendering) != {"mode", "bands"} or not isinstance(rendering["bands"], list) or len(rendering["bands"]) != 3 \
                    or len(set(rendering["bands"])) != 3:
                raise RasterFailure("RGB渲染必须指定三个不同波段", "invalid_raster_render", 400)
            band_ids = rendering["bands"]
            continuous = _is_continuous_resampling(dataset, band_ids)
            values = [_resample_gcj(item, bilinear=continuous) for item in render_bands(band_ids, continuous=continuous)]
            valid = np.logical_and.reduce([np.isfinite(item) for item in values])
            is_native_uint8 = all(
                dataset.dtypes[num - 1] == "uint8"
                and dataset.scales[num - 1] == 1.0
                and dataset.offsets[num - 1] == 0.0
                for num in band_ids
            )
            if is_native_uint8:
                band_limits: tuple[tuple[float, float], ...] = ((0.0, 255.0), (0.0, 255.0), (0.0, 255.0))
            else:
                st = path.stat()
                q_key = (str(path), st.st_mtime_ns, st.st_size, tuple(band_ids))
                cached_q = _QUANTILE_CACHE.get(q_key)
                if cached_q is not None:
                    _QUANTILE_CACHE.move_to_end(q_key)
                    band_limits = cached_q
                else:
                    sampled_rgb = _sample_dataset_bands(dataset, band_ids)
                    computed_limits: list[tuple[float, float]] = []
                    for num in band_ids:
                        arr = sampled_rgb[num]
                        nd = dataset.nodatavals[num - 1]
                        mask = np.isfinite(arr)
                        if nd is not None and not (isinstance(nd, float) and math.isnan(nd)):
                            mask &= (arr != float(nd))
                        scaled_arr = arr * dataset.scales[num - 1] + dataset.offsets[num - 1]
                        v = scaled_arr[mask]
                        v = v[np.isfinite(v)]
                        if v.size:
                            low_val, high_val = np.percentile(v, [2, 98])
                            ch_low, ch_high = float(low_val), float(high_val)
                            if not (math.isfinite(ch_low) and math.isfinite(ch_high) and ch_low < ch_high):
                                ch_low, ch_high = float(v.min()), float(v.max())
                        else:
                            ch_low, ch_high = 0.0, 1.0
                        if not (math.isfinite(ch_low) and math.isfinite(ch_high) and ch_low < ch_high):
                            try:
                                dinfo = np.iinfo(dataset.dtypes[num - 1])
                                sc, off = dataset.scales[num - 1], dataset.offsets[num - 1]
                                ch_low = min(dinfo.min * sc + off, dinfo.max * sc + off)
                                ch_high = max(dinfo.min * sc + off, dinfo.max * sc + off)
                            except ValueError:
                                ch_low, ch_high = (ch_low - 1.0, ch_low + 1.0) if math.isfinite(ch_low) else (0.0, 1.0)
                        if not math.isfinite(ch_low) or not math.isfinite(ch_high) or ch_low >= ch_high:
                            raise RasterFailure("RGB波段显示范围无效", "invalid_raster_render", 422)
                        computed_limits.append((ch_low, ch_high))
                    band_limits = tuple(computed_limits)
                    _QUANTILE_CACHE[q_key] = band_limits
                    if len(_QUANTILE_CACHE) > _QUANTILE_CACHE_MAX:
                        _QUANTILE_CACHE.popitem(last=False)
            for index, item in enumerate(values):
                ch_low, ch_high = band_limits[index]
                scaled = np.clip((item - ch_low) / (ch_high - ch_low), 0, 1)
                rgba[:, :, index] = np.where(valid, scaled * 255, 0).astype("uint8")
            rgba[:, :, 3] = valid.astype("uint8") * 255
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
            raise RasterFailure("栅格缺少已定义CRS；不会猜测坐标系", "raster_crs_required", 422)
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


def _run(request):
    if not isinstance(request, dict) or not isinstance(request.get("path"), str):
        raise RasterFailure("栅格请求无效")
    path = _path(request["path"])
    try:
        import rasterio
    except ImportError as exc:
        raise RasterFailure("栅格预览需要可选依赖rasterio；不会自动安装", "raster_not_ready", 503) from exc
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF"):
        mode = request.get("mode", "info")
        if mode == "info" and set(request) == {"mode", "path"}:
            return _inspect(path, rasterio)
        if mode == "tile" and {"mode", "path", "z", "x", "y", "rendering"} <= set(request) <= {"mode", "path", "z", "x", "y", "rendering", "datum", "overview_path"}:
            return {"png": base64.b64encode(_tile(path, rasterio, request)).decode("ascii")}
        if mode == "point" and set(request) == {"mode", "path", "longitude", "latitude"} \
                and isinstance(request["longitude"], (int, float)) and not isinstance(request["longitude"], bool) \
                and isinstance(request["latitude"], (int, float)) and not isinstance(request["latitude"], bool):
            return _point(path, rasterio, request)
    raise RasterFailure("栅格处理模式或参数无效")


def _handle_payload(raw_bytes: bytes) -> str:
    try:
        if len(raw_bytes) > 8192:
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
            line = sys.stdin.buffer.readline(8194)
            if not line:
                break
            sys.stdout.write(_handle_payload(line.rstrip(b"\r\n")) + "\n")
            sys.stdout.flush()
        return
    sys.stdout.write(_handle_payload(sys.stdin.buffer.read(8193)))


if __name__ == "__main__":
    main()
