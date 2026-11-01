"""Pure, bounded vector parsers used only inside the isolated GIS worker."""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import math
from pathlib import PurePosixPath, PureWindowsPath
import re
import stat
import zipfile

from jjkingcode.common.media import MediaError
from .artifact_preview import _json, validate_geojson

MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_EXPANDED_BYTES = 32 * 1024 * 1024
_SUFFIXES = {".geojson", ".json", ".kml", ".gpx", ".shp", ".shx", ".dbf", ".prj", ".cpg"}


def invalid(message):
    raise MediaError(message, code="invalid_vector")


def _files(request):
    result, total = {}, 0
    values = request.get("files")
    if not isinstance(values, list) or not 1 <= len(values) <= 10:
        invalid("请选择1至10个矢量原件/配套文件")
    for item in values:
        name = item["filename"]
        if not isinstance(name, str):
            invalid("原件名称无效，不接受宿主路径")
        path = PurePosixPath(name)
        if path.name != name or PureWindowsPath(name).drive or "\\" in name:
            invalid("原件名称无效，不接受宿主路径")
        data = base64.b64decode(item["data"], validate=True)
        total += len(data)
        if not data or total > MAX_SOURCE_BYTES:
            raise MediaError("矢量导入原件合计超过8MiB", code="vector_too_large", status=413)
        key = name.casefold()
        if key in result:
            invalid("文件名称重复，不能猜测覆盖顺序")
        result[key] = data
    if len(result) == 1 and next(iter(result)).endswith(".zip"):
        result = _unzip(next(iter(result.values())))
    if any(PurePosixPath(name).suffix not in _SUFFIXES for name in result):
        invalid("仅支持GeoJSON/KML/GPX或单一SHP数据集及配套文件，不执行其他内容")
    return result


def _unzip(data):
    result, actual = {}, 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 128 or sum(item.file_size for item in entries) > MAX_EXPANDED_BYTES:
            raise MediaError("ZIP超过128条目或32MiB解压预算", code="vector_too_large", status=413)
        for item in entries:
            name = item.filename
            path = PurePosixPath(name)
            parts = name.rstrip("/").split("/")
            mode = item.external_attr >> 16
            if path.is_absolute() or PureWindowsPath(name).drive or "\\" in name or len(name) > 1024 \
                    or len(parts) > 8 or any(part in {"", ".", ".."} for part in parts) or item.flag_bits & 1:
                invalid("ZIP含穿越、盘符、加密或无效路径")
            if stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}:
                invalid("ZIP不允许符号链接或特殊文件")
            if item.is_dir():
                continue
            if path.suffix.casefold() not in _SUFFIXES:
                invalid("ZIP须为单一矢量数据集，不接受嵌套压缩、脚本或其他文件")
            key = path.name.casefold()
            if key in result:
                invalid("ZIP含同名文件，不能猜测覆盖顺序")
            output = bytearray()
            with archive.open(item) as source:
                while block := source.read(64 * 1024):
                    actual += len(block)
                    if actual > MAX_EXPANDED_BYTES:
                        raise MediaError("ZIP实际解压内容超过32MiB", code="vector_too_large", status=413)
                    output.extend(block)
            result[key] = bytes(output)
    if not result:
        invalid("ZIP没有可导入数据")
    return result


def _tag(element):
    return element.tag.rsplit("}", 1)[-1]


def _text(element, name):
    child = next((item for item in element if _tag(item) == name), None)
    return "" if child is None else "".join(child.itertext()).strip()


def _finite(value):
    result = float(value)
    if not math.isfinite(result):
        invalid("坐标必须为有限数字")
    return result


def _kml_coordinates(element):
    text = next(("".join(item.itertext()) for item in element.iter() if _tag(item) == "coordinates"), "")
    points = []
    for item in text.split():
        values = item.split(",")
        if len(values) not in {2, 3}:
            invalid("KML坐标须为经度/纬度及可选高程")
        points.append([_finite(value) for value in values])
        if len(points) > 20000:
            invalid("KML坐标超出20000顶点预算")
    return points


def _kml_geometry(element):
    kind = _tag(element)
    if kind == "Point":
        points = _kml_coordinates(element)
        if len(points) != 1:
            invalid("KML Point须为一个点")
        return {"type": "Point", "coordinates": points[0]}
    if kind == "LineString":
        return {"type": "LineString", "coordinates": _kml_coordinates(element)}
    if kind == "Polygon":
        outer = [item for item in element if _tag(item) == "outerBoundaryIs"]
        if len(outer) != 1:
            invalid("KML Polygon须有唯一外环")
        return {"type": "Polygon", "coordinates": [_kml_coordinates(outer[0]), *[
            _kml_coordinates(item) for item in element if _tag(item) == "innerBoundaryIs"]]}
    if kind == "MultiGeometry":
        return {"type": "GeometryCollection", "geometries": [_kml_geometry(item) for item in element]}
    invalid("KML含未支持的几何，未自动转换")


def _xml(data, suffix):
    from defusedxml.ElementTree import fromstring
    root = fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    features = []
    if suffix == ".kml":
        if _tag(root) != "kml":
            invalid("KML根节点无效")
        for item in root.iter():
            if _tag(item) in {"Model", "Track", "MultiTrack", "GroundOverlay", "PhotoOverlay", "ScreenOverlay"}:
                invalid("KML含未支持的模型、轨迹或影像覆盖，不会静默忽略")
            if _tag(item) in {"NetworkLink", "NetworkLinkControl"} or _tag(item) == "href" or _tag(item) == "styleUrl" and not (item.text or "").strip().startswith("#"):
                invalid("KML不允许外部链接、图标或网络样式")
            if _tag(item) != "Placemark":
                continue
            candidates = [child for child in item if _tag(child) in {"Point", "LineString", "Polygon", "MultiGeometry"}]
            if len(candidates) != 1:
                invalid("KML Placemark缺少唯一支持的几何")
            features.append({"type": "Feature", "properties": {"name": _text(item, "name"), "description": _text(item, "description")}, "geometry": _kml_geometry(candidates[0])})
            if len(features) > 1000:
                invalid("KML超过1000要素预算")
    else:
        if _tag(root) != "gpx":
            invalid("GPX根节点无效")
        def point(item):
            values = [_finite(item.attrib["lon"]), _finite(item.attrib["lat"])]
            elevation = _text(item, "ele")
            if elevation:
                values.append(_finite(elevation))
            return values
        for item in root:
            kind = _tag(item)
            groups = [[item]] if kind == "wpt" else [[node for node in item if _tag(node) == "rtept"]] if kind == "rte" else [
                [node for node in segment if _tag(node) == "trkpt"] for segment in item if _tag(segment) == "trkseg"] if kind == "trk" else []
            for group in groups:
                if not group:
                    continue
                values = [point(node) for node in group]
                geometry = {"type": "Point", "coordinates": values[0]} if len(values) == 1 else {"type": "LineString", "coordinates": values}
                features.append({"type": "Feature", "properties": {"name": _text(item, "name"), "description": _text(item, "desc")}, "geometry": geometry})
                if len(features) > 1000:
                    invalid("GPX超过1000要素预算")
    return {"type": "FeatureCollection", "features": features}


def _epsg(value):
    if not isinstance(value, str) or not re.fullmatch(r"EPSG:[0-9]{4,6}", value):
        invalid("CRS须明确使用已知EPSG编号，不接受PROJ pipeline或文件路径")
    if value == "EPSG:4326":
        return value
    from pyproj import CRS
    from pyproj.exceptions import CRSError
    try:
        code = CRS.from_epsg(int(value.split(":")[1])).to_epsg()
    except CRSError as exc:
        raise MediaError("无法识别该EPSG编号", code="invalid_vector") from exc
    if code is None:
        invalid("无法严格识别该EPSG编号")
    return f"EPSG:{code}"


def _from_prj(data):
    from pyproj import CRS
    from pyproj.exceptions import CRSError
    if len(data) > 16 * 1024:
        invalid("PRJ超过安全长度")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError as exc:
        raise MediaError("PRJ须为有效UTF-8 WKT，请明确指定并确认覆盖", code="invalid_vector") from exc
    if any(token in text.upper() for token in ("://", "PARAMETERFILE", "EXTENSION", ".GSB", ".GTX", "FILE:")):
        invalid("PRJ不允许外部网格、文件或自定义扩展")
    try:
        code = CRS.from_wkt(text).to_epsg(min_confidence=100)
    except CRSError as exc:
        raise MediaError("PRJ不是可识别的WKT，请明确指定并确认覆盖", code="invalid_vector") from exc
    if code is None:
        invalid("PRJ不能严格识别为已知EPSG，请明确指定并确认覆盖")
    return _epsg(f"EPSG:{code}")


def _shapefile(files, encoding):
    import shapefile
    names = [name for name in files if name.endswith(".shp")]
    if len(names) != 1:
        invalid("请选择单一SHP数据集")
    stem = names[0][:-4]
    if not {stem + ext for ext in (".shp", ".shx", ".dbf")} <= files.keys() or any(name[:-4] != stem for name in files):
        invalid("SHP需要同基名SHP/SHX/DBF及可选PRJ/CPG，不能混入其他数据集")
    if stem + ".cpg" in files:
        if len(files[stem + ".cpg"]) > 256:
            invalid("CPG长度无效")
        encoding = files[stem + ".cpg"].decode("ascii").strip()
    encodings = {"UTF-8": "utf-8", "UTF8": "utf-8", "65001": "utf-8", "GBK": "gbk", "CP936": "gbk", "936": "gbk", "CP1252": "cp1252", "1252": "cp1252", "LATIN1": "latin1", "ISO-8859-1": "latin1"}
    if encoding.upper() not in encodings:
        invalid("DBF编码尚不支持，请明确转换或提供UTF-8/GBK等CPG")
    reader = shapefile.Reader(shp=io.BytesIO(files[stem + ".shp"]), shx=io.BytesIO(files[stem + ".shx"]),
        dbf=io.BytesIO(files[stem + ".dbf"]), encoding=encodings[encoding.upper()], encodingErrors="strict")
    try:
        features = []
        for record in reader.iterShapeRecords():
            if len(features) >= 1000:
                invalid("SHP超过1000要素预算")
            properties = {key: value.isoformat() if isinstance(value, (dt.date, dt.datetime)) else value for key, value in record.record.as_dict().items()}
            geometry = record.shape.__geo_interface__ if record.shape.shapeType else None
            # Normalize pyshp tuples to JSON lists without executing uploaded objects.
            features.append({"type": "Feature", "properties": properties, "geometry": json.loads(json.dumps(geometry, allow_nan=False))})
        return {"type": "FeatureCollection", "features": features}, files.get(stem + ".prj")
    finally:
        reader.close()


def _transform(collection, source):
    if source is None:
        invalid("无法确认源CRS，请明确指定已知EPSG")
    transformer = None
    if source != "EPSG:4326":
        from pyproj import CRS, Transformer
        transformer = Transformer.from_crs(CRS.from_user_input(source), CRS.from_epsg(4326), always_xy=True, allow_ballpark=False, only_best=True)
    vertices = 0
    def coordinates(value):
        nonlocal vertices
        if not isinstance(value, list):
            invalid("坐标数组无效")
        if value and isinstance(value[0], (int, float)) and not isinstance(value[0], bool):
            if len(value) not in {2, 3} or not all(isinstance(number, (int, float)) and not isinstance(number, bool) and math.isfinite(number) for number in value):
                invalid("坐标须为有限二维/三维数值")
            vertices += 1
            if vertices > 20000:
                invalid("导入超过20000顶点预算")
            x, y = value[:2]
            if transformer:
                x, y = transformer.transform(x, y, errcheck=True)
            return [x, y, *value[2:]]
        return [coordinates(child) for child in value]
    def geometry(value, depth=0):
        if value is None:
            return
        if not isinstance(value, dict) or depth > 8:
            invalid("几何嵌套无效或过深")
        if value.get("type") == "GeometryCollection":
            for child in value.get("geometries", []):
                geometry(child, depth + 1)
        else:
            value["coordinates"] = coordinates(value.get("coordinates"))
    for feature in collection["features"]:
        geometry(feature.get("geometry"))
    validate_geojson(collection)
    return transformer is not None


def _normalize(collection):
    def geometry(value, depth=0):
        if value is None:
            return None
        if not isinstance(value, dict) or depth > 8:
            invalid("几何结构无效或嵌套过深")
        kind = value.get("type")
        if kind == "GeometryCollection":
            children = value.get("geometries")
            if not isinstance(children, list) or len(children) > 1000:
                invalid("几何集合无效或超限")
            return {"type": kind, "geometries": [geometry(child, depth + 1) for child in children]}
        if kind not in {"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon"}:
            invalid("不支持或无效的几何类型")
        return {"type": kind, "coordinates": value.get("coordinates")}
    features = []
    for feature in collection["features"]:
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            invalid("矢量Feature结构无效")
        normalized = {"type": "Feature", "properties": feature.get("properties"), "geometry": geometry(feature.get("geometry"))}
        if "id" in feature:
            if not isinstance(feature["id"], (str, int, float)) or isinstance(feature["id"], bool):
                invalid("Feature id须为字符串或数值")
            normalized["id"] = feature["id"]
        features.append(normalized)
    return {"type": "FeatureCollection", "features": features}


def import_vectors(request):
    files = _files(request)
    declared = _epsg(request["crs"]) if request.get("crs") else None
    override = request.get("override_crs", False)
    warnings, detected = [], None
    if any(name.endswith(".shp") for name in files):
        collection, prj = _shapefile(files, request.get("encoding", "UTF-8"))
        if prj:
            try:
                detected = _from_prj(prj)
            except MediaError:
                if not declared or not override:
                    raise
        if not detected and not declared:
            invalid("SHP没有可确认的PRJ，请明确选择已知EPSG，不会猜测WGS84")
        format_name = "shapefile"
    else:
        if len(files) != 1:
            invalid("除SHP配套文件外，每次只导入一个矢量数据集")
        name, data = next(iter(files.items()))
        suffix = PurePosixPath(name).suffix
        if suffix in {".kml", ".gpx"}:
            collection = _xml(data, suffix)
            detected, format_name = "EPSG:4326", suffix[1:]
            if declared and declared != detected:
                invalid("KML/GPX按格式固定WGS84，不允许悄悄覆盖其坐标含义")
            warnings.append("仅导入几何及名称/描述，KML样式/网络资源和GPX逐点时间不执行；原件保留")
        elif suffix in {".json", ".geojson"}:
            value = _json(data)
            if not isinstance(value, dict):
                invalid("GeoJSON须为对象")
            metadata = value.get("crs")
            if metadata is not None:
                try:
                    properties = metadata.get("properties") if isinstance(metadata, dict) else None
                    crs_name = properties.get("name") if isinstance(properties, dict) else None
                    if crs_name in {"urn:ogc:def:crs:OGC:1.3:CRS84", "urn:ogc:def:crs:EPSG::4326"}:
                        crs_name = "EPSG:4326"
                    detected = _epsg(crs_name)
                except MediaError:
                    if not declared or not override:
                        raise
                    warnings.append("原GeoJSON的CRS声明无法识别，已按明确确认的EPSG覆盖；原件保留")
            else:
                detected = "EPSG:4326"
                warnings.append("无CRS成员的GeoJSON按RFC7946解释为WGS84；若原件非标准，请明确指定并确认覆盖")
            if value.get("type") == "FeatureCollection":
                collection = {"type": "FeatureCollection", "features": value.get("features")}
            elif value.get("type") == "Feature":
                collection = {"type": "FeatureCollection", "features": [value]}
            else:
                collection = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": value}]}
            format_name = "geojson"
        else:
            invalid("缺少SHP主文件或未支持该格式")
    if not isinstance(collection.get("features"), list) or len(collection["features"]) > 1000:
        invalid("矢量数据须为最多1000要素的集合")
    if declared and detected and declared != detected and not override:
        invalid("指定CRS与原件/格式不同，请确认并显式选择覆盖")
    source = declared or detected
    collection = _normalize(collection)
    transformed = _transform(collection, source)
    polygons = any(_has_polygon(feature.get("geometry")) for feature in collection["features"])
    if polygons:
        from shapely.geometry import shape
        for feature in collection["features"]:
            geometry = feature.get("geometry")
            if geometry is not None and not shape(geometry).is_valid:
                invalid("多边形拓扑无效，不会自动修复")
    encoded = json.dumps(collection, ensure_ascii=False, allow_nan=False).encode()
    if len(encoded) > 2 * 1024 * 1024:
        raise MediaError("矢量显示结果超过2MiB，请减少数据", code="vector_too_large", status=413)
    return {"data": collection, "format": format_name, "source_crs": source, "target_crs": "EPSG:4326",
            "crs_source": "user_override" if declared and override else "user" if declared else "file_or_format",
            "transformed": transformed, "topology_checked": polygons, "warnings": warnings + ["显示结果只保留几何、属性和Feature id；旧bbox/CRS及其他扩展成员不沿用，原件保留", "Z值按原件保留，未做垂直基准转换"]}


def _has_polygon(geometry):
    return isinstance(geometry, dict) and (geometry.get("type") in {"Polygon", "MultiPolygon"} or any(_has_polygon(child) for child in geometry.get("geometries", [])))
