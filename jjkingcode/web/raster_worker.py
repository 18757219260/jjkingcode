"""Inspect and render one local TIFF in a bounded, disposable GIS process."""
from __future__ import annotations

import base64
import json
import math
from pathlib import Path
import re
import struct
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


class RasterFailure(Exception):
    def __init__(self, message: str, code: str = "invalid_raster", status: int = 422):
        self.message, self.code, self.status = message, code, status


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise RasterFailure("GeoTIFF包含非有限空间元数据")
    return number


def _path(value):
    if not isinstance(value, str):
        raise RasterFailure("栅格输入无效")
    path = Path(value)
    if path.name != "source.tif" and not re.fullmatch(r"[a-f0-9]{64}\.tif", path.name):
        raise RasterFailure("栅格输入无效")
    try:
        info = path.lstat()
    except OSError as exc:
        raise RasterFailure("GeoTIFF不可用") from exc
    import stat
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 512 * 1024 * 1024:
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
    if pixels > 250_000_000:
        raise RasterFailure("栅格像元数量超出安全限制", "raster_too_large", 413)
    return pixels


def _inspect(path: Path, rasterio):
    from rasterio.warp import transform_bounds
    with rasterio.open(path, "r", sharing=False) as dataset:
        pixels = _validate_dataset(dataset)
        bands = []
        for index in range(dataset.count):
            nodata = dataset.nodatavals[index]
            nodata_is_nan = nodata is not None and math.isnan(float(nodata))
            bands.append({
                "index": index + 1,
                "dtype": dataset.dtypes[index],
                "color_interpretation": dataset.colorinterp[index].name,
                "unit": dataset.units[index],
                "scale": _finite(dataset.scales[index]),
                "offset": _finite(dataset.offsets[index]),
                "nodata": None if nodata is None or nodata_is_nan else _finite(nodata),
                "nodata_is_nan": nodata_is_nan,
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
    import numpy as np
    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data) & 0xffffffff)
    height, width, channels = rgba.shape
    rows = b"".join(b"\x00" + rgba[row].tobytes() for row in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b"")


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


def _fixed_tile(dataset, rendering, grid):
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
    rows, cols = np.indices((256, 256), dtype=np.float64)
    x, y = grid * (cols.ravel() + 0.5, rows.ravel() + 0.5)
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
    from rasterio.warp import reproject
    z, x, y = request["z"], request["x"], request["y"]
    if type(z) is not int or type(x) is not int or type(y) is not int or not 0 <= z <= 22 or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
        raise RasterFailure("瓦片坐标超出XYZ范围", "invalid_raster_tile", 400)
    rendering = request["rendering"]
    if not isinstance(rendering, dict) or rendering.get("mode") not in {"singleband", "rgb", "fixed"}:
        raise RasterFailure("栅格渲染参数无效", "invalid_raster_render", 400)
    with rasterio.open(path, "r", sharing=False) as dataset:
        _validate_dataset(dataset)
        if dataset.crs is None:
            raise RasterFailure("栅格缺少已定义CRS；不会猜测坐标系", "raster_crs_required", 422)
        world = 20037508.342789244
        span = 2 * world / (2 ** z)
        west, east = -world + x * span, -world + (x + 1) * span
        north, south = world - y * span, world - (y + 1) * span
        target_transform = from_bounds(west, south, east, north, 256, 256)
        if rendering["mode"] == "fixed":
            try:
                return _fixed_tile(dataset, rendering, target_transform)
            except ValueError as exc:
                raise RasterFailure("固定显示方案无效或不适用于此栅格", "invalid_raster_render", 422) from exc

        def band_values(number):
            if type(number) is not int or not 1 <= number <= dataset.count:
                raise RasterFailure("栅格波段编号无效", "invalid_raster_render", 400)
            target = np.full((256, 256), np.nan, dtype="float64")
            nodata = dataset.nodatavals[number - 1]
            reproject(source=rasterio.band(dataset, number), destination=target,
                src_transform=dataset.transform, src_crs=dataset.crs, src_nodata=nodata,
                dst_transform=target_transform, dst_crs="EPSG:3857", dst_nodata=np.nan,
                resampling=Resampling.nearest, num_threads=1)
            target = target * dataset.scales[number - 1] + dataset.offsets[number - 1]
            target[~np.isfinite(target)] = np.nan
            return target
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
            values = band_values(band)
            valid = np.isfinite(values)
            scaled = np.clip((values - low) / (high - low), 0, 1)
            for channel, colors in enumerate(_palette(scaled, palette)):
                rgba[:, :, channel] = np.where(valid, colors, 0).astype("uint8")
            rgba[:, :, 3] = valid.astype("uint8") * 255
        else:
            if set(rendering) != {"mode", "bands"} or not isinstance(rendering["bands"], list) or len(rendering["bands"]) != 3 \
                    or len(set(rendering["bands"])) != 3:
                raise RasterFailure("RGB渲染必须指定三个不同波段", "invalid_raster_render", 400)
            values = [band_values(number) for number in rendering["bands"]]
            valid = np.logical_and.reduce([np.isfinite(item) for item in values])
            for index, item in enumerate(values):
                dtype = dataset.dtypes[rendering["bands"][index] - 1]
                try:
                    limits = np.iinfo(dtype)
                except ValueError as exc:
                    raise RasterFailure("RGB显示仅自动拉伸整数波段；浮点波段请先导出明确的8位/16位显示图层", "invalid_raster_render", 422) from exc
                scale, offset = dataset.scales[rendering["bands"][index] - 1], dataset.offsets[rendering["bands"][index] - 1]
                low = min(limits.min * scale + offset, limits.max * scale + offset)
                high = max(limits.min * scale + offset, limits.max * scale + offset)
                if not math.isfinite(low) or not math.isfinite(high) or low >= high:
                    raise RasterFailure("RGB波段scale/offset无效", "invalid_raster_render", 422)
                scaled = np.clip((item - low) / (high - low), 0, 1)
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
    with rasterio.open(path, "r", sharing=False) as dataset:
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
        if mode == "tile" and set(request) == {"mode", "path", "z", "x", "y", "rendering"}:
            return {"png": base64.b64encode(_tile(path, rasterio, request)).decode("ascii")}
        if mode == "point" and set(request) == {"mode", "path", "longitude", "latitude"} \
                and isinstance(request["longitude"], (int, float)) and not isinstance(request["longitude"], bool) \
                and isinstance(request["latitude"], (int, float)) and not isinstance(request["latitude"], bool):
            return _point(path, rasterio, request)
    raise RasterFailure("栅格处理模式或参数无效")


def main():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024 * 1024, 1024 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
        request = json.loads(sys.stdin.buffer.read(8193))
        response = _run(request)
    except RasterFailure as exc:
        response = {"error": exc.message, "code": exc.code, "status": exc.status}
    except Exception:
        response = {"error": "GeoTIFF无效或处理资源超过安全限制", "code": "invalid_raster", "status": 422}
    sys.stdout.write(json.dumps(response, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
