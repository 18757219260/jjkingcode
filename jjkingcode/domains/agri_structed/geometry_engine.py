"""Vectorized GEOS / WGS-84 geodesic spatial validation, cleaning, and editing engine."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pyogrio
from pyproj import CRS, Geod, Transformer
import shapely
from shapely.geometry import LineString, Polygon, shape
from shapely.ops import split as shapely_split

from .db import AgriStorageError

WGS84_GEOD = Geod(ellps="WGS84")
MU_IN_M2 = 2000.0 / 3.0  # 1 亩 = 666.6666666666666 m²
SLIVER_THRESHOLD_M2 = 10.0
SMALL_PARCEL_WARNING_M2 = 100.0
CONFIRMED_OVERLAP_BLOCK_M2 = 1.0
DEDUP_EPS_DEG = 1e-8
COORD_PRECISION_DECIMALS = 7

# Standard Krasovsky 1940 / GCJ-02 constants
_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323


class GeometryEngineError(AgriStorageError):
    def __init__(self, message: str, *, code: str = "invalid_geometry", status: int = 400, details: dict | None = None):
        super().__init__(message, code=code, status=status, details=details)


@dataclass
class CleanedParcelGeometry:
    geom: Polygon
    geom_wkb: bytes
    geom_sha256: str
    bbox: tuple[float, float, float, float]  # (min_x, min_y, max_x, max_y)
    area_m2: float
    area_mu: float
    perimeter_m: float
    vertex_count: int
    qa_flag: str  # 'ok' | 'sliver_quarantined'
    duplicate_vertices_removed: int = 0
    warnings: list[dict[str, Any]] = field(default_factory=list)

    def to_geojson_geometry(self) -> dict[str, Any]:
        return json.loads(shapely.to_geojson(self.geom))


def m2_to_mu(area_m2: float) -> float:
    return area_m2 / MU_IN_M2


# ---------------------------------------------------------------------------
# GCJ-02 <-> WGS-84 exact forward & iterative fixed-point inverse (< 0.1 mm)
# ---------------------------------------------------------------------------

def _out_of_china(lon: float, lat: float) -> bool:
    return not (72.004 <= lon <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _gcj_transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _gcj_transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lon: float, lat: float) -> tuple[float, float]:
    if _out_of_china(lon, lat):
        return (lon, lat)
    dlat = _gcj_transform_lat(lon - 105.0, lat - 35.0)
    dlon = _gcj_transform_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1.0 - _GCJ_EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_GCJ_A * (1.0 - _GCJ_EE)) / (magic * sqrtmagic) * math.pi)
    dlon = (dlon * 180.0) / (_GCJ_A / sqrtmagic * math.cos(radlat) * math.pi)
    return (lon + dlon, lat + dlat)


def gcj02_to_wgs84(gcj_lon: float, gcj_lat: float) -> tuple[float, float]:
    if _out_of_china(gcj_lon, gcj_lat):
        return (gcj_lon, gcj_lat)
    wgs_lon, wgs_lat = gcj_lon, gcj_lat
    for _ in range(6):
        est_lon, est_lat = wgs84_to_gcj02(wgs_lon, wgs_lat)
        dlon = est_lon - gcj_lon
        dlat = est_lat - gcj_lat
        wgs_lon -= dlon
        wgs_lat -= dlat
        if abs(dlon) < 1e-11 and abs(dlat) < 1e-11:
            break
    return (wgs_lon, wgs_lat)


def _gcj_transform_arrays(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    pi = math.pi
    abs_x = np.abs(x)
    sqrt_abs_x = np.sqrt(abs_x)
    dlat = (
        -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * sqrt_abs_x
        + (20.0 * np.sin(6.0 * x * pi) + 20.0 * np.sin(2.0 * x * pi)) * (2.0 / 3.0)
        + (20.0 * np.sin(y * pi) + 40.0 * np.sin(y / 3.0 * pi)) * (2.0 / 3.0)
        + (160.0 * np.sin(y / 12.0 * pi) + 320.0 * np.sin(y * pi / 30.0)) * (2.0 / 3.0)
    )
    dlon = (
        300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * sqrt_abs_x
        + (20.0 * np.sin(6.0 * x * pi) + 20.0 * np.sin(2.0 * x * pi)) * (2.0 / 3.0)
        + (20.0 * np.sin(x * pi) + 40.0 * np.sin(x / 3.0 * pi)) * (2.0 / 3.0)
        + (150.0 * np.sin(x / 12.0 * pi) + 300.0 * np.sin(x / 30.0 * pi)) * (2.0 / 3.0)
    )
    return dlon, dlat


def _gcj02_to_wgs84_array(xy: np.ndarray) -> np.ndarray:
    """Vectorized GCJ-02 -> WGS-84 fixed-point inverse for (N, 2) coordinate arrays."""
    out = np.array(xy, dtype=np.float64, copy=True)
    if out.size == 0:
        return out
    lon = out[:, 0]
    lat = out[:, 1]
    in_china = (lon >= 72.004) & (lon <= 137.8347) & (lat >= 0.8293) & (lat <= 55.8271)
    if not np.any(in_china):
        return out

    gcj_lon = lon[in_china]
    gcj_lat = lat[in_china]
    wgs_lon = gcj_lon.copy()
    wgs_lat = gcj_lat.copy()
    pi = math.pi
    minor_axis = _GCJ_A * (1.0 - _GCJ_EE)
    for _ in range(6):
        dlon_raw, dlat_raw = _gcj_transform_arrays(wgs_lon - 105.0, wgs_lat - 35.0)
        radlat = wgs_lat * (pi / 180.0)
        sin_r = np.sin(radlat)
        magic = 1.0 - _GCJ_EE * sin_r * sin_r
        sqrtmagic = np.sqrt(magic)
        dlat = (dlat_raw * 180.0) / ((minor_axis / (magic * sqrtmagic)) * pi)
        dlon = (dlon_raw * 180.0) / ((_GCJ_A / sqrtmagic) * np.cos(radlat) * pi)
        err_lon = (wgs_lon + dlon) - gcj_lon
        err_lat = (wgs_lat + dlat) - gcj_lat
        wgs_lon -= err_lon
        wgs_lat -= err_lat
        if float(np.max(np.abs(err_lon))) < 1e-11 and float(np.max(np.abs(err_lat))) < 1e-11:
            break
    out[in_china, 0] = wgs_lon
    out[in_china, 1] = wgs_lat
    return out


def apply_gcj02_vertex_delta(
    base_wgs84_ring: list[tuple[float, float] | list[float]],
    edited_gcj02_vertices: list[dict[str, Any]],
) -> list[tuple[float, float]]:
    """
    Incremental GCJ-02 -> WGS-84 vertex update.
    Untouched original vertices preserve exact float64 WGS-84 values bit-for-bit.

    edited_gcj02_vertices entries:
      {"op": "move", "index": int, "gcj": [lon, lat]}
      {"op": "insert", "after_index": int, "gcj": [lon, lat]}
      {"op": "delete", "index": int}
    """
    if len(base_wgs84_ring) < 4:
        raise GeometryEngineError("原始环顶点数不足 4 个", code="invalid_ring")
    open_pts: list[tuple[float, float]] = [(float(pt[0]), float(pt[1])) for pt in base_wgs84_ring[:-1]]
    if base_wgs84_ring[0][0] != base_wgs84_ring[-1][0] or base_wgs84_ring[0][1] != base_wgs84_ring[-1][1]:
        open_pts = [(float(pt[0]), float(pt[1])) for pt in base_wgs84_ring]

    # Apply moves first on original indices, then structural edits in reverse index order
    moves = [op for op in edited_gcj02_vertices if op.get("op") == "move"]
    for mv in moves:
        idx = int(mv["index"])
        if not (0 <= idx < len(open_pts)):
            raise GeometryEngineError(f"顶点索引越界：{idx}", code="vertex_index_out_of_range")
        raw_gcj = mv.get("gcj") or mv.get("gcj_coord") or mv.get("coord")
        if not raw_gcj or len(raw_gcj) < 2:
            raise GeometryEngineError("move 顶点增量须提供 gcj 坐标 [lon, lat]", code="missing_gcj_coord")
        glon, glat = float(raw_gcj[0]), float(raw_gcj[1])
        open_pts[idx] = gcj02_to_wgs84(glon, glat)

    deletes = sorted(
        [op for op in edited_gcj02_vertices if op.get("op") == "delete"],
        key=lambda x: int(x["index"]),
        reverse=True,
    )
    for dl in deletes:
        idx = int(dl["index"])
        if not (0 <= idx < len(open_pts)):
            raise GeometryEngineError(f"删除顶点索引越界：{idx}", code="vertex_index_out_of_range")
        open_pts.pop(idx)

    inserts = sorted(
        [op for op in edited_gcj02_vertices if op.get("op") == "insert"],
        key=lambda x: int(x["after_index"]),
        reverse=True,
    )
    for ins in inserts:
        after_idx = int(ins["after_index"])
        if not (-1 <= after_idx < len(open_pts)):
            raise GeometryEngineError(f"插入顶点位置越界：{after_idx}", code="vertex_index_out_of_range")
        raw_gcj = ins.get("gcj") or ins.get("gcj_coord") or ins.get("coord")
        if not raw_gcj or len(raw_gcj) < 2:
            raise GeometryEngineError("insert 顶点增量须提供 gcj 坐标 [lon, lat]", code="missing_gcj_coord")
        glon, glat = float(raw_gcj[0]), float(raw_gcj[1])
        open_pts.insert(after_idx + 1, gcj02_to_wgs84(glon, glat))

    if len(open_pts) < 3:
        raise GeometryEngineError("编辑后多边形有效顶点数少于 3 个", code="too_few_vertices")
    return [*open_pts, open_pts[0]]


# ---------------------------------------------------------------------------
# Geodesic area, metric Hausdorff drift, and canonical polygon normalization
# ---------------------------------------------------------------------------

def compute_geodesic_area_perimeter(geom: Any) -> tuple[float, float]:
    """Compute exact WGS-84 ellipsoid net area (m²) and perimeter (m) for Polygon/MultiPolygon."""
    if geom is None or geom.is_empty:
        return (0.0, 0.0)
    gtype = geom.geom_type
    if gtype == "Polygon":
        oriented = shapely.orient_polygons(geom, exterior_cw=False)
        area, perim = WGS84_GEOD.geometry_area_perimeter(oriented)
        return (abs(float(area)), abs(float(perim)))
    if gtype == "MultiPolygon":
        total_a = 0.0
        total_p = 0.0
        for sub in geom.geoms:
            a, p = compute_geodesic_area_perimeter(sub)
            total_a += a
            total_p += p
        return (total_a, total_p)
    if gtype == "GeometryCollection":
        total_a = 0.0
        total_p = 0.0
        for sub in geom.geoms:
            if sub.geom_type in ("Polygon", "MultiPolygon"):
                a, p = compute_geodesic_area_perimeter(sub)
                total_a += a
                total_p += p
        return (total_a, total_p)
    return (0.0, 0.0)


def compute_metric_hausdorff_m(base_geom: Polygon, current_geom: Polygon) -> float:
    """Compute meter-unit Hausdorff maximum drift using local azimuthal equidistant projection."""
    c = base_geom.centroid
    aeqd = CRS.from_proj4(f"+proj=aeqd +lat_0={c.y:.7f} +lon_0={c.x:.7f} +datum=WGS84 +units=m +no_defs")
    tr = Transformer.from_crs("EPSG:4326", aeqd, always_xy=True)
    g1_m = shapely.transform(base_geom, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
    g2_m = shapely.transform(current_geom, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
    return float(shapely.hausdorff_distance(g1_m, g2_m))


def _dedup_closed_ring(coords: np.ndarray, eps: float = DEDUP_EPS_DEG) -> tuple[np.ndarray, int]:
    """Remove consecutive duplicate points within eps degrees while keeping ring closed."""
    if len(coords) < 4:
        return coords, 0
    if not (np.isfinite(coords).all()):
        raise GeometryEngineError("几何坐标包含非有限数值（NaN/Inf）", code="non_finite_coordinates")
    # Check closure
    if abs(coords[0, 0] - coords[-1, 0]) > 0.0 or abs(coords[0, 1] - coords[-1, 1]) > 0.0:
        if math.hypot(float(coords[0, 0] - coords[-1, 0]), float(coords[0, 1] - coords[-1, 1])) > eps:
            raise GeometryEngineError("多边形坐标环未闭合（首尾顶点不一致）", code="unclosed_ring")
        coords = np.vstack([coords[:-1], coords[0:1]])

    diffs = np.hypot(np.diff(coords[:, 0]), np.diff(coords[:, 1]))
    keep_mask = np.ones(len(coords), dtype=bool)
    keep_mask[1:] = diffs >= eps
    # Always keep closing vertex aligned with first vertex
    deduped = coords[keep_mask]
    removed = int(len(coords) - len(deduped))
    if len(deduped) >= 2 and (deduped[0, 0] != deduped[-1, 0] or deduped[0, 1] != deduped[-1, 1]):
        deduped = np.vstack([deduped, deduped[0:1]])
    elif len(deduped) >= 2 and math.hypot(float(deduped[-2, 0] - deduped[0, 0]), float(deduped[-2, 1] - deduped[0, 1])) < eps:
        deduped = np.vstack([deduped[:-2], deduped[0:1]])
        removed += 1
    return deduped, removed


def _rotate_closed_ring_canonical(coords: np.ndarray) -> np.ndarray:
    """Rotate closed ring so lexicographically smallest (lon, lat) vertex is at index 0."""
    open_pts = coords[:-1]
    # Lexicographical minimum by (lon, lat)
    min_idx = int(np.lexsort((open_pts[:, 1], open_pts[:, 0]))[0])
    if min_idx == 0:
        return coords
    rotated = np.vstack([open_pts[min_idx:], open_pts[:min_idx], open_pts[min_idx : min_idx + 1]])
    return rotated


def _validate_raw_geojson_rings(geom_dict: dict[str, Any]) -> None:
    """Strictly validate raw GeoJSON coordinate structure & closure before Shapely construction."""
    gtype = geom_dict.get("type")
    coords = geom_dict.get("coordinates")
    if gtype == "GeometryCollection":
        for sub in geom_dict.get("geometries") or []:
            if isinstance(sub, dict):
                _validate_raw_geojson_rings(sub)
        return
    if gtype not in ("Polygon", "MultiPolygon"):
        raise GeometryEngineError(f"仅支持 Polygon 或单部件 MultiPolygon，收到：{gtype}", code="non_polygon_geometry")
    if not isinstance(coords, (list, tuple)) or not coords:
        raise GeometryEngineError("多边形坐标数组为空", code="empty_geometry")

    polys = [coords] if gtype == "Polygon" else coords
    if gtype == "MultiPolygon" and len(polys) > 1:
        raise GeometryEngineError(
            f"检测到包含 {len(polys)} 个独立多边形的匿名 MultiPolygon，请拆分为独立田块要素",
            code="anonymous_multipolygon",
        )
    for poly in polys:
        if not isinstance(poly, (list, tuple)) or not poly:
            raise GeometryEngineError("多边形缺少外环坐标", code="empty_geometry")
        for ring in poly:
            if not isinstance(ring, (list, tuple)) or len(ring) < 4:
                raise GeometryEngineError("多边形坐标环至少需要 4 个闭合坐标点", code="invalid_ring_length")
            for pt in ring:
                if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                    raise GeometryEngineError("坐标点必须至少包含经度与纬度", code="invalid_coordinate")
                x, y = pt[0], pt[1]
                if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                    raise GeometryEngineError("坐标点数值类型非法", code="invalid_coordinate")
                if not (math.isfinite(x) and math.isfinite(y)):
                    raise GeometryEngineError("坐标包含 NaN 或 Infinity", code="non_finite_coordinates")
            if float(ring[0][0]) != float(ring[-1][0]) or float(ring[0][1]) != float(ring[-1][1]):
                raise GeometryEngineError("多边形坐标环未闭合（首尾顶点不一致）", code="unclosed_ring")


def clean_parcel_geometry(
    raw_geom: Any,
    *,
    already_wgs84: bool = True,
    preserved_exact_vertices: set[tuple[float, float]] | None = None,
) -> CleanedParcelGeometry:
    """
    Full deterministic cleaning & canonicalization pipeline for a single parcel geometry (in EPSG:4326):
      1. Raw closure & finite check -> 2D conversion
      2. Unwrap 1-part MultiPolygon / reject multi-island MultiPolygon / extract 1-polygon GeometryCollection
      3. Check WGS-84 lon/lat range
      4. Deduplicate consecutive vertices (<1e-8°) -> verify topology is_valid
      5. Orient exterior CCW / interior CW -> round to 7 decimals (preserving pinned exact vertices if provided)
      6. Re-deduplicate & re-verify topology is_valid + orientation + canonical start vertex + hole sort
      7. Deterministic little-endian 2D WKB + SHA-256 + WGS-84 geodesic net area & QA classification
    """
    warnings: list[dict[str, Any]] = []
    if isinstance(raw_geom, dict):
        _validate_raw_geojson_rings(raw_geom)
        geom = shape(raw_geom)
    elif isinstance(raw_geom, (bytes, bytearray, memoryview)):
        try:
            geom = shapely.from_wkb(bytes(raw_geom))
        except Exception as exc:
            raise GeometryEngineError(f"无法解析 WKB 几何：{exc}", code="corrupt_wkb") from exc
    elif isinstance(raw_geom, shapely.Geometry):
        geom = raw_geom
    else:
        raise GeometryEngineError("不支持的几何输入类型", code="invalid_geometry_type")

    if geom is None or geom.is_empty:
        raise GeometryEngineError("几何对象为空", code="empty_geometry")

    if not np.isfinite(shapely.get_coordinates(geom)).all():
        raise GeometryEngineError("几何坐标包含 NaN 或 Infinity", code="non_finite_coordinates")

    geom = shapely.force_2d(geom)
    gtype = geom.geom_type

    if gtype == "GeometryCollection":
        poly_parts: list[Polygon] = []
        for sub in geom.geoms:
            if sub.geom_type == "Polygon" and not sub.is_empty:
                poly_parts.append(sub)
            elif sub.geom_type == "MultiPolygon" and not sub.is_empty:
                poly_parts.extend([p for p in sub.geoms if not p.is_empty])
        if not poly_parts:
            raise GeometryEngineError("GeometryCollection 中不包含有效多边形", code="non_polygon_geometry")
        if len(poly_parts) > 1:
            raise GeometryEngineError(
                f"GeometryCollection 含 {len(poly_parts)} 个独立多边形，禁止合并为单块田",
                code="anonymous_multipolygon",
            )
        geom = poly_parts[0]
        gtype = "Polygon"
        warnings.append({"code": "geometry_collection_extracted", "message": "已从 GeometryCollection 提取多边形要素并丢弃非面要素"})

    if gtype == "MultiPolygon":
        non_empty = [p for p in geom.geoms if not p.is_empty]
        if not non_empty:
            raise GeometryEngineError("MultiPolygon 为空", code="empty_geometry")
        if len(non_empty) > 1:
            raise GeometryEngineError(
                f"禁止导入包含 {len(non_empty)} 个分离岛屿的匿名 MultiPolygon，请先拆分为独立 Simple Polygon",
                code="anonymous_multipolygon",
            )
        geom = non_empty[0]
        gtype = "Polygon"

    if gtype != "Polygon":
        raise GeometryEngineError(f"田块几何必须为 Polygon，当前为：{gtype}", code="non_polygon_geometry")

    assert isinstance(geom, Polygon)
    min_x, min_y, max_x, max_y = geom.bounds
    if already_wgs84 and not (-180.0 <= min_x <= max_x <= 180.0 and -90.0 <= min_y <= max_y <= 90.0):
        raise GeometryEngineError(
            f"坐标超出 WGS-84 经纬度有效范围：bounds=({min_x:.4f}, {min_y:.4f}, {max_x:.4f}, {max_y:.4f})，请检查投影坐标系",
            code="crs_out_of_bounds",
        )

    # Step 4: Consecutive vertex deduplication (<1e-8°) before topology check
    total_dup_removed = 0
    ext_arr = np.asarray(geom.exterior.coords, dtype=np.float64)
    ext_dedup, rm = _dedup_closed_ring(ext_arr, DEDUP_EPS_DEG)
    total_dup_removed += rm
    if len(ext_dedup) < 4:
        raise GeometryEngineError("剔除重复顶点后外环有效顶点不足 3 个", code="degenerate_polygon")

    holes_dedup: list[np.ndarray] = []
    for interior in geom.interiors:
        h_arr = np.asarray(interior.coords, dtype=np.float64)
        h_dedup, h_rm = _dedup_closed_ring(h_arr, DEDUP_EPS_DEG)
        total_dup_removed += h_rm
        if len(h_dedup) < 4:
            raise GeometryEngineError("剔除重复顶点后内环孔洞有效顶点不足 3 个", code="degenerate_hole")
        holes_dedup.append(h_dedup)

    poly_pre = Polygon(ext_dedup, holes_dedup)
    if not shapely.is_valid(poly_pre):
        reason = shapely.is_valid_reason(poly_pre)
        raise GeometryEngineError(f"几何拓扑不合法（自相交或环异常）：{reason}", code="invalid_topology")

    # Step 5 & 6: Orient CCW/CW -> round to 7 decimals (unless exact vertices pinned) -> re-verify & canonical start
    poly_oriented = shapely.orient_polygons(poly_pre, exterior_cw=False)

    def _round_ring(ring_coords: np.ndarray) -> tuple[np.ndarray, int]:
        if preserved_exact_vertices:
            out = ring_coords.copy()
            for idx in range(len(out)):
                pt = (float(out[idx, 0]), float(out[idx, 1]))
                if pt not in preserved_exact_vertices:
                    out[idx, 0] = round(pt[0], COORD_PRECISION_DECIMALS)
                    out[idx, 1] = round(pt[1], COORD_PRECISION_DECIMALS)
        else:
            out = np.round(ring_coords, COORD_PRECISION_DECIMALS)
        return _dedup_closed_ring(out, DEDUP_EPS_DEG)

    ext_round, rm2 = _round_ring(np.asarray(poly_oriented.exterior.coords, dtype=np.float64))
    total_dup_removed += rm2
    if len(ext_round) < 4:
        raise GeometryEngineError("坐标精度规范化后多边形退化", code="degenerate_polygon")

    holes_round: list[np.ndarray] = []
    for interior in poly_oriented.interiors:
        hr, hrm2 = _round_ring(np.asarray(interior.coords, dtype=np.float64))
        total_dup_removed += hrm2
        if len(hr) < 4:
            raise GeometryEngineError("坐标精度规范化后孔洞退化", code="degenerate_hole")
        holes_round.append(hr)

    poly_post = Polygon(ext_round, holes_round)
    if not shapely.is_valid(poly_post):
        reason = shapely.is_valid_reason(poly_post)
        raise GeometryEngineError(f"7 位小数舍入后产生拓扑自相交：{reason}", code="invalid_topology_after_rounding")

    poly_post = shapely.orient_polygons(poly_post, exterior_cw=False)

    # Canonical start vertex rotation + hole ordering
    canon_ext = _rotate_closed_ring_canonical(np.asarray(poly_post.exterior.coords, dtype=np.float64))
    canon_holes = [
        _rotate_closed_ring_canonical(np.asarray(ring.coords, dtype=np.float64))
        for ring in poly_post.interiors
    ]
    canon_holes.sort(key=lambda r: (float(r[0, 0]), float(r[0, 1])))

    canon_poly = Polygon(canon_ext, canon_holes)
    wkb_bytes = bytes(shapely.to_wkb(canon_poly, byte_order=1, output_dimension=2))
    geom_hash = hashlib.sha256(wkb_bytes).hexdigest()

    area_m2, perimeter_m = compute_geodesic_area_perimeter(canon_poly)
    if area_m2 <= 0.0:
        raise GeometryEngineError("多边形椭球测地面积为 0", code="zero_area_polygon")
    area_mu = m2_to_mu(area_m2)

    if total_dup_removed > 0:
        warnings.append({
            "code": "duplicate_vertices_cleaned",
            "message": f"已自动清理 {total_dup_removed} 处连续重复顶点",
            "count": total_dup_removed,
        })

    if area_m2 < SLIVER_THRESHOLD_M2:
        qa_flag = "sliver_quarantined"
        warnings.append({
            "code": "sliver_quarantined",
            "message": f"检测到碎面图斑（{area_m2:.4f} m² < 10 m²），已自动纳入碎面隔离池，禁止直接标为实种",
            "area_m2": round(area_m2, 4),
        })
    else:
        qa_flag = "ok"
        if area_m2 < SMALL_PARCEL_WARNING_M2:
            warnings.append({
                "code": "small_parcel_warning",
                "message": f"检测到微小图斑（{area_m2:.2f} m²，介于 10~100 m²），请核实是否为渠埂或碎块",
                "area_m2": round(area_m2, 4),
            })

    v_cnt = int(len(canon_ext) + sum(len(h) for h in canon_holes))
    bx0, by0, bx1, by1 = canon_poly.bounds
    return CleanedParcelGeometry(
        geom=canon_poly,
        geom_wkb=wkb_bytes,
        geom_sha256=geom_hash,
        bbox=(float(bx0), float(by0), float(bx1), float(by1)),
        area_m2=area_m2,
        area_mu=area_mu,
        perimeter_m=perimeter_m,
        vertex_count=v_cnt,
        qa_flag=qa_flag,
        duplicate_vertices_removed=total_dup_removed,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Format-aware vector reader & vectorized batch CRS reprojection
# ---------------------------------------------------------------------------

def _parse_crs(crs_obj: Any) -> CRS | None:
    if crs_obj is None:
        return None
    try:
        return CRS.from_user_input(crs_obj)
    except Exception as exc:
        raise GeometryEngineError(f"无法识别的坐标系定义：{crs_obj}", code="invalid_crs") from exc


def read_and_clean_vector_file(
    file_path: str | Path,
    *,
    layer: str | None = None,
    declared_crs: str | None = None,
    filter_expr: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Read OGC GeoPackage / RFC 7946 GeoJSON / Shapefile / GeoParquet, enforce format CRS rules,
    vectorize reprojection to EPSG:4326, and run deterministic parcel geometry cleaning.
    """
    path = Path(file_path)
    if not path.is_file():
        raise GeometryEngineError(f"空间文件不存在：{path}", code="file_not_found", status=404)

    suffix = path.suffix.lower()
    if suffix == ".shp":
        prj_path = path.with_suffix(".prj")
        if not prj_path.is_file() or prj_path.stat().st_size == 0:
            raise GeometryEngineError(
                f"Shapefile 缺少 .prj 空间参考文件，拒绝盲猜坐标系：{path.name}",
                code="missing_crs",
            )

    if suffix in (".geojson", ".json"):
        raw_text = path.read_text(encoding="utf-8")
        try:
            doc = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GeometryEngineError(f"GeoJSON 解析失败：{exc}", code="invalid_geojson") from exc
        file_crs = None
        if isinstance(doc, dict) and isinstance(doc.get("crs"), dict):
            crs_name = ((doc["crs"].get("properties") or {}).get("name"))
            if crs_name:
                file_crs = _parse_crs(crs_name)
        src_crs = _parse_crs(declared_crs) if declared_crs else (file_crs or CRS.from_epsg(4326))

        if isinstance(doc, dict) and doc.get("type") == "FeatureCollection":
            raw_features = doc.get("features") or []
            collection_meta = {k: v for k, v in doc.items() if k not in ("type", "features")}
        elif isinstance(doc, dict) and doc.get("type") == "Feature":
            raw_features = [doc]
            collection_meta = {}
        else:
            raw_features = [{"type": "Feature", "properties": {}, "geometry": doc}]
            collection_meta = {}

        records: list[tuple[int, Any, dict[str, Any]]] = []
        for idx, feat in enumerate(raw_features):
            if not isinstance(feat, dict):
                continue
            props = dict(feat.get("properties") or {})
            if feat.get("id") is not None and "_feature_id" not in props:
                props["_feature_id"] = feat.get("id")
            if filter_expr and not _match_filter(props, filter_expr):
                continue
            records.append((idx, feat.get("geometry"), props))

        return _process_raw_records(
            records,
            src_crs=src_crs,
            source_name=path.name,
            layer_name=layer or path.stem,
            collection_meta=collection_meta,
        )

    if suffix in (".parquet", ".geoparquet"):
        import geopandas as gpd
        gdf = gpd.read_parquet(path)
        src_crs = _parse_crs(declared_crs) if declared_crs else _parse_crs(gdf.crs)
        if src_crs is None:
            raise GeometryEngineError(f"{path.name} 缺少内嵌 CRS 定义，请显式指定 declared_crs", code="missing_crs")
        records = []
        geom_col = gdf.geometry.name
        prop_cols = [c for c in gdf.columns if c != geom_col]
        for idx, row in enumerate(gdf.itertuples(index=False)):
            row_dict = row._asdict()
            props = {c: _json_safe_prop(row_dict[c]) for c in prop_cols}
            if filter_expr and not _match_filter(props, filter_expr):
                continue
            records.append((idx, row_dict[geom_col], props))
        return _process_raw_records(
            records,
            src_crs=src_crs,
            source_name=path.name,
            layer_name=layer or path.stem,
            collection_meta={},
        )

    # GPKG / SHP / OGR formats via pyogrio
    layers_arr = pyogrio.list_layers(path)
    available_layers = [str(row[0]) for row in layers_arr]
    collection_meta: dict[str, Any] = {"available_layers": available_layers}
    if suffix == ".gpkg":
        collection_meta.update(_inspect_gpkg_readonly_tags(path, available_layers))

    target_layer = layer or (available_layers[0] if available_layers else None)
    info = pyogrio.read_info(path, layer=target_layer)
    src_crs = _parse_crs(declared_crs) if declared_crs else _parse_crs(info.get("crs"))
    if src_crs is None:
        raise GeometryEngineError(f"{path.name} 缺少空间参考（CRS），拒绝无坐标系导入", code="missing_crs")

    where_sql = _build_ogr_where(filter_expr, info.get("fields")) if filter_expr else None
    gdf = pyogrio.read_dataframe(path, layer=target_layer, where=where_sql, fid_as_index=True)
    geom_col = gdf.geometry.name
    prop_cols = [c for c in gdf.columns if c != geom_col]
    records = []
    for fid, row in gdf.iterrows():
        props = {c: _json_safe_prop(row[c]) for c in prop_cols}
        props.setdefault("_source_fid", str(fid))
        if filter_expr and where_sql is None and not _match_filter(props, filter_expr):
            continue
        records.append((int(fid) if isinstance(fid, (int, np.integer)) else len(records), row[geom_col], props))

    return _process_raw_records(
        records,
        src_crs=src_crs,
        source_name=path.name,
        layer_name=target_layer or path.stem,
        collection_meta=collection_meta,
    )


def _inspect_gpkg_readonly_tags(path: Path, layers: list[str]) -> dict[str, Any]:
    import sqlite3
    meta: dict[str, Any] = {}
    if "meta_season_summary" in layers:
        meta["has_meta_season_summary"] = True
    try:
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_season_summary'").fetchone():
                meta["has_meta_season_summary"] = True
                row = con.execute("SELECT export_mode FROM meta_season_summary LIMIT 1").fetchone()
                if row and row[0]:
                    meta["export_mode"] = str(row[0])
        finally:
            con.close()
    except Exception:
        pass
    return meta


def _json_safe_prop(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (bool, str, int)):
        return val
    if isinstance(val, np.integer):
        return int(val)
    if isinstance(val, (float, np.floating)):
        f = float(val)
        return f if math.isfinite(f) else None
    return str(val)


def _normalize_filter_clauses(filter_expr: dict[str, Any] | None) -> list[tuple[str, str, Any]]:
    """Support both structured {'field': 'nhxm', 'op': '=', 'value': ...} and shorthand {'nhxm': '...'}."""
    if not filter_expr:
        return []
    if not isinstance(filter_expr, dict):
        raise GeometryEngineError("筛选条件 filter 必须是字典对象", code="invalid_filter")
    if "field" in filter_expr:
        field_name = str(filter_expr.get("field") or "").strip()
        if not field_name:
            raise GeometryEngineError("筛选条件缺少有效的 field 名称", code="invalid_filter")
        op = str(filter_expr.get("op") or "=").strip().lower()
        return [(field_name, op, filter_expr.get("value"))]
    clauses: list[tuple[str, str, Any]] = []
    for k, v in filter_expr.items():
        col = str(k).strip()
        if not col:
            raise GeometryEngineError("筛选字段名不能为空", code="invalid_filter")
        op = "in" if isinstance(v, (list, tuple, set)) else "="
        clauses.append((col, op, v))
    return clauses


def _match_filter(props: dict[str, Any], filter_expr: dict[str, Any]) -> bool:
    clauses = _normalize_filter_clauses(filter_expr)
    for field_name, op, target in clauses:
        actual = props.get(field_name)
        if op in ("=", "==", "eq"):
            matched = (
                str(actual).strip() == str(target).strip()
                if actual is not None and target is not None
                else actual == target
            )
        elif op == "in" and isinstance(target, (list, tuple, set)):
            tset = {str(x).strip() for x in target}
            matched = actual is not None and str(actual).strip() in tset
        elif op == "contains":
            matched = actual is not None and str(target) in str(actual)
        else:
            matched = False
        if not matched:
            return False
    return True


def _build_ogr_where(filter_expr: dict[str, Any], fields: Any) -> str | None:
    clauses = _normalize_filter_clauses(filter_expr)
    if not clauses:
        return None
    field_list = [str(f) for f in fields] if fields is not None else None
    sql_parts: list[str] = []
    for field_name, op, val in clauses:
        if field_list is not None and field_name not in field_list:
            raise GeometryEngineError(
                f"筛选属性字段不存在：{field_name}（可用字段：{', '.join(field_list[:20])}）",
                code="invalid_filter_field",
            )
        if op in ("=", "==", "eq") and isinstance(val, str) and "'" not in val and '"' not in field_name:
            sql_parts.append(f"\"{field_name}\" = '{val}'")
        else:
            return None
    return " AND ".join(sql_parts) if sql_parts else None


def _process_raw_records(
    records: list[tuple[int, Any, dict[str, Any]]],
    *,
    src_crs: CRS,
    source_name: str,
    layer_name: str,
    collection_meta: dict[str, Any],
) -> dict[str, Any]:
    epsg4326 = CRS.from_epsg(4326)
    need_reproj = not src_crs.equals(epsg4326)
    # Note: CRS84 and EPSG:4326 with always_xy=True are identical lon/lat WGS-84
    if need_reproj:
        try:
            if src_crs.to_epsg() == 4326:
                need_reproj = False
        except Exception:
            pass

    parsed_geoms: list[Any] = []
    valid_slots: list[int] = []
    errors: list[dict[str, Any]] = []

    for slot_idx, (fid, raw_geom, props) in enumerate(records):
        try:
            if isinstance(raw_geom, dict):
                _validate_raw_geojson_rings(raw_geom)
                g = shape(raw_geom)
            elif isinstance(raw_geom, shapely.Geometry):
                g = raw_geom
            elif isinstance(raw_geom, (bytes, bytearray, memoryview)):
                g = shapely.from_wkb(bytes(raw_geom))
            else:
                raise GeometryEngineError("要素几何为空或格式不支持", code="empty_geometry")
            if g is None or g.is_empty:
                raise GeometryEngineError("要素几何为空", code="empty_geometry")
            parsed_geoms.append(shapely.force_2d(g))
            valid_slots.append(slot_idx)
        except GeometryEngineError as exc:
            errors.append({
                "feature_index": fid,
                "code": exc.code,
                "message": str(exc),
                "properties": props,
            })

    if need_reproj and parsed_geoms:
        tr = Transformer.from_crs(src_crs, "EPSG:4326", always_xy=True)
        arr = np.array(parsed_geoms, dtype=object)
        reproj_arr = shapely.transform(arr, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
        parsed_geoms = list(reproj_arr)

    cleaned_items: list[dict[str, Any]] = []
    for geom_4326, slot_idx in zip(parsed_geoms, valid_slots):
        fid, _orig, props = records[slot_idx]
        try:
            cleaned = clean_parcel_geometry(geom_4326, already_wgs84=True)
            cleaned_items.append({
                "source_fid": str(props.get("_source_fid", fid)),
                "properties": {k: v for k, v in props.items() if not k.startswith("_")},
                "raw_properties": props,
                "cleaned": cleaned,
            })
        except GeometryEngineError as exc:
            errors.append({
                "feature_index": fid,
                "code": exc.code,
                "message": str(exc),
                "properties": props,
            })

    return {
        "source_name": source_name,
        "layer_name": layer_name,
        "source_crs": src_crs.to_string(),
        "reprojected": need_reproj,
        "collection_meta": collection_meta,
        "items": cleaned_items,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Vectorized STRtree overlap analysis & deduplicated union area
# ---------------------------------------------------------------------------

def detect_pairwise_overlaps(
    geoms: list[Polygon],
    labels: list[str] | None = None,
    *,
    min_report_m2: float = 0.01,
    block_threshold_m2: float = CONFIRMED_OVERLAP_BLOCK_M2,
) -> dict[str, Any]:
    """
    Fast STRtree-accelerated pairwise polygonal overlap detection with exact WGS-84 geodesic area.
    """
    n = len(geoms)
    if n < 2:
        return {"pairs": [], "total_overlap_m2": 0.0, "blocking_pairs_count": 0}

    arr = np.array(geoms, dtype=object)
    tree = shapely.STRtree(arr)
    idx_i, idx_j = tree.query(arr, predicate="intersects")
    mask = idx_i < idx_j
    idx_i = idx_i[mask]
    idx_j = idx_j[mask]
    if len(idx_i) == 0:
        return {"pairs": [], "total_overlap_m2": 0.0, "blocking_pairs_count": 0}

    intersections = shapely.intersection(arr[idx_i], arr[idx_j])
    pairs: list[dict[str, Any]] = []
    total_overlap_m2 = 0.0
    blocking_cnt = 0

    for a_idx, b_idx, ig in zip(idx_i.tolist(), idx_j.tolist(), intersections.tolist()):
        if ig is None or ig.is_empty:
            continue
        if ig.geom_type not in ("Polygon", "MultiPolygon", "GeometryCollection"):
            continue
        ov_m2, _ = compute_geodesic_area_perimeter(ig)
        if ov_m2 < min_report_m2:
            continue
        c = ig.centroid
        is_blocking = ov_m2 > block_threshold_m2
        if is_blocking:
            blocking_cnt += 1
        total_overlap_m2 += ov_m2
        pairs.append({
            "index_a": a_idx,
            "index_b": b_idx,
            "id_a": labels[a_idx] if labels else str(a_idx),
            "id_b": labels[b_idx] if labels else str(b_idx),
            "overlap_m2": round(ov_m2, 4),
            "overlap_mu": round(m2_to_mu(ov_m2), 6),
            "blocking": is_blocking,
            "centroid": [round(float(c.x), 7), round(float(c.y), 7)],
            "overlap_geojson": json.loads(shapely.to_geojson(ig)),
        })

    pairs.sort(key=lambda item: item["overlap_m2"], reverse=True)
    return {
        "pairs": pairs,
        "total_overlap_m2": round(total_overlap_m2, 4),
        "total_overlap_mu": round(m2_to_mu(total_overlap_m2), 6),
        "blocking_pairs_count": blocking_cnt,
    }


def compute_deduplicated_union_area_m2(geoms: list[Polygon]) -> float:
    if not geoms:
        return 0.0
    merged = shapely.unary_union(np.array(geoms, dtype=object))
    area_m2, _ = compute_geodesic_area_perimeter(merged)
    return area_m2


def check_datum_shift_sentinel(
    incoming_geoms: list[Polygon],
    reference_geoms: list[Polygon] | None = None,
    *,
    coord_source_declared: bool = False,
    precomputed_incoming_union: tuple[Any, float] | None = None,
) -> list[dict[str, Any]]:
    """
    Detect undeclared GCJ-02 (~300-600m) datum shift against reference WGS-84 survey polygons,
    or prompt for explicit source confirmation when no reference exists.
    """
    warnings: list[dict[str, Any]] = []
    if not incoming_geoms:
        return warnings

    if reference_geoms:
        ref_union = shapely.unary_union(np.array(reference_geoms, dtype=object))
        if precomputed_incoming_union is not None:
            inc_union, inc_m2 = precomputed_incoming_union
        else:
            inc_union = shapely.unary_union(np.array(incoming_geoms, dtype=object))
            inc_m2, _ = compute_geodesic_area_perimeter(inc_union)
        raw_inter_m2, _ = compute_geodesic_area_perimeter(shapely.intersection(inc_union, ref_union))

        if inc_m2 > 0:
            raw_cov = raw_inter_m2 / inc_m2
            # Impossible for shifted_cov - raw_cov >= 0.35 or raw_cov < 0.1 when raw_cov > 0.65
            if raw_cov > 0.65:
                return warnings

            shifted_union = shapely.transform(inc_union, _gcj02_to_wgs84_array)
            if not shifted_union.is_valid:
                shifted_union = shapely.make_valid(shifted_union)
            shifted_inter_m2, _ = compute_geodesic_area_perimeter(shapely.intersection(shifted_union, ref_union))
            shifted_cov = shifted_inter_m2 / inc_m2
            c_raw = inc_union.centroid
            c_shift = shifted_union.centroid
            _, _, shift_dist_m = WGS84_GEOD.inv(c_raw.x, c_raw.y, c_shift.x, c_shift.y)
            if shifted_cov - raw_cov >= 0.35 or (raw_cov < 0.1 and shifted_cov >= 0.25):
                warnings.append({
                    "code": "suspected_gcj02_datum_shift",
                    "message": (
                        f"检测到导入边界与基准 WGS-84 边界存在约 {shift_dist_m:.1f} m 系统性偏移，"
                        f"按 GCJ-02 逆偏后重合率由 {raw_cov * 100:.1f}% 升至 {shifted_cov * 100:.1f}%；"
                        "疑似将高德/火星坐标系数据未纠偏直接当作 WGS-84 导入！"
                    ),
                    "estimated_shift_m": round(float(shift_dist_m), 2),
                    "raw_overlap_ratio": round(raw_cov, 4),
                    "gcj_corrected_overlap_ratio": round(shifted_cov, 4),
                })
                return warnings
            # Also check direct centroid offset against matching-shape reference when counts/areas match closely
            ref_m2, _ = compute_geodesic_area_perimeter(ref_union)
            if raw_cov < 0.05 and abs(inc_m2 - ref_m2) / max(ref_m2, 1.0) < 0.05:
                c_ref = ref_union.centroid
                _, _, dist_ref_m = WGS84_GEOD.inv(c_raw.x, c_raw.y, c_ref.x, c_ref.y)
                if 200.0 <= dist_ref_m <= 900.0:
                    warnings.append({
                        "code": "suspected_gcj02_datum_shift",
                        "message": (
                            f"导入图斑与同面积基准边界整体偏移 {dist_ref_m:.1f} m（重合率仅 {raw_cov * 100:.1f}%），"
                            "强烈疑似 GCJ-02 / 坐标系偏移污染！"
                        ),
                        "estimated_shift_m": round(float(dist_ref_m), 2),
                    })
    elif not coord_source_declared:
        warnings.append({
            "code": "coord_source_unconfirmed",
            "message": "当前农场尚无实测基准边界，请确认该数据来源为真实 WGS-84 测量坐标而非互联网偏移底图手绘",
        })
    return warnings


# ---------------------------------------------------------------------------
# Backend GEOS topological split, merge, and single-sided overlap clipping
# ---------------------------------------------------------------------------

def split_polygon_by_line(
    parent_poly: Polygon,
    cut_line_coords: list[list[float] | tuple[float, float]],
) -> list[CleanedParcelGeometry]:
    """Split a Simple Polygon with a cut polyline using GEOS and verify area conservation."""
    if len(cut_line_coords) < 2:
        raise GeometryEngineError("拆分切线至少需要 2 个顶点", code="invalid_cut_line")
    line = LineString([(float(pt[0]), float(pt[1])) for pt in cut_line_coords])
    if not shapely.is_valid(line) or line.is_empty:
        raise GeometryEngineError("拆分切线拓扑无效", code="invalid_cut_line")

    parent_area_m2, _ = compute_geodesic_area_perimeter(parent_poly)
    result = shapely_split(parent_poly, line)
    parts = [g for g in result.geoms if g.geom_type == "Polygon" and not g.is_empty]
    if len(parts) < 2:
        raise GeometryEngineError("切线未完整贯穿目标田块边界，未能产生 2 个及以上子田块", code="split_no_effect")

    cleaned_children = [clean_parcel_geometry(part, already_wgs84=True) for part in parts]
    if any(ch.qa_flag == "sliver_quarantined" for ch in cleaned_children):
        raise GeometryEngineError("拆分产生了 <10 m² 的碎面子块，请调整切线位置", code="split_produced_sliver")

    sum_child_m2 = sum(ch.area_m2 for ch in cleaned_children)
    if abs(sum_child_m2 - parent_area_m2) / max(parent_area_m2, 1.0) > 0.002:
        raise GeometryEngineError("拆分前后总测地面积不守恒", code="split_area_drift")
    return cleaned_children


def merge_adjacent_polygons(
    polys: list[Polygon],
    *,
    snap_tolerance_deg: float = 1e-6,
) -> CleanedParcelGeometry:
    """Merge 2+ adjacent Simple Polygons into a single contiguous Simple Polygon."""
    if len(polys) < 2:
        raise GeometryEngineError("合并操作至少需要选择 2 块相邻田块", code="merge_requires_multiple")
    orig_sum_m2 = sum(compute_geodesic_area_perimeter(p)[0] for p in polys)
    merged = shapely.unary_union(np.array(polys, dtype=object))
    if merged.geom_type == "MultiPolygon" and snap_tolerance_deg > 0:
        # Micro-bridge tiny sub-decimeter digitization gaps without inflating outer boundary
        bridged = merged.buffer(snap_tolerance_deg, join_style="mitre").buffer(-snap_tolerance_deg, join_style="mitre")
        if bridged.geom_type == "Polygon" and not bridged.is_empty:
            merged = bridged

    if merged.geom_type != "Polygon":
        raise GeometryEngineError("所选田块互不相邻（合并结果为分离多块 MultiPolygon），禁止合并为单块田", code="merge_not_contiguous")

    cleaned = clean_parcel_geometry(merged, already_wgs84=True)
    if abs(cleaned.area_m2 - orig_sum_m2) / max(orig_sum_m2, 1.0) > 0.01:
        raise GeometryEngineError("合并前后面积变化异常超过 1%，请先检查原始田块是否存在大面积重叠或间隙", code="merge_area_drift")
    return cleaned


def clip_polygon_against_neighbors(
    target_poly: Polygon,
    neighbor_polys: list[Polygon],
) -> CleanedParcelGeometry:
    """
    Single-sided overlap resolution (ST_Difference):
    Clips ONLY target_poly against fixed neighbor_polys; neighbor_polys are NEVER modified.
    """
    if not neighbor_polys:
        return clean_parcel_geometry(target_poly, already_wgs84=True)
    neighbors_union = shapely.unary_union(np.array(neighbor_polys, dtype=object))
    diff = shapely.difference(target_poly, neighbors_union)
    if diff is None or diff.is_empty:
        raise GeometryEngineError("沿邻块裁剪后当前田块被完全消除", code="clip_empty_result")
    if diff.geom_type == "MultiPolygon":
        # Keep main polygon only if micro-slivers < 1 m² were shaved off; reject if truly cut into two large islands
        parts = sorted(diff.geoms, key=lambda g: compute_geodesic_area_perimeter(g)[0], reverse=True)
        secondary_m2 = sum(compute_geodesic_area_perimeter(p)[0] for p in parts[1:])
        if secondary_m2 > 1.0:
            raise GeometryEngineError(
                f"沿邻块裁剪会将当前田块切断为多块分离区域（次要块 {secondary_m2:.2f} m²），请手动调整顶点",
                code="clip_created_multipolygon",
            )
        diff = parts[0]
    return clean_parcel_geometry(diff, already_wgs84=True)
