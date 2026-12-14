"""Bounded, non-executable output formats shared by every Skill."""
from __future__ import annotations

import csv
import html
from html.parser import HTMLParser
import io
import json
import math
from pathlib import Path

from jjkingcode.common.media import IMAGE_EXTENSIONS, MediaError
from jjkingcode.common.raster_formats import (
    classify_direct_raster_head,
    has_jp2_magic,
    has_tiff_magic,
    is_aaigrid_header,
    is_srtm_hgt_meta,
)
from .file_responses import AUDIO_MIME_BY_SUFFIX
from .gis_constants import RASTER_SUFFIXES

_TIFF_MAGICS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_PARQUET_MAGIC = b"PAR1"
_HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
_NETCDF_MAGICS = (b"CDF\x01", b"CDF\x02", b"CDF\x05", _HDF5_MAGIC)


PREVIEW_BYTES = 2 * 1024 * 1024
GEOJSON_PREVIEW_BYTES = 8 * 1024 * 1024
IMAGE_PREVIEW_BYTES = 32 * 1024 * 1024
TEXT_BYTES = 256 * 1024
MAX_ROWS = 200
MAX_COLUMNS = 32
MAX_CHART_POINTS = 5000

_TEXT_PREVIEW_SUFFIXES = frozenset({
    ".txt", ".md", ".log", ".py", ".ts", ".tsx", ".js", ".jsx",
    ".yaml", ".yml", ".toml", ".xml", ".sql", ".sh", ".r",
    ".ini", ".cfg", ".css", ".ipynb", ".svg",
})
_IMAGE_PREVIEW_SUFFIXES = IMAGE_EXTENSIONS
_IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def decode_text_bytes(data: bytes, *, truncated: bool = False) -> str:
    """Decode UTF-8 (BOM-safe) or GB18030 text strictly on non-truncated bodies."""
    sample = data[:-4] if truncated and len(data) > 4 else data
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            sample.decode(encoding, errors="strict")
            return data.decode(encoding, errors="strict" if not truncated else "ignore")
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("utf-8", data, 0, 1, "neither UTF-8 nor GB18030")


def _invalid(message: str):
    raise MediaError(message, code="invalid_artifact_preview", status=422)


def _number(value) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def _json(data: bytes):
    def invalid_constant(value):
        raise ValueError("non-finite number")
    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite number")
        return number
    try:
        return json.loads(data.decode("utf-8-sig"), parse_constant=invalid_constant, parse_float=finite_float)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise MediaError("结果不是有效的有限值 UTF-8 JSON", code="invalid_artifact_preview") from exc


def validate_chart(value: dict) -> dict:
    allowed = {"type", "chart_type", "title", "x_label", "y_label", "x", "series"}
    if not isinstance(value, dict) or set(value) - allowed or value.get("type") != "chart":
        _invalid("图表使用 type=chart 的结构化 JSON，不接受可执行 ECharts options")
    chart_type = value.get("chart_type", "line")
    if chart_type not in {"line", "bar", "scatter"}:
        _invalid("图表类型仅支持 line、bar、scatter")
    for key in ("title", "x_label", "y_label"):
        if key in value and (not isinstance(value[key], str) or len(value[key]) > 200):
            _invalid("图表标题/坐标标签须为不超过200字符的文本")
    x, series = value.get("x"), value.get("series")
    if not isinstance(x, list) or not 1 <= len(x) <= MAX_CHART_POINTS:
        _invalid(f"图表 x 须为1至{MAX_CHART_POINTS}项的数组；更大结果请下载原文件")
    if any(not (_number(item) or isinstance(item, str) and len(item) <= 200) for item in x):
        _invalid("图表 x 只接受有限数字或短文本")
    if chart_type == "scatter" and any(not _number(item) for item in x):
        _invalid("散点图 x 只接受有限数字")
    cap = 3 if chart_type == "scatter" else 8
    if not isinstance(series, list) or not 1 <= len(series) <= cap:
        _invalid(f"此图表最多支持{cap}个系列；更多系列请拆成小图或表格")
    names = set()
    for item in series:
        if not isinstance(item, dict) or set(item) != {"name", "values"}:
            _invalid("每个图表系列仅包含 name 和 values")
        name, values = item["name"], item["values"]
        if not isinstance(name, str) or not 1 <= len(name) <= 100 or name in names:
            _invalid("图表系列名称须非空且唯一")
        names.add(name)
        if not isinstance(values, list) or len(values) != len(x):
            _invalid("图表系列与 x 长度必须一致")
        if any(item is not None and not _number(item) for item in values):
            _invalid("图表数值只能是有限数字或 null")
    return {**value, "chart_type": chart_type}


def validate_geojson(value: dict, *, max_features: int = 1000, max_vertices: int = 20000) -> dict:
    if not isinstance(value, dict):
        _invalid("GeoJSON 须为对象")
    crs = value.get("crs")
    if crs is not None:
        properties = crs.get("properties") if isinstance(crs, dict) else None
        name = properties.get("name") if isinstance(properties, dict) else None
        if name not in {"EPSG:4326", "urn:ogc:def:crs:OGC:1.3:CRS84", "urn:ogc:def:crs:EPSG::4326"}:
            _invalid("GeoJSON 预览只接受 WGS84 经纬度；请先显式转换坐标系")
    vertices = 0
    features = 0
    bounds = [180.0, 90.0, -180.0, -90.0]

    def position(point):
        nonlocal vertices
        if not isinstance(point, list) or len(point) not in (2, 3) or any(not _number(n) for n in point):
            _invalid("GeoJSON 坐标须为有限数值 [经度, 纬度]（可含高程）")
        if not -180 <= point[0] <= 180 or not -90 <= point[1] <= 90:
            _invalid("GeoJSON 坐标超出经纬度范围，请先转换为 WGS84")
        vertices += 1
        if vertices > max_vertices:
            _invalid(f"GeoJSON 超过{max_vertices}个预览顶点；请简化几何或下载原文件")
        bounds[0], bounds[1] = min(bounds[0], point[0]), min(bounds[1], point[1])
        bounds[2], bounds[3] = max(bounds[2], point[0]), max(bounds[3], point[1])

    def line(points, *, ring=False):
        if not isinstance(points, list) or len(points) < (4 if ring else 2):
            _invalid("GeoJSON 线或环的坐标数量无效")
        for point in points:
            position(point)
        if ring and points[0] != points[-1]:
            _invalid("GeoJSON 多边形环必须闭合")

    def geometry(item, depth=0):
        if item is None:
            return
        if not isinstance(item, dict) or depth > 8:
            _invalid("GeoJSON 几何结构无效或嵌套过深")
        kind, coords = item.get("type"), item.get("coordinates")
        if kind == "GeometryCollection":
            children = item.get("geometries")
            if not isinstance(children, list) or len(children) > max_features:
                _invalid("GeoJSON 几何集合超限或无效")
            for child in children:
                if child is None:
                    _invalid("GeoJSON 几何集合不能包含 null 几何")
                geometry(child, depth + 1)
        elif kind == "Point":
            position(coords)
        elif kind == "LineString":
            line(coords)
        elif kind in {"MultiPoint", "MultiLineString", "Polygon", "MultiPolygon"}:
            if not isinstance(coords, list) or len(coords) > max_vertices:
                _invalid("GeoJSON 坐标集合无效或过大")
            for part in coords:
                if kind == "MultiPoint":
                    position(part)
                elif kind == "MultiLineString":
                    line(part)
                elif kind == "Polygon":
                    line(part, ring=True)
                else:
                    geometry({"type": "Polygon", "coordinates": part}, depth + 1)
        else:
            _invalid("不支持或无效的 GeoJSON 几何类型")

    def feature(item):
        nonlocal features
        if not isinstance(item, dict) or item.get("type") != "Feature":
            _invalid("GeoJSON Feature 无效")
        if item.get("properties") is not None and not isinstance(item["properties"], dict):
            _invalid("GeoJSON properties 须为对象或 null")
        features += 1
        if features > max_features:
            _invalid(f"GeoJSON 超过{max_features}个预览要素；请拆分或下载原文件")
        geometry(item.get("geometry"))

    if value.get("type") == "FeatureCollection":
        items = value.get("features")
        if not isinstance(items, list) or len(items) > max_features:
            _invalid(f"GeoJSON features 无效或超过{max_features}项")
        for item in items:
            feature(item)
    elif value.get("type") == "Feature":
        feature(value)
    else:
        geometry(value)
    return {"feature_count": features, "vertex_count": vertices,
            "bounds": bounds if vertices else None}


class _StaticReport(HTMLParser):
    """Allow only report structure; no links, CSS, images, forms or executable nodes."""
    _tags = set("article section div span p br hr h1 h2 h3 h4 h5 h6 table thead tbody tfoot tr th td caption ul ol li pre code strong b em i small blockquote dl dt dd".split())
    _blocked = {"script", "style", "iframe", "object", "embed", "svg", "math", "template", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.blocked = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._blocked:
            self.blocked += 1
        if self.blocked or tag not in self._tags:
            return
        safe = []
        for key, value in attrs:
            if key in {"colspan", "rowspan"} and value and value.isdigit() and 1 <= int(value) <= 100:
                safe.append(f' {key}="{int(value)}"')
        self.parts.append(f"<{tag}{''.join(safe)}>")

    def handle_startendtag(self, tag, attrs):
        if tag not in self._blocked:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in self._blocked:
            self.blocked = max(0, self.blocked - 1)
            return
        if not self.blocked and tag in self._tags and tag not in {"br", "hr"}:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.blocked:
            self.parts.append(html.escape(data))


def static_report(data: bytes) -> bytes:
    parser = _StaticReport()
    try:
        parser.feed(data.decode("utf-8-sig"))
        parser.close()
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise MediaError("HTML 报告不是可预览的 UTF-8 文本") from exc
    prefix = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
              '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; '
              'style-src &#39;unsafe-inline&#39;; form-action &#39;none&#39;; base-uri &#39;none&#39;">'
              '<meta name="viewport" content="width=device-width, initial-scale=1">'
              '<title>静态结果预览</title><style>body{font:16px/1.6 system-ui,sans-serif;margin:20px;overflow-wrap:anywhere}'
              'table{border-collapse:collapse;max-width:100%}th,td{border:1px solid #ccc;padding:6px 10px}'
              'pre{white-space:pre-wrap}</style></head><body>')
    return (prefix + ''.join(parser.parts) + '</body></html>').encode("utf-8")


def describe(filename: str, data: bytes, *, size_bytes: int | None = None) -> tuple[str, str, dict]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".viz":
        from .viz_service import parse_viz
        document = parse_viz(data)
        return "application/vnd.jjkingcode.viz+json", "viz", {"viz_kind": document["kind"], "viz_version": document["version"]}
    if suffix == ".pdf":
        if not data.startswith(b"%PDF-"):
            _invalid("PDF扩展名与实际内容不符")
        return "application/pdf", "document", {"preview": "page_text"}
    if suffix == ".xlsx":
        if not data.startswith(b"PK\x03\x04"):
            _invalid("XLSX扩展名与实际内容不符")
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "workbook", {}
    if suffix == ".xls":
        if not data.startswith(_OLE2_MAGIC):
            _invalid("XLS扩展名与实际内容不符")
        return "application/vnd.ms-excel", "workbook", {}
    if suffix == ".parquet":
        if not data.startswith(_PARQUET_MAGIC):
            _invalid("Parquet扩展名与实际内容不符")
        return "application/vnd.apache.parquet", "table", {}
    if suffix in {".nc", ".h5", ".hdf"}:
        valid = data.startswith(_NETCDF_MAGICS) if suffix == ".nc" else data.startswith(_HDF5_MAGIC)
        if not valid:
            return "application/octet-stream", "download", {"reason": "此文件不是可在线解析的 NetCDF/HDF5 格式，请下载查看。"}
        ctype = "application/x-netcdf" if suffix == ".nc" else "application/x-hdf5"
        return ctype, "text", {"preview": "scientific_metadata"}
    if suffix == ".docx":
        if not data.startswith(b"PK\x03\x04"):
            _invalid("DOCX扩展名与实际内容不符")
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "document", {"preview": "page_text"}
    if suffix == ".pptx":
        if not data.startswith(b"PK\x03\x04"):
            _invalid("PPTX扩展名与实际内容不符")
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation", "document", {"preview": "page_text"}
    if suffix in RASTER_SUFFIXES:
        if suffix in {".tif", ".tiff", ".geotiff"}:
            if has_tiff_magic(data):
                return "image/tiff", "raster", {"spatial_metadata_verified": False}
            _invalid("TIFF扩展名与实际内容不符")
        if suffix == ".jp2":
            if has_jp2_magic(data):
                return "image/jp2", "raster", {"spatial_metadata_verified": False}
            _invalid("JP2扩展名与实际内容不符")
        if suffix == ".dem":
            fmt = classify_direct_raster_head(filename, data, size_bytes=size_bytes)
            if fmt == "GTiff":
                return "image/tiff", "raster", {"spatial_metadata_verified": False}
            if fmt in {"USGSDEM", "AAIGrid"}:
                return "application/octet-stream", "raster", {"spatial_metadata_verified": False, "driver": fmt}
            return "application/octet-stream", "download", {"reason": "未识别为 GeoTIFF、原生 USGSDEM 或 ASCII Grid 高程格式；可下载或交由 Agent 读取分析。"}
        if suffix == ".hgt":
            if is_srtm_hgt_meta(filename, size_bytes):
                return "application/octet-stream", "raster", {"spatial_metadata_verified": False, "driver": "SRTMHGT"}
            return "application/octet-stream", "download", {"reason": "SRTM .hgt 需符合标准瓦片命名（如 N32E120.hgt）及标准字节大小；可下载查看。"}
        if suffix == ".asc":
            if is_aaigrid_header(data):
                return "text/plain", "raster", {"spatial_metadata_verified": False, "driver": "AAIGrid"}
            # Non-grid .asc falls through to ordinary text/download preview.
        elif has_tiff_magic(data):
            return "image/tiff", "raster", {"spatial_metadata_verified": False}
        else:
            _invalid("TIFF扩展名与实际内容不符")
    if suffix in AUDIO_MIME_BY_SUFFIX:
        return AUDIO_MIME_BY_SUFFIX[suffix], "audio", {}
    if suffix in _IMAGE_PREVIEW_SUFFIXES:
        if len(data) > IMAGE_PREVIEW_BYTES:
            return "application/octet-stream", "download", {"reason": "图片超过安全预览限制（上限 32 MiB）"}
        from jjkingcode.tools.file import normalize_image
        normalize_image(data, allowed_formats={"PNG", "JPEG", "WEBP", "GIF", "BMP"})
        return _IMAGE_MIME_BY_SUFFIX[suffix], "image", {}
    if suffix in {".csv", ".tsv"}:
        return "text/csv" if suffix == ".csv" else "text/tab-separated-values", "table", {}
    if suffix in _TEXT_PREVIEW_SUFFIXES:
        return "text/plain", "text", {}
    if suffix in {".html", ".htm"}:
        return "text/html", "html" if len(data) <= PREVIEW_BYTES else "download", {"scripts_disabled": True}
    if suffix in {".json", ".geojson"}:
        json_cap = GEOJSON_PREVIEW_BYTES if suffix == ".geojson" else PREVIEW_BYTES
        if len(data) > json_cap:
            return "application/json", "download", {"reason": "JSON 超过预览限制；可下载完整原文件"}
        value = _json(data)
        if suffix == ".geojson" or isinstance(value, dict) and value.get("type") in {
            "FeatureCollection", "Feature", "Point", "MultiPoint", "LineString",
            "MultiLineString", "Polygon", "MultiPolygon", "GeometryCollection",
        }:
            return "application/geo+json", "geojson", validate_geojson(value)
        if filename.lower().endswith(".chart.json") or isinstance(value, dict) and value.get("type") == "chart":
            chart = validate_chart(value)
            return "application/json", "chart", {"chart_type": chart["chart_type"], "series_count": len(chart["series"])}
        return "application/json", "json", {}
    return "application/octet-stream", "download", {"reason": "该格式暂不支持在线预览，请下载查看。"}


def preview(kind: str, filename: str, data: bytes) -> dict:
    if kind == "chart":
        return {"kind": kind, "data": validate_chart(_json(data)), "truncated": False}
    if kind == "geojson":
        value = _json(data)
        return {"kind": kind, "data": value, "metadata": validate_geojson(value), "truncated": False}
    if kind == "json":
        value = _json(data)
        text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
        return {"kind": "text", "text": text[:TEXT_BYTES], "truncated": len(text) > TEXT_BYTES}
    if kind == "table":
        if Path(filename).suffix.lower() == ".parquet":
            from jjkingcode.tools.scientific import preview_parquet_table
            try:
                return preview_parquet_table(data)
            except MediaError as exc:
                return {"kind": "download", "reason": exc.message, "truncated": False}
        try:
            text = decode_text_bytes(data[:TEXT_BYTES], truncated=len(data) > TEXT_BYTES)
            reader = csv.reader(io.StringIO(text), delimiter="\t" if filename.lower().endswith(".tsv") else ",")
            rows = []
            truncated = len(data) > TEXT_BYTES
            for index, row in enumerate(reader):
                if index > MAX_ROWS:
                    truncated = True
                    break
                truncated = truncated or len(row) > MAX_COLUMNS or any(len(cell) > 1000 for cell in row)
                rows.append([cell[:1000] for cell in row[:MAX_COLUMNS]])
            if len(data) > TEXT_BYTES and rows:
                rows.pop()  # A prefix can end in the middle of a CSV record.
            return {"kind": "table", "columns": rows[0] if rows else [], "rows": rows[1:], "truncated": truncated}
        except (UnicodeError, csv.Error) as exc:
            raise MediaError("表格无法安全预览，请下载原文件") from exc
    if kind == "text":
        if Path(filename).suffix.lower() in {".nc", ".h5", ".hdf"}:
            from jjkingcode.tools.scientific import preview_scientific_bytes
            try:
                return preview_scientific_bytes(filename, data)
            except MediaError as exc:
                return {"kind": "download", "reason": exc.message, "truncated": False}
        try:
            text = decode_text_bytes(data[:TEXT_BYTES], truncated=len(data) > TEXT_BYTES)
        except UnicodeError as exc:
            raise MediaError("文本不是有效的 UTF-8 或 GB18030 编码，请下载原文件") from exc
        return {"kind": "text", "text": text, "truncated": len(data) > TEXT_BYTES}
    return {"kind": kind, "truncated": False}
