"""Bounded, read-only vector inspection. No reprojection, repair or map rendering.

SHP/GeoJSON use their native readers; GeoPackage uses its standardized metadata
and bounded WKB samples, not SQL type-name guesses. All dependencies are lazy.
"""
from __future__ import annotations

import codecs
import datetime as dt
import json
import math
import sqlite3
import struct
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

VECTOR_OPTIONS_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "description": "Inspect in source CRS; no repair/reprojection. Select layer if multiple. Oversize rejected.",
    "properties": {
        "view": {"type": "string", "enum": ["auto", "metadata"]},
        "layer": {"type": "string", "minLength": 1, "description": "Inspect first; exact name, not index."},
        "fields": {"type": "array", "minItems": 1, "maxItems": 64, "uniqueItems": True,
                   "items": {"type": "string"}, "description": "Exact attributes, not geometry. Default first 20."},
        "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Sample size; default 10, overrides limit/max_rows."},
        "encoding": {"type": "string", "description": "SHP DBF override; else CPG then strict UTF-8, no GBK fallback."},
    },
}

_JSON_BYTES = 8 * 1024 * 1024
_SHP_BYTES = 32 * 1024 * 1024
_STREAMING_META_BYTES = 256 * 1024 * 1024
_FEATURE_BYTES = 1024 * 1024
_VERTICES = 20_000
_LAYERS = 128
_FIELDS = 256
_CELL_CHARS = 200
_GPKG_COUNT_LIMIT = 10_000


class VectorError(ValueError):
    def __init__(self, message, code="invalid_vector"):
        super().__init__(message)
        self.code = code


@dataclass
class VectorInspection:
    report: str
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def _options(options, limit):
    if options is None:
        options = {}
    if not isinstance(options, dict) or set(options) - set(VECTOR_OPTIONS_SCHEMA["properties"]):
        raise VectorError("vector must be an object containing only view/layer/fields/limit/encoding", "invalid_vector_options")
    out = {"view": "auto", "limit": limit, **options}
    if out["view"] not in ("auto", "metadata"):
        raise VectorError("vector.view must be auto or metadata", "invalid_vector_options")
    if type(out["limit"]) is not int or not 1 <= out["limit"] <= 500:
        raise VectorError("vector.limit must be an integer in [1,500]", "invalid_vector_options")
    for name in ("layer", "encoding"):
        if name in out and (not isinstance(out[name], str) or not out[name].strip() or "\x00" in out[name]):
            raise VectorError(f"vector.{name} must be a nonempty string without NUL", "invalid_vector_options")
    if "fields" in out:
        names = out["fields"]
        if (not isinstance(names, list) or not 1 <= len(names) <= 64
                or any(not isinstance(n, str) or not n or "\x00" in n for n in names)
                or len(set(names)) != len(names)):
            raise VectorError("vector.fields must contain 1-64 unique nonempty names", "invalid_vector_options")
    return out


def _read_bytes(path, cap, check):
    if check:
        denied = check(path)
        if denied:
            raise VectorError(str(denied), "path_denied")
    if path.stat().st_size > cap:
        raise VectorError(f"{path.name} exceeds {cap:,}-byte inspection budget; use a dedicated bounded GIS script", "vector_budget_exceeded")
    with path.open("rb") as handle:
        raw = handle.read(cap + 1)
    if len(raw) > cap:
        raise VectorError(f"{path.name} grew beyond the input budget", "vector_budget_exceeded")
    return raw


def _crs(value, source, warnings, *, wkt=False):
    result = {"status": "missing", "source": source, "name": None, "authority": None, "axis_units": []}
    if not value:
        warnings.append("Source CRS is missing; coordinate units are unknown. No CRS assigned or transformation performed.")
        return result
    result["declaration"] = value
    try:
        from pyproj import CRS
    except ImportError:
        result["status"] = "unresolved"
        warnings.append("pyproj is unavailable; CRS declaration retained without interpretation. Install pyproj to identify name/units.")
        return result
    try:
        crs = CRS.from_wkt(value) if wkt else CRS.from_user_input(value)
        authority = crs.to_authority()
        result.update(status="identified", name=crs.name,
                      authority=":".join(authority) if authority else None,
                      axis_units=[{"axis": a.name, "direction": a.direction, "unit": a.unit_name} for a in crs.axis_info])
    except Exception as exc:
        result["status"] = "unresolved"
        warnings.append(f"CRS declaration could not be interpreted ({type(exc).__name__}); source coordinates retained, no EPSG guessed.")
    return result


def _bounds(values, source, *, allow_wrap=False):
    if values is None:
        return {"value": None, "source": source}
    if not isinstance(values, (list, tuple)):
        return {"value": None, "source": source, "warning": "declared extent is not an array"}
    values = list(values)
    if len(values) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in values) or (values[0] > values[2] and not allow_wrap) or values[1] > values[3]:
        return {"value": None, "source": source, "warning": "invalid or missing declared extent"}
    result = {"value": values, "source": source}
    if allow_wrap and values[0] > values[2]:
        result["wraps_antimeridian"] = True
    return result


def _sample_summary():
    return {"features_checked": 0, "observed_types": {}, "null_geometries": 0, "empty_geometries": 0,
            "invalid_geometries": 0, "vertices": 0, "dimensions": {}, "bounds": None,
            "scope": "sample only; not whole-layer geometry or topology validation"}


def _merge(summary, observation):
    summary["features_checked"] += 1
    for key in ("null_geometries", "empty_geometries", "vertices"):
        summary[key] += observation.get(key, 0)
    for key in ("observed_types", "dimensions"):
        counts = Counter(summary[key])
        counts.update(observation.get(key, {}))
        summary[key] = dict(counts)
    box = observation.get("bounds")
    if box:
        old = summary["bounds"]
        summary["bounds"] = box if old is None else [min(old[0], box[0]), min(old[1], box[1]), max(old[2], box[2]), max(old[3], box[3])]


def _point(observation, coordinates, remaining, *, dimensions=None, budget=None):
    if budget is not None:
        if budget[0] <= 0:
            raise VectorError("sample exceeds vertex inspection budget; lower vector.limit", "vector_budget_exceeded")
        budget[0] -= 1
    if not isinstance(coordinates, (list, tuple)) or len(coordinates) < 2 or len(coordinates) > 4:
        raise ValueError("position must have 2-4 ordinates")
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in coordinates):
        raise ValueError("position contains nonfinite/non-numeric ordinates")
    if observation["vertices"] >= remaining:
        raise VectorError(f"sample exceeds {_VERTICES:,} vertices; lower vector.limit or preprocess", "vector_budget_exceeded")
    observation["vertices"] += 1
    dimension = dimensions or str(len(coordinates))
    observation["dimensions"][dimension] = observation["dimensions"].get(dimension, 0) + 1
    x, y = coordinates[:2]
    box = observation["bounds"]
    observation["bounds"] = [x, y, x, y] if box is None else [min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y)]


def _geojson_geometry(geometry, remaining, budget=None):
    observation = _sample_summary()
    if geometry is None:
        observation["null_geometries"] = 1
        return observation

    def visit(value, depth=0):
        if depth > 16 or not isinstance(value, dict):
            raise ValueError("invalid geometry object or nesting exceeds 16")
        kind = value.get("type")
        if kind == "GeometryCollection":
            children = value.get("geometries")
            if not isinstance(children, list):
                raise ValueError("GeometryCollection.geometries must be an array")
            for child in children:
                visit(child, depth + 1)
            return
        levels = {"Point": 0, "MultiPoint": 1, "LineString": 1, "MultiLineString": 2, "Polygon": 2, "MultiPolygon": 3}
        if kind not in levels:
            raise ValueError(f"unsupported geometry type {kind!r}")
        def positions(coords, level):
            if not isinstance(coords, list):
                raise ValueError("coordinates must be arrays")
            if not coords:
                return
            if level == 0:
                _point(observation, coords, remaining, budget=budget)
            else:
                for child in coords:
                    positions(child, level - 1)
        positions(value.get("coordinates"), levels[kind])
    visit(geometry)
    observation["observed_types"] = {geometry["type"]: 1}
    observation["empty_geometries"] = int(observation["vertices"] == 0)
    return observation


def _cell(value):
    if isinstance(value, bytes):
        return {"binary_bytes": len(value), "display": "binary attribute not decoded"}
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if type(value) is float and not math.isfinite(value):
        return {"nonfinite": str(value)}
    if isinstance(value, (dict, list, tuple)):
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
        return {"json_preview": text[:_CELL_CHARS], "truncated": len(text) > _CELL_CHARS}
    if isinstance(value, str) and len(value) > _CELL_CHARS:
        return {"text_preview": value[:_CELL_CHARS], "truncated": True, "characters": len(value)}
    return value


def _select_fields(fields, opts, data):
    if len(fields) > _FIELDS:
        raise VectorError(f"schema exceeds {_FIELDS} fields; use a dedicated script", "vector_budget_exceeded")
    names = [f["name"] for f in fields]
    if len(set(names)) != len(names):
        raise VectorError("duplicate field names cannot be mapped reliably")
    chosen = opts.get("fields", names[:20])
    missing = set(chosen) - set(names)
    if missing:
        raise VectorError(f"unknown attribute field(s): {sorted(missing)!r}; GeoJSON fields describe sampled properties only", "invalid_vector_options")
    data["fields"] = fields
    data["sample_fields"] = chosen
    data["schema_summary"] = {
        "reported_attribute_field_count": len(fields),
        "scope": "sampled properties" if data["format"] == ".geojson" else "reported layer schema",
        "sampled_field_count": 0 if opts["view"] == "metadata" else len(chosen),
    }
    if len(chosen) < len(names):
        data["warnings"].append(f"Attributes sampled for {len(chosen)} of {len(names)} fields; select vector.fields explicitly for others.")
    return chosen


def _check_layer(name, opts):
    if "layer" in opts and opts["layer"] != name:
        raise VectorError(f"unknown layer {opts['layer']!r}; available layer is {name!r}", "invalid_vector_options")


def _pyogrio_streaming_metadata(path: Path, opts: dict, data: dict, *, driver_label: str) -> None:
    import pyogrio

    raw_layers = pyogrio.list_layers(path)
    layer_names = [str(name) for name, _ in raw_layers]
    if not layer_names:
        layer_names = [path.stem]
    layers = [{"name": name, "type": str(geom) if geom is not None else "features"} for name, geom in raw_layers] or [
        {"name": path.stem, "type": "features"}
    ]
    selected = opts.get("layer")
    if selected is not None:
        if selected not in layer_names:
            raise VectorError(f"unknown layer {selected!r}; available layers: {layer_names!r}", "invalid_vector_options")
    elif len(layer_names) == 1:
        selected = layer_names[0]
    else:
        data["layers"] = layers
        data["selection_required"] = True
        data["warnings"].append("Multiple layers found; select vector.layer explicitly.")
        return

    meta = pyogrio.read_info(path, layer=selected)
    raw_fields = list(meta.get("fields") if meta.get("fields") is not None else [])
    raw_dtypes = list(meta.get("dtypes") if meta.get("dtypes") is not None else [])
    fields = [
        {
            "name": str(fname),
            "type": str(raw_dtypes[i]) if i < len(raw_dtypes) else "unknown",
            "source": f"{driver_label} streaming metadata (pyogrio.read_info)",
        }
        for i, fname in enumerate(raw_fields)
    ]
    total = meta.get("features")
    total_val = int(total) if isinstance(total, (int, float)) and int(total) >= 0 else None
    crs_raw = meta.get("crs")
    crs_info = _crs(str(crs_raw), f"{driver_label} metadata", data["warnings"]) if crs_raw else _crs(
        None, f"{driver_label} metadata", data["warnings"]
    )
    tb = meta.get("total_bounds")
    bounds_list = [float(v) for v in list(tb)[:4]] if tb is not None and len(tb) >= 4 else None
    allow_wrap = crs_info.get("authority") in ("OGC:CRS84", "EPSG:4326")
    data.update(
        layers=layers,
        selected_layer=selected,
        declared_geometry=str(meta.get("geometry_type")) if meta.get("geometry_type") else None,
        total_features={"value": total_val, "exact": total_val is not None, "source": f"{driver_label} streaming header (pyogrio.read_info)"},
        crs=crs_info,
        bounds=_bounds(bounds_list, f"{driver_label} streaming header extent", allow_wrap=allow_wrap),
    )
    _select_fields(fields[:_FIELDS], opts, data)
    data["warnings"].append(
        "Dataset exceeds full-sample budget; metadata streamed via pyogrio.read_info (up to 256 MiB) with geometry/attribute rows omitted."
    )


def _geojson(path, opts, data, check):
    if "encoding" in opts:
        raise VectorError("vector.encoding applies only to SHP DBF; GeoJSON requires UTF-8", "invalid_vector_options")
    if opts["view"] == "metadata":
        if check:
            denied = check(path)
            if denied:
                raise VectorError(str(denied), "path_denied")
        file_size = path.stat().st_size
        if file_size > _JSON_BYTES:
            if file_size > _STREAMING_META_BYTES:
                raise VectorError(
                    f"{path.name} exceeds {_STREAMING_META_BYTES:,}-byte metadata budget; use a dedicated GIS script",
                    "vector_budget_exceeded",
                )
            _pyogrio_streaming_metadata(path, opts, data, driver_label="GeoJSON")
            return
    def constant(value):
        raise ValueError(f"nonstandard JSON constant {value}")
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"duplicate JSON member {key!r}")
            result[key] = value
        return result
    obj = json.loads(_read_bytes(path, _JSON_BYTES, check).decode("utf-8-sig"), parse_constant=constant, object_pairs_hook=pairs)
    if not isinstance(obj, dict):
        raise VectorError("GeoJSON root must be an object")
    kind = obj.get("type")
    if kind == "FeatureCollection":
        features = obj.get("features")
        if not isinstance(features, list):
            raise VectorError("FeatureCollection.features must be an array")
    elif kind == "Feature":
        features = [obj]
    elif kind in {"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon", "GeometryCollection"}:
        features = [{"type": "Feature", "geometry": obj, "properties": {}}]
    else:
        raise VectorError(f"unsupported GeoJSON root type {kind!r}")
    _check_layer(path.stem, opts)
    data.update(layers=[{"name": path.stem, "type": "features"}], selected_layer=path.stem,
                total_features={"value": len(features), "exact": True, "source": "bounded JSON container; not geometry validation"})
    declaration = obj.get("crs")
    if declaration is None:
        data["crs"] = _crs("OGC:CRS84", "RFC 7946 format rule (longitude, latitude)", data["warnings"])
        data["warnings"].append("GeoJSON without crs is interpreted by the RFC 7946 rule, not coordinate inference; nonstandard projected data must be corrected explicitly outside this reader.")
    else:
        name = declaration.get("properties", {}).get("name") if isinstance(declaration, dict) and isinstance(declaration.get("properties"), dict) and declaration.get("type") == "name" else None
        if not isinstance(name, str) or not name.strip() or len(name) > 16 * 1024:
            data["crs"] = {"status": "unresolved", "source": "malformed legacy GeoJSON crs", "name": None, "authority": None, "axis_units": []}
            data["warnings"].append("Malformed legacy CRS declaration; no coordinate reference system guessed.")
        else:
            data["crs"] = _crs(name, "legacy GeoJSON crs member", data["warnings"])
        data["warnings"].append("Legacy GeoJSON CRS extension present; coordinates remain unchanged.")
    bbox = obj.get("bbox")
    if isinstance(bbox, list) and len(bbox) in (4, 6):
        bbox = [bbox[0], bbox[1], bbox[len(bbox)//2], bbox[len(bbox)//2+1]]
    data["bounds"] = _bounds(bbox, "declared GeoJSON bbox, unverified", allow_wrap=declaration is None or data["crs"].get("authority") in ("OGC:CRS84", "EPSG:4326"))
    data["declared_geometry"] = None
    if opts["view"] == "metadata":
        data["warnings"].append("GeoJSON has no declared attribute schema; metadata view does not scan properties/geometries. Input JSON is parsed only within the 8 MiB cap.")
        return
    sample = features[:opts["limit"]]
    types = {}
    for feature in sample:
        if not isinstance(feature, dict) or feature.get("type") != "Feature" or "geometry" not in feature:
            raise VectorError("sampled item is not a Feature with a geometry member")
        properties = feature.get("properties")
        if properties is not None and not isinstance(properties, dict):
            raise VectorError("Feature.properties must be an object or null")
        for key, value in (properties or {}).items():
            types.setdefault(key, set()).add("null" if value is None else type(value).__name__)
            if len(types) > _FIELDS:
                raise VectorError("sample attribute schema exceeds field budget", "vector_budget_exceeded")
    fields = [{"name": key, "type": " | ".join(sorted(values)), "source": "sample-inferred, not declared schema"} for key, values in types.items()]
    chosen = _select_fields(fields, opts, data)
    summary = data["geometry_sample"]
    vertex_budget = [_VERTICES]
    for index, feature in enumerate(sample):
        props = feature.get("properties") or {}
        data["sample"].append({"sample_index": index, "attributes": {key: _cell(props[key]) for key in chosen if key in props},
                               "missing_fields": [key for key in chosen if key not in props]})
        try:
            _merge(summary, _geojson_geometry(feature["geometry"], vertex_budget[0], vertex_budget))
        except VectorError:
            raise
        except ValueError as exc:
            summary["features_checked"] += 1
            summary["invalid_geometries"] += 1
            if summary["invalid_geometries"] <= 3:
                data["warnings"].append(f"Sample feature {index}: {exc}; invalid geometry excluded from sampled bounds.")
    if bbox is None:
        data["bounds"] = _bounds(summary["bounds"], "sampled valid coordinates only; not whole dataset")
    box = summary["bounds"]
    if declaration is None and box and (box[0] < -180 or box[2] > 180 or box[1] < -90 or box[3] > 90):
        data["warnings"].append("Sample coordinates exceed RFC 7946 longitude/latitude ranges; possible nonstandard CRS. No replacement CRS guessed.")


def _sidecars(path, check, *, max_bytes=_SHP_BYTES):
    found = {}
    for index, candidate in enumerate(path.parent.iterdir()):
        if index >= 4096:
            raise VectorError("directory exceeds sidecar discovery budget; put the dataset in its own directory", "vector_budget_exceeded")
        suffix = candidate.suffix.lower()
        if candidate.stem.casefold() == path.stem.casefold() and suffix in {".shp", ".shx", ".dbf", ".prj", ".cpg"}:
            if suffix in found:
                raise VectorError(f"ambiguous SHP sidecars for {suffix}; cannot choose by case")
            if check:
                denied = check(candidate)
                if denied:
                    raise VectorError(str(denied), "path_denied")
            found[suffix] = candidate
    missing = {".shp", ".shx", ".dbf"} - set(found)
    if missing:
        raise VectorError(f"SHP inspection requires matching SHP/SHX/DBF; missing {sorted(missing)!r}")
    if sum(p.stat().st_size for p in found.values()) > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise VectorError(f"SHP dataset exceeds {limit_mb} MiB inspection budget; use a bounded GIS script", "vector_budget_exceeded")
    return found


def _encoding(value):
    aliases = {"65001": "utf-8", "936": "gbk", "1252": "cp1252"}
    value = aliases.get(value.strip(), value.strip())
    try:
        codec = codecs.lookup(value).name
    except LookupError:
        raise VectorError(f"unknown DBF encoding {value!r}; specify vector.encoding") from None
    if codec not in {"utf-8", "gbk", "gb18030", "cp1252", "iso8859-1", "ascii"}:
        raise VectorError(f"DBF encoding {codec!r} is not supported by this inspector; convert explicitly")
    return codec


def _shp_record_guard(shp, shx, index, remaining):
    shx.seek(100 + index * 8)
    entry = shx.read(8)
    if len(entry) != 8:
        raise VectorError("truncated SHX entry")
    offset, length = (v * 2 for v in struct.unpack(">II", entry))
    if length > _FEATURE_BYTES:
        raise VectorError("SHP geometry exceeds 1 MiB per-feature budget", "vector_budget_exceeded")
    shp.seek(offset)
    header = shp.read(8)
    if len(header) != 8 or struct.unpack(">I", header[4:])[0] * 2 != length:
        raise VectorError("SHP/SHX record length mismatch")
    prefix = shp.read(min(length, 44))
    if len(prefix) < 4:
        raise VectorError("truncated SHP geometry")
    kind = struct.unpack_from("<I", prefix)[0]
    points = 0
    if kind in (1, 11, 21):
        points = 1
    elif kind in (8, 18, 28):
        points = struct.unpack_from("<I", prefix, 36)[0]
    elif kind in (3, 5, 13, 15, 23, 25):
        points = struct.unpack_from("<I", prefix, 40)[0]
    elif kind != 0:
        raise VectorError(f"SHP shape type {kind} needs explicit specialized handling")
    if points > remaining:
        raise VectorError("SHP sample exceeds vertex budget; lower vector.limit", "vector_budget_exceeded")


def _shapefile(path, opts, data, check):
    import shapefile
    parts = _sidecars(path, check, max_bytes=_STREAMING_META_BYTES if opts["view"] == "metadata" else _SHP_BYTES)
    total_sidecar_bytes = sum(p.stat().st_size for p in parts.values())
    if opts["view"] == "metadata" and total_sidecar_bytes > _SHP_BYTES:
        cpg = _read_bytes(parts[".cpg"], 256, check).decode("ascii", errors="strict").strip() if ".cpg" in parts and "encoding" not in opts else None
        encoding = _encoding(opts.get("encoding", cpg or "utf-8"))
        data["encoding"] = {"name": encoding, "source": "explicit override" if "encoding" in opts else "CPG" if cpg else "tentative UTF-8, strict"}
        _pyogrio_streaming_metadata(parts[".shp"], opts, data, driver_label="SHP")
        return
    _check_layer(path.stem, opts)
    cpg = _read_bytes(parts[".cpg"], 256, check).decode("ascii", errors="strict").strip() if ".cpg" in parts and "encoding" not in opts else None
    encoding = _encoding(opts.get("encoding", cpg or "utf-8"))
    data["encoding"] = {"name": encoding, "source": "explicit override" if "encoding" in opts else "CPG" if cpg else "tentative UTF-8, strict"}
    if "encoding" in opts and ".cpg" in parts:
        data["warnings"].append("Explicit encoding overrides source CPG; CPG content not used and original file unchanged.")
    if not cpg and "encoding" not in opts:
        data["warnings"].append("No CPG: tentative strict UTF-8, not a confirmed encoding; on failure specify vector.encoding. No GBK guessing or replacement decoding.")
    prj = _read_bytes(parts[".prj"], 16 * 1024, check).decode("utf-8-sig", errors="strict") if ".prj" in parts else None
    data["crs"] = _crs(prj, "SHP PRJ sidecar", data["warnings"], wkt=True)
    with shapefile.Reader(shp=str(parts[".shp"]), shx=str(parts[".shx"]), dbf=str(parts[".dbf"]), encoding=encoding, encodingErrors="strict") as reader:
        data.update(layers=[{"name": path.stem, "type": "features"}], selected_layer=path.stem,
                    total_features={"value": len(reader), "exact": False, "source": "DBF header record count; deleted records may be omitted from sample"},
                    declared_geometry=reader.shapeTypeName,
                    bounds=_bounds(list(reader.bbox)[:4] if len(reader) and reader.shapeType else None, "SHP header extent, unverified"))
        fields = [{"name": f[0], "type": f[1], "width": f[2], "decimals": f[3], "source": "DBF declared schema"} for f in reader.fields[1:]]
        chosen = _select_fields(fields, opts, data)
        if opts["view"] == "metadata":
            return
        # Guard record allocation before pyshp decodes a shape; no full geometry scan.
        with parts[".shp"].open("rb") as shp, parts[".shx"].open("rb") as shx:
            for i in range(min(len(reader), opts["limit"])):
                record = reader.record(i, fields=chosen or None)
                if record is None:
                    data["warnings"].append(f"DBF record {i} is deleted; not sampled.")
                    continue
                summary = data["geometry_sample"]
                _shp_record_guard(shp, shx, i, _VERTICES - summary["vertices"])
                shape = reader.shape(i)
                observation = _sample_summary()
                observation["observed_types"] = {shape.shapeTypeName: 1}
                if shape.shapeType == 0:
                    observation["null_geometries"] = 1
                else:
                    for point in shape.points:
                        _point(observation, list(point[:2]), _VERTICES - summary["vertices"], dimensions="XYZ" if shape.shapeType in (11, 13, 15, 18) else "XYM" if shape.shapeType in (21, 23, 25, 28) else "XY")
                    observation["empty_geometries"] = int(not shape.points)
                _merge(summary, observation)
                props = record.as_dict()
                data["sample"].append({"sample_index": i, "attributes": {key: _cell(props.get(key)) for key in chosen}})
        data["warnings"].append("SHP observed types are format shape families, not inferred Polygon/MultiPolygon topology. Z/M are retained in the source; bounds use XY only.")


def _quote(name):
    if not isinstance(name, str) or "\x00" in name:
        raise VectorError("invalid SQL identifier in dataset metadata")
    return '"' + name.replace('"', '""') + '"'


def _shapely_observation(geometry, remaining, budget=None, *, empty_flag=None):
    import numpy as np
    import shapely
    result = _sample_summary()
    if geometry is None:
        result["null_geometries"] = 1
        return result
    result["observed_types"] = {geometry.geom_type: 1}
    result["empty_geometries"] = int(geometry.is_empty)
    if empty_flag is not None and bool(empty_flag) != bool(geometry.is_empty):
        raise ValueError("GeoPackage empty flag conflicts with WKB")
    num_coords = int(shapely.get_num_coordinates(geometry))
    if num_coords > remaining:
        raise VectorError("sampled geometry exceeds vertex budget; lower vector.limit", "vector_budget_exceeded")
    if budget is not None and num_coords > budget[0]:
        raise VectorError("sample exceeds vertex inspection budget; lower vector.limit", "vector_budget_exceeded")
    if num_coords > 0:
        coords = shapely.get_coordinates(geometry)
        if not np.isfinite(coords).all():
            raise ValueError("position contains nonfinite/non-numeric ordinates")
        if budget is not None:
            budget[0] -= num_coords
        result["vertices"] = num_coords
        dimension = "XYZ" if geometry.has_z else "XY (M not inspected)"
        result["dimensions"][dimension] = num_coords
        result["bounds"] = [
            float(coords[:, 0].min()),
            float(coords[:, 1].min()),
            float(coords[:, 0].max()),
            float(coords[:, 1].max()),
        ]
    return result


def _gpkg_geometry(blob, srs_id, remaining, budget=None):
    if blob is None:
        return _shapely_observation(None, remaining, budget)
    if not isinstance(blob, bytes) or len(blob) < 8 or blob[:2] != b"GP" or blob[2] != 0:
        raise ValueError("invalid GeoPackage geometry header")
    flags = blob[3]
    envelope = (flags >> 1) & 7
    if flags & 0xE0 or envelope > 4:
        raise ValueError("unsupported extended/reserved GeoPackage geometry flags")
    endian = "<" if flags & 1 else ">"
    if struct.unpack_from(endian + "i", blob, 4)[0] != srs_id:
        raise ValueError("geometry header SRS ID conflicts with layer metadata")
    offset = 8 + (0, 4, 6, 6, 8)[envelope] * 8
    if len(blob) <= offset:
        raise ValueError("truncated GeoPackage WKB")
    import shapely
    geometry = shapely.from_wkb(blob[offset:])
    if geometry is None:
        raise ValueError("missing WKB geometry")
    return _shapely_observation(geometry, remaining, budget, empty_flag=bool(flags & 16))


def _gpkg(path, opts, data, check):
    if "encoding" in opts:
        raise VectorError("vector.encoding applies only to SHP DBF", "invalid_vector_options")
    if check:
        denied = check(path)
        if denied:
            raise VectorError(str(denied), "path_denied")
    # URI escaping matters for spaces, '?' and '#' in real file names.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        deadline = time.monotonic() + 2
        ticks = 0
        def progress():
            nonlocal ticks
            ticks += 1
            return int(ticks > 2000 or time.monotonic() > deadline)
        conn.set_progress_handler(progress, 1000)
        if hasattr(conn, "setlimit"):
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2 * _FEATURE_BYTES)
        conn.execute("BEGIN")
        rows = conn.execute("SELECT substr(table_name,1,513),substr(data_type,1,33),srs_id,min_x,min_y,max_x,max_y FROM gpkg_contents ORDER BY table_name LIMIT ?", (_LAYERS + 1,)).fetchall()
        if any(not isinstance(r[0], str) or len(r[0]) > 512 or type(r[2]) is not int for r in rows):
            raise VectorError("invalid or oversized GeoPackage layer metadata")
        data["layers"] = [{"name": r[0], "type": r[1], "srs_id": r[2]} for r in rows[:_LAYERS]]
        if len(rows) > _LAYERS:
            data["warnings"].append(f"Layer listing truncated to {_LAYERS}; choose an exact vector.layer name.")
        selected = opts.get("layer")
        if selected is not None:
            matches = conn.execute("SELECT substr(table_name,1,513),substr(data_type,1,33),srs_id,min_x,min_y,max_x,max_y FROM gpkg_contents WHERE table_name=? LIMIT 2", (selected,)).fetchall()
            if len(matches) != 1:
                raise VectorError(f"unknown or ambiguous layer {selected!r}", "invalid_vector_options")
            row = matches[0]
            if row[1] != "features":
                raise VectorError(f"layer {selected!r} has type {row[1]!r}, not vector features; tiles/attributes are not interpreted as vectors", "not_vector_layer")
        else:
            candidates = [r for r in rows if r[1] == "features"]
            if len(candidates) != 1 or len(rows) > _LAYERS:
                data["selection_required"] = bool(candidates) or len(rows) > _LAYERS
                data["warnings"].append("Select vector.layer explicitly; no first-layer default." if data["selection_required"] else "No feature layers found; tiles and attributes were not read as vector data.")
                return
            row = candidates[0]
        layer, _, srs_id, *bbox = row
        if not isinstance(layer, str) or len(layer) > 512 or type(srs_id) is not int:
            raise VectorError("invalid or oversized selected layer metadata")
        data.update(selected_layer=layer, bounds=_bounds(bbox, "gpkg_contents declared extent, may be stale"))
        definition = conn.execute("SELECT substr(srs_name,1,256),substr(organization,1,128),organization_coordsys_id,substr(definition,1,16385) FROM gpkg_spatial_ref_sys WHERE srs_id=?", (srs_id,)).fetchone()
        declaration = None
        is_wkt = True
        if definition:
            name, organization, code, declaration = definition
            if declaration is not None and (not isinstance(declaration, str) or len(declaration) > 16 * 1024):
                raise VectorError("CRS definition exceeds 16 KiB budget or is not text", "vector_budget_exceeded")
            if not declaration or declaration.lower() == "undefined":
                declaration = f"{organization}:{code}" if organization and organization.upper() not in ("NONE", "UNDEFINED") and type(code) is int and code > 0 else None
                is_wkt = False
        data["crs"] = _crs(declaration, "gpkg_spatial_ref_sys joined by internal srs_id", data["warnings"], wkt=is_wkt)
        data["crs"]["internal_srs_id"] = srs_id
        data["warnings"].append("GeoPackage srs_id is an internal identifier, not necessarily an EPSG code.")
        geometries = conn.execute("SELECT substr(column_name,1,513),substr(geometry_type_name,1,129),srs_id,z,m FROM gpkg_geometry_columns WHERE table_name=? LIMIT 2", (layer,)).fetchall()
        if len(geometries) != 1:
            raise VectorError("feature layer must declare one geometry column in gpkg_geometry_columns")
        geometry_column, declared_type, geometry_srs, z, m = geometries[0]
        if geometry_srs != srs_id:
            raise VectorError("CRS mismatch between gpkg_contents and gpkg_geometry_columns")
        data["declared_geometry"] = {"type": declared_type, "z": z, "m": m, "column": geometry_column}
        if not isinstance(geometry_column, str) or len(geometry_column) > 512 or not isinstance(declared_type, str) or len(declared_type) > 128:
            raise VectorError("invalid or oversized geometry column metadata")
        schema_entry = conn.execute("SELECT type,substr(sql,1,64) FROM sqlite_schema WHERE name=?", (layer,)).fetchone()
        if not schema_entry or schema_entry[0] != "table" or (schema_entry[1] or "").lstrip().upper().startswith("CREATE VIRTUAL"):
            raise VectorError("only ordinary GeoPackage feature tables are inspected; views/virtual tables require explicit processing")
        columns = conn.execute('SELECT cid,substr(name,1,513),substr(type,1,129),"notnull",NULL,pk FROM pragma_table_info(?) LIMIT ?', (layer, _FIELDS + 2)).fetchall()
        if any(len(c[1]) > 512 or len(c[2]) > 128 for c in columns):
            raise VectorError("oversized field name/type in schema", "vector_budget_exceeded")
        if len(columns) > _FIELDS + 1:
            raise VectorError("GeoPackage schema exceeds field budget", "vector_budget_exceeded")
        if geometry_column not in [c[1] for c in columns]:
            raise VectorError("declared geometry column is missing from table")
        fields = [{"name": c[1], "type": c[2], "nullable": not bool(c[3]), "primary_key": bool(c[5]), "source": "declared SQLite schema"} for c in columns if c[1] != geometry_column]
        chosen = _select_fields(fields, opts, data)
        data["schema_summary"].update(
            scope="declared SQLite feature table",
            attribute_field_count=len(fields), geometry_column_count=1, total_columns=len(columns),
            primary_key_fields=[c[1] for c in sorted(columns, key=lambda c: c[5]) if c[5]],
        )
        if opts["view"] == "metadata":
            data["total_features"] = {"value": None, "exact": False, "source": "not counted in metadata view"}
            return
        geo = _quote(geometry_column)
        # CASE and substr bound values BEFORE Python materialization, including the extra lookahead row.
        projections = [f"length({geo})", f"CASE WHEN length({geo})<= {_FEATURE_BYTES} THEN {geo} END"]
        for column in chosen:
            q = _quote(column)
            projections.extend([f"typeof({q})", f"length({q})", f"CASE WHEN typeof({q})='blob' THEN length({q}) WHEN typeof({q})='text' THEN substr({q},1,{_CELL_CHARS + 1}) ELSE {q} END"])
        cursor = conn.execute(f"SELECT {','.join(projections)} FROM {_quote(layer)} LIMIT ?", (opts["limit"] + 1,))
        seen, more, sample_bytes = 0, False, 0
        vertex_budget = [_VERTICES]
        for i, record in enumerate(cursor):
            seen += 1
            if i == opts["limit"]:
                more = True
                break
            length, blob, *values = record
            if length is not None and length > _FEATURE_BYTES:
                raise VectorError("GeoPackage geometry exceeds 1 MiB per-feature budget", "vector_budget_exceeded")
            sample_bytes += length or 0
            if sample_bytes > _JSON_BYTES:
                raise VectorError("GeoPackage sampled geometry exceeds 8 MiB cumulative budget; lower vector.limit", "vector_budget_exceeded")
            attributes = {}
            for j, key in enumerate(chosen):
                dtype, original_length, value = values[j*3:j*3+3]
                if dtype == "blob":
                    attributes[key] = {"binary_bytes": value, "display": "binary attribute not decoded"}
                elif dtype == "text" and original_length > _CELL_CHARS:
                    attributes[key] = {"text_preview": value[:_CELL_CHARS], "truncated": True, "characters": original_length}
                else:
                    attributes[key] = _cell(value)
            data["sample"].append({"sample_index": i, "attributes": attributes})
            summary = data["geometry_sample"]
            try:
                _merge(summary, _gpkg_geometry(blob, srs_id, vertex_budget[0], vertex_budget))
            except (VectorError, ImportError):
                raise
            except Exception as exc:
                summary["features_checked"] += 1
                summary["invalid_geometries"] += 1
                if summary["invalid_geometries"] <= 3:
                    data["warnings"].append(f"Sample feature {i}: {type(exc).__name__}: {str(exc)[:200]}; geometry excluded from sampled bounds.")
        cursor.close()
        count_source = "bounded feature sample row scan"
        if more and seen <= _GPKG_COUNT_LIMIT and time.monotonic() < deadline:
            try:
                counted = conn.execute(
                    f"SELECT COUNT(*) FROM (SELECT 1 FROM {_quote(layer)} LIMIT ?)",
                    (_GPKG_COUNT_LIMIT + 1,),
                ).fetchone()[0]
            except sqlite3.OperationalError as exc:
                if "interrupted" not in str(exc).lower():
                    raise
                data["warnings"].append("Optional feature count exceeded the read budget; retaining the sample lower bound.")
            else:
                seen, more = max(seen, counted), counted > _GPKG_COUNT_LIMIT
                count_source = f"bounded feature table probe (limit {_GPKG_COUNT_LIMIT + 1} rows)"
        data["total_features"] = {"value": seen if not more else None, "exact": not more, "lower_bound": seen, "source": count_source}
        data["warnings"].append("GeoPackage geometry parsing uses Shapely; topology and M ordinates are not validated. SQL samples are not random or spatially representative.")


def _pyogrio_cell(value):
    if value is None:
        return None
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            pass
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, (dt.date, dt.datetime)) and str(value) == "NaT":
        return None
    return _cell(value)


def _inspect_pyogrio_layer(path, opts, data, selected: str, *, driver_label: str):
    import pyogrio
    import pyogrio.raw
    import shapely

    info = pyogrio.read_info(path, layer=selected)
    raw_bounds = info.get("total_bounds")
    bbox = [float(v) for v in raw_bounds] if raw_bounds is not None else None
    data.update(selected_layer=selected, bounds=_bounds(bbox, f"{driver_label} declared layer extent"))
    data["crs"] = _crs(info.get("crs"), f"{driver_label} layer metadata", data["warnings"])
    data["declared_geometry"] = {
        "type": info.get("geometry_type"),
        "column": info.get("geometry_name") or "geometry",
    }
    raw_fields_val = info.get("fields")
    raw_fields = list(raw_fields_val) if raw_fields_val is not None else []
    ogr_types_val = info.get("ogr_types")
    ogr_types = list(ogr_types_val) if ogr_types_val is not None else []
    fields = [
        {"name": str(name), "type": ogr_types[i] if i < len(ogr_types) else "unknown", "source": f"{driver_label} schema"}
        for i, name in enumerate(raw_fields)
    ]
    chosen = _select_fields(fields, opts, data)
    feat_count = info.get("features")
    if opts["view"] == "metadata":
        data["total_features"] = {
            "value": int(feat_count) if isinstance(feat_count, int) and feat_count >= 0 else None,
            "exact": isinstance(feat_count, int) and feat_count >= 0,
            "source": f"{driver_label} layer metadata",
        }
        return

    _, _, wkbs, col_arrays = pyogrio.raw.read(
        path, layer=selected, columns=chosen or [], max_features=opts["limit"] + 1, read_geometry=True,
    )
    row_count = len(wkbs)
    more = row_count > opts["limit"]
    sample_n = min(row_count, opts["limit"])
    vertex_budget = [_VERTICES]
    sample_bytes = 0
    for i in range(sample_n):
        attrs = {}
        for j, key in enumerate(chosen):
            val = col_arrays[j][i] if j < len(col_arrays) else None
            attrs[key] = _pyogrio_cell(val)
        data["sample"].append({"sample_index": i, "attributes": attrs})
        raw_wkb = wkbs[i]
        if raw_wkb is not None and len(raw_wkb) > _FEATURE_BYTES:
            raise VectorError(f"{driver_label} geometry exceeds 1 MiB per-feature budget", "vector_budget_exceeded")
        sample_bytes += len(raw_wkb) if raw_wkb is not None else 0
        if sample_bytes > _JSON_BYTES:
            raise VectorError(f"{driver_label} sampled geometry exceeds 8 MiB cumulative budget; lower vector.limit", "vector_budget_exceeded")
        try:
            geom = shapely.from_wkb(bytes(raw_wkb)) if raw_wkb is not None else None
            _merge(data["geometry_sample"], _shapely_observation(geom, vertex_budget[0], vertex_budget))
        except (VectorError, ImportError):
            raise
        except Exception as exc:
            summary = data["geometry_sample"]
            summary["features_checked"] += 1
            summary["invalid_geometries"] += 1
            if summary["invalid_geometries"] <= 3:
                data["warnings"].append(f"Sample feature {i}: {type(exc).__name__}: {str(exc)[:200]}; geometry excluded from sampled bounds.")
    data["total_features"] = {
        "value": int(feat_count) if isinstance(feat_count, int) and feat_count >= 0 else (sample_n if not more else None),
        "exact": isinstance(feat_count, int) and feat_count >= 0 or not more,
        "lower_bound": sample_n,
        "source": f"{driver_label} layer metadata / bounded row read",
    }


def _gdb(path, opts, data, check):
    if "encoding" in opts:
        raise VectorError("vector.encoding applies only to SHP DBF", "invalid_vector_options")
    for index, entry in enumerate(path.iterdir()):
        if index >= 4096:
            raise VectorError("FileGDB directory exceeds internal file budget", "vector_budget_exceeded")
        if entry.is_symlink():
            raise VectorError("symlinks inside FileGDB directory are not permitted", "path_denied")
        if check:
            denied = check(entry)
            if denied:
                raise VectorError(str(denied), "path_denied")
    import pyogrio

    raw_layers = pyogrio.list_layers(path)
    layers = [
        {"name": str(name), "type": "features" if geom is not None else "table",
         **({"geometry_type": str(geom)} if geom is not None else {})}
        for name, geom in raw_layers[:_LAYERS]
    ]
    data["layers"] = layers
    if len(raw_layers) > _LAYERS:
        data["warnings"].append(f"Layer listing truncated to {_LAYERS}; choose an exact vector.layer name.")

    selected = opts.get("layer")
    if selected is not None:
        if not any(str(name) == selected for name, _ in raw_layers):
            raise VectorError(f"unknown or ambiguous layer {selected!r}", "invalid_vector_options")
    else:
        candidates = [item for item in layers if item["type"] == "features"]
        if len(candidates) != 1 or len(raw_layers) > _LAYERS:
            data["selection_required"] = bool(candidates) or len(raw_layers) > _LAYERS
            data["warnings"].append("Select vector.layer explicitly; no first-layer default." if data["selection_required"] else "No feature layers found in FileGDB.")
            return
        selected = candidates[0]["name"]

    _inspect_pyogrio_layer(path, opts, data, selected, driver_label="OpenFileGDB")


def _pyogrio_vector(path, opts, data, check, *, driver_label: str):
    if "encoding" in opts:
        raise VectorError("vector.encoding applies only to SHP DBF", "invalid_vector_options")
    if check:
        denied = check(path)
        if denied:
            raise VectorError(str(denied), "path_denied")
    if path.stat().st_size > _SHP_BYTES:
        raise VectorError(f"{path.name} exceeds {_SHP_BYTES:,}-byte inspection budget; use a dedicated bounded GIS script", "vector_budget_exceeded")

    import pyogrio
    import pyogrio.raw

    raw_layers = pyogrio.list_layers(path)
    layers = [
        {"name": str(name), "type": "features" if geom is not None else "table",
         **({"geometry_type": str(geom)} if geom is not None else {})}
        for name, geom in raw_layers[:_LAYERS]
    ]
    suffix = path.suffix.lower()
    if suffix == ".gpx":
        for item in layers:
            try:
                _, fids, _, _ = pyogrio.raw.read(
                    path, layer=item["name"], columns=[], max_features=1,
                    read_geometry=False, return_fids=True,
                )
                item["has_features"] = bool(fids is not None and len(fids) > 0)
            except Exception:
                item["has_features"] = False
    data["layers"] = layers
    if len(raw_layers) > _LAYERS:
        data["warnings"].append(f"Layer listing truncated to {_LAYERS}; choose an exact vector.layer name.")

    selected = opts.get("layer")
    if selected is not None:
        if not any(str(name) == selected for name, _ in raw_layers):
            raise VectorError(f"unknown or ambiguous layer {selected!r}", "invalid_vector_options")
    elif not layers:
        data["warnings"].append(f"No layers found in {driver_label}.")
        return
    elif len(layers) == 1 and len(raw_layers) <= _LAYERS:
        selected = layers[0]["name"]
    elif suffix == ".gpx":
        nonempty_primary = [item["name"] for item in layers if item["name"] in ("tracks", "routes", "waypoints") and item.get("has_features")]
        nonempty_all = [item["name"] for item in layers if item.get("has_features")]
        if len(nonempty_primary) == 1:
            selected = nonempty_primary[0]
            others = [name for name in nonempty_all if name != selected]
            if others:
                data["warnings"].append(
                    f"Auto-selected GPX layer {selected!r}; pass vector.layer explicitly to inspect other non-empty layers ({', '.join(others)})."
                )
        elif len(nonempty_primary) > 1 or len(nonempty_all) > 1:
            data["selection_required"] = True
            data["warnings"].append("Multiple non-empty GPX layers found; select vector.layer explicitly.")
            return
        elif len(nonempty_all) == 1:
            selected = nonempty_all[0]
        else:
            selected = layers[0]["name"]
    else:
        data["selection_required"] = True
        data["warnings"].append("Select vector.layer explicitly; no first-layer default.")
        return

    _inspect_pyogrio_layer(path, opts, data, selected, driver_label=driver_label)


def _kml(path, opts, data, check):
    _pyogrio_vector(path, opts, data, check, driver_label="KML")


def _gpx(path, opts, data, check):
    _pyogrio_vector(path, opts, data, check, driver_label="GPX")


def _report(path, data, cap, error=None):
    titles = {
        ".shp": "Shapefile Vector",
        ".geojson": "GeoJSON Vector",
        ".gpkg": "GeoPackage Dataset",
        ".gdb": "FileGDB Dataset",
        ".kml": "KML Vector",
        ".gpx": "GPX Vector",
    }
    lines = [f"{titles.get(path.suffix.lower(), 'Vector')}: {path.name}",
             "Read-only inspection: source CRS/coordinates retained; no reprojection, geometry repair or area calculation."]
    if error:
        lines.insert(0, f"Error: {error}")
    labels = {"layers": "Available Layers", "selected_layer": "Selected Layer", "crs": "Source CRS", "bounds": "Bounding Box (source XY units)",
              "declared_geometry": "Declared Geometry Type", "total_features": "Total Features (accuracy/source)",
              "encoding": "DBF Encoding", "geometry_sample": "Sample Geometry Summary", "schema_summary": "Schema Summary",
              "fields": "Fields (types and source)", "sample_fields": "Sampled Fields"}
    for key, label in labels.items():
        if key in data:
            lines.append(f"{label}: {json.dumps(data[key], ensure_ascii=False, allow_nan=False)}")
            if key == "bounds" and data[key] is not None:
                lines.append("Bounding box is a coordinate envelope, not feature area. Do not divide its area by the feature count. For area, measure actual geometries in a suitable projected CRS or with a geodesic method.")
    lines.extend(f"Warning: {warning}" for warning in data["warnings"])
    lines.append("Attribute Preview (bounded sample, not a whole-layer summary; missing property differs from null; cell previews may be truncated):")
    lines.extend(json.dumps(row, ensure_ascii=False, allow_nan=False) for row in data["sample"])
    report = "\n".join(lines)
    if len(report) > cap:
        marker = "\n[Vector output truncated; select fewer vector.fields/features or inspect metadata.]"
        report = report[:max(0, cap-len(marker))] + marker[:cap]
        data["report_truncated"] = True
    return report


def inspect_vector(path: Path | str, *, options: dict | None = None, limit: int = 10,
                   max_output_chars: int = 50_000,
                   check_path: Callable[[Path], str | None] | None = None) -> VectorInspection:
    """Inspect supported local vector datasets with bounded samples and provenance.

    GeoJSON: <=8 MiB strict JSON; SHP: <=32 MiB companion dataset; GPKG:
    bounded SQL time/steps and <=1 MiB sampled geometry. <=500 features and
    <=20,000 vertices per sample. Budgets fail explicitly, never imply full scans.
    The optional path checker applies to the source and every discovered sidecar.
    """
    p = Path(path)
    data = {"format": p.suffix.lower(), "warnings": [], "sample": [], "geometry_sample": _sample_summary()}
    cap = 50_000
    try:
        if type(max_output_chars) is not int or max_output_chars < 1:
            raise VectorError("max_output_chars must be positive", "invalid_vector_options")
        cap = min(max_output_chars, 50_000)
        opts = _options(options, limit)
        if check_path:
            denied = check_path(p)
            if denied:
                raise VectorError(str(denied), "path_denied")
        if p.suffix.lower() == ".gdb":
            if not p.is_dir():
                raise VectorError(f"not a FileGDB directory: {p}", "file_not_found")
        elif not p.is_file():
            raise VectorError(f"not a regular file: {p}", "file_not_found")
        readers = {".shp": _shapefile, ".geojson": _geojson, ".gpkg": _gpkg, ".gdb": _gdb, ".kml": _kml, ".gpx": _gpx}
        reader = readers.get(p.suffix.lower())
        if reader is None:
            raise VectorError("supported inspection formats are SHP, GeoPackage, FileGDB, GeoJSON, KML and GPX; use a dedicated driver for other formats", "unsupported_vector_format")
        reader(p, opts, data, check_path)
        return VectorInspection(_report(p, data, cap), data)
    except VectorError as exc:
        return VectorInspection(_report(p, data, cap, str(exc)), data, exc.code)
    except UnicodeError as exc:
        message = f"strict text decoding failed ({type(exc).__name__}); for SHP supply a valid CPG or vector.encoding; GeoJSON/PRJ require UTF-8. No replacement decoding used."
        return VectorInspection(_report(p, data, cap, message), data, "vector_encoding_error")
    except ImportError as exc:
        return VectorInspection(_report(p, data, cap, f"missing GIS dependency {exc.name}; install pyshp, pyproj and shapely as needed"), data, "missing_vector_dependency")
    except (ValueError, OSError, sqlite3.Error, struct.error, RecursionError) as exc:
        code = "vector_budget_exceeded" if isinstance(exc, sqlite3.OperationalError) and "interrupted" in str(exc).lower() else "vector_read_error"
        return VectorInspection(_report(p, data, cap, f"{type(exc).__name__}: {str(exc)[:500]}"), data, code)
    except Exception as exc:
        # Third-party format exceptions (e.g. pyshp.ShapefileException) are not
        # all ValueError subclasses. Retain diagnostics rather than crashing Read.
        return VectorInspection(_report(p, data, cap, f"{type(exc).__name__}: {str(exc)[:500]}"), data, "vector_read_error")
