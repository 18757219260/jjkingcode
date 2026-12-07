"""Owner-scoped SQLite R-Tree vector tile & feature-identify service for large vector datasets."""
from __future__ import annotations

from collections import Counter, OrderedDict
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import zipfile

from jjkingcode.common.media import MediaError
from .gis_constants import CRS_IMPORT_HINT, FAST_FILE_HASH_THRESHOLD, SHP_ALL_SUFFIXES
from .raster_worker import _gcj_to_wgs_np, _wgs_to_gcj_np
from .vector_tile_protocol import (
    VectorFieldInfo,
    VectorFieldLegendItem,
    VectorFieldStats,
    VectorFieldStatsItem,
    VectorPointInfo,
    VectorSearchItem,
    VectorSearchResult,
    VectorTileInfo,
)

MAX_TILED_VECTOR_BYTES = 256 * 1024 * 1024
MAX_TILED_VECTOR_FEATURES = 500_000
OUTLINE_MIN_ZOOM = 13
MAX_CACHED_INDEXES = 24
MAX_TILE_CACHE_BYTES = 128 * 1024 * 1024
_BATCH_SIZE = 5000
_MERCATOR_LAT_LIMIT = 85.05112877980659

_ALLOWED_VECTOR_SUFFIXES = frozenset({
    ".geojson", ".json", ".shp", ".shx", ".dbf", ".prj", ".cpg", ".kml", ".gpx", ".gpkg",
})
_PRIMARY_VECTOR_PRIORITY = (".shp", ".gpkg", ".geojson", ".kml", ".gpx", ".json")
_LABEL_FIELD_CANDIDATES = (
    "name", "Name", "NAME", "plot_name", "PLOT_NAME",
    "MC", "DKMC", "DKBM", "label", "TITLE", "title", "id", "ID",
)

CATEGORICAL_PALETTE = (
    "#2563eb", "#059669", "#d97706", "#7c3aed", "#db2777", "#0891b2",
    "#65a30d", "#ea580c", "#4f46e5", "#0d9488", "#e11d48", "#0284c7",
)
NUMERIC_RAMP = ("#bae6fd", "#60a5fa", "#2563eb", "#1d4ed8", "#1e3a8a")

_EMPTY_PNG_CACHE: bytes | None = None


def _empty_tile_png() -> bytes:
    global _EMPTY_PNG_CACHE
    if _EMPTY_PNG_CACHE is None:
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGBA", (256, 256), (0, 0, 0, 0)).save(buf, format="PNG", optimize=True)
        _EMPTY_PNG_CACHE = buf.getvalue()
    return _EMPTY_PNG_CACHE


def _parse_hex_rgb(color: str) -> tuple[int, int, int]:
    clean = (color or "").strip().lstrip("#")
    if len(clean) != 6:
        return (37, 99, 235)
    try:
        return (int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))
    except ValueError:
        return (37, 99, 235)


def _normalize_prop_value(val):
    if val is None:
        return None
    if hasattr(val, "item"):
        try:
            val = val.item()
        except Exception:
            pass
    if val is None:
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    if hasattr(val, "isoformat"):
        try:
            text = val.isoformat()
            return None if text == "NaT" else text
        except Exception:
            pass
    if isinstance(val, (str, int, float, bool)):
        return val
    return str(val)


def _tile_bounds_wgs84(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = float(1 << z)
    lon_left = x / n * 360.0 - 180.0
    lon_right = (x + 1) / n * 360.0 - 180.0
    lat_top = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    lat_bottom = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return lon_left, lat_bottom, lon_right, lat_top


def _lonlat_to_tile_px(lon_arr, lat_arr, *, z: int, x: int, y: int, datum: str):
    import numpy as np

    if datum == "gcj02":
        lon_arr, lat_arr = _wgs_to_gcj_np(lon_arr, lat_arr)
    n = float(1 << z)
    px = ((lon_arr + 180.0) / 360.0 * n - x) * 256.0
    clamped = np.clip(lat_arr, -_MERCATOR_LAT_LIMIT, _MERCATOR_LAT_LIMIT)
    sin_y = np.sin(np.radians(clamped))
    merc_y = 0.5 - np.log((1.0 + sin_y) / (1.0 - sin_y)) / (4.0 * math.pi)
    py = (merc_y * n - y) * 256.0
    return px, py


def _pick_feature_label(props: dict, fid: int) -> str:
    for key in _LABEL_FIELD_CANDIDATES:
        val = props.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()[:120]
    return f"要素 #{fid}"


def _resolve_vector_entry_in_dir(directory: Path) -> Path:
    files = [p for p in directory.rglob("*") if p.is_file()]
    if not files:
        raise MediaError("压缩包或目录中未找到有效矢量文件", code="invalid_vector", status=422)
    for ext in _PRIMARY_VECTOR_PRIORITY:
        matches = sorted(p for p in files if p.suffix.lower() == ext)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return matches[0]
    raise MediaError("未找到可识别的矢量主文件（.shp / .gpkg / .geojson / .kml / .gpx）", code="invalid_vector", status=422)


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    total_size = 0
    with zipfile.ZipFile(zip_path, "r") as archive:
        entries = archive.infolist()
        if len(entries) > 256 or sum(i.file_size for i in entries) > MAX_TILED_VECTOR_BYTES * 2:
            raise MediaError("矢量 ZIP 压缩包条目过多或解压体积超限", code="vector_too_large", status=413)
        for item in entries:
            name = item.filename
            path = PurePosixPath(name)
            parts = name.rstrip("/").split("/")
            mode = item.external_attr >> 16
            if (
                path.is_absolute()
                or PureWindowsPath(name).drive
                or "\\" in name
                or len(name) > 1024
                or len(parts) > 8
                or any(part in {"", ".", ".."} for part in parts)
                or (item.flag_bits & 1)
            ):
                raise MediaError("ZIP 包含非法路径、盘符或加密条目", code="invalid_vector", status=422)
            if stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}:
                raise MediaError("ZIP 不允许符号链接或特殊文件", code="invalid_vector", status=422)
            if item.is_dir():
                continue
            if path.suffix.lower() not in _ALLOWED_VECTOR_SUFFIXES:
                raise MediaError("ZIP 仅支持矢量数据文件，不接受脚本或嵌套压缩包", code="invalid_vector", status=422)
            target = (dest_dir / Path(*parts)).resolve()
            if dest_dir.resolve() not in target.parents:
                raise MediaError("ZIP 路径越界", code="invalid_vector", status=422)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as src, target.open("wb") as dst:
                while chunk := src.read(256 * 1024):
                    total_size += len(chunk)
                    if total_size > MAX_TILED_VECTOR_BYTES * 2:
                        raise MediaError("ZIP 实际解压内容超过安全上限", code="vector_too_large", status=413)
                    dst.write(chunk)
    return _resolve_vector_entry_in_dir(dest_dir)


class VectorTileService:
    """Thread-safe owner-scoped vector R-Tree cache and XYZ PNG renderer."""

    def __init__(self, *, max_indexes: int = MAX_CACHED_INDEXES, max_tile_bytes: int = MAX_TILE_CACHE_BYTES):
        self._temporary = tempfile.TemporaryDirectory(prefix="jjkingcode-vector-tile-cache-")
        self.root = Path(self._temporary.name)
        os.chmod(self.root, 0o700)
        self.max_indexes = max_indexes
        self.max_tile_bytes = max_tile_bytes
        self._lock = threading.RLock()
        self._indexes: OrderedDict[str, dict] = OrderedDict()
        self._tiles: OrderedDict[tuple[str, int, int, int, str, str, str], bytes] = OrderedDict()
        self._tile_bytes = 0

    def close(self):
        with self._lock:
            self._indexes.clear()
            self._tiles.clear()
            self._tile_bytes = 0
            try:
                self._temporary.cleanup()
            except Exception:
                pass

    def _evict_indexes_if_needed(self):
        while len(self._indexes) >= self.max_indexes:
            old_id, entry = self._indexes.popitem(last=False)
            shutil.rmtree(entry["work_dir"], ignore_errors=True)
            for k in [key for key in self._tiles if key[0] == old_id]:
                removed = self._tiles.pop(k, None)
                if removed is not None:
                    self._tile_bytes -= len(removed)

    def _get_index(self, uid: int | None, tile_id: str) -> dict:
        with self._lock:
            entry = self._indexes.get(tile_id)
            if entry is None:
                raise MediaError("矢量瓦片索引不存在或已过期，请重新打开文件", code="vector_tile_not_found", status=404)
            owner = entry["uid"]
            if owner is not None and uid is not None and owner != uid:
                raise MediaError("矢量瓦片索引不存在或无权访问", code="vector_tile_not_found", status=404)
            entry["last"] = time.monotonic()
            self._indexes.move_to_end(tile_id)
            return entry

    def _build_index(
        self,
        *,
        uid: int | None,
        tile_id: str,
        display_name: str,
        source_path: Path,
        work_dir: Path,
        fmt: str,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        import numpy as np
        import pyogrio
        import pyogrio.raw
        from pyproj import CRS, Transformer
        import shapely

        warnings: list[str] = []
        raw_layers = pyogrio.list_layers(source_path)
        layer_names = [str(name) for name, geom in raw_layers if geom is not None]
        if not layer_names:
            layer_names = [str(name) for name, _ in raw_layers]
        if not layer_names:
            raise MediaError("矢量数据集不包含可渲染图层", code="invalid_vector", status=422)

        selected_layer = layer
        if selected_layer is not None:
            if selected_layer not in layer_names:
                raise MediaError(f"图层 '{selected_layer}' 不存在", code="invalid_vector", status=400)
        elif source_path.suffix.lower() == ".gpx":
            selected_layer = layer_names[0]
            for cand in ("tracks", "routes", "waypoints"):
                if cand in layer_names:
                    _, fids, _, _ = pyogrio.raw.read(
                        source_path, layer=cand, columns=[], max_features=1,
                        read_geometry=False, return_fids=True,
                    )
                    if fids is not None and len(fids) > 0:
                        selected_layer = cand
                        break
        else:
            selected_layer = layer_names[0]
            if len(layer_names) > 1:
                warnings.append(f"数据集包含 {len(layer_names)} 个图层，当前显示「{selected_layer}」。")

        read_kwargs = {}
        if source_path.suffix.lower() == ".shp" and encoding:
            read_kwargs["encoding"] = encoding

        try:
            meta = pyogrio.read_info(source_path, layer=selected_layer, **read_kwargs)
        except TypeError:
            meta = pyogrio.read_info(source_path, layer=selected_layer)

        declared_crs_raw = meta.get("crs")
        src_crs: CRS | None = None
        if override_crs and crs:
            try:
                src_crs = CRS.from_user_input(crs)
            except Exception as exc:
                raise MediaError(f"指定的坐标系 '{crs}' 无法识别", code="invalid_crs", status=400) from exc
        elif declared_crs_raw:
            try:
                src_crs = CRS.from_user_input(declared_crs_raw)
            except Exception:
                src_crs = None
        if src_crs is None and crs:
            try:
                src_crs = CRS.from_user_input(crs)
            except Exception as exc:
                raise MediaError(f"指定的坐标系 '{crs}' 无法识别", code="invalid_crs", status=400) from exc
        if src_crs is None:
            if source_path.suffix.lower() in {".geojson", ".json", ".kml", ".gpx"}:
                src_crs = CRS.from_epsg(4326)
                warnings.append("源数据未声明 CRS，已按 WGS84 (EPSG:4326) 经纬度渲染。")
            else:
                raise MediaError(f"矢量文件缺少坐标系定义（.prj / CRS）。{CRS_IMPORT_HINT}", code="missing_crs", status=422)

        wgs84 = CRS.from_epsg(4326)
        transformer = None
        if src_crs != wgs84:
            transformer = Transformer.from_crs(src_crs, wgs84, always_xy=True)

        source_crs_label = None
        auth = src_crs.to_authority()
        source_crs_label = ":".join(auth) if auth else (src_crs.name or str(src_crs))

        raw_fields = [str(f) for f in (meta.get("fields") if meta.get("fields") is not None else [])][:64]
        db_path = work_dir / "index.sqlite3"
        conn = sqlite3.connect(str(db_path))
        feature_count = 0
        vertex_count = 0
        geom_types: Counter[str] = Counter()
        minx = math.inf
        miny = math.inf
        maxx = -math.inf
        maxy = -math.inf

        cat_counts: dict[str, Counter[str]] = {name: Counter() for name in raw_fields[:40]}
        cat_overflow: set[str] = set()
        num_samples: dict[str, list[float]] = {name: [] for name in raw_fields[:40]}
        total_nonnull: dict[str, int] = {name: 0 for name in raw_fields[:40]}
        numeric_count: dict[str, int] = {name: 0 for name in raw_fields[:40]}

        try:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute(
                "CREATE TABLE features ("
                "fid INTEGER PRIMARY KEY, "
                "minx REAL NOT NULL, miny REAL NOT NULL, maxx REAL NOT NULL, maxy REAL NOT NULL, "
                "geom_type TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', area_mu REAL, "
                "wkb BLOB NOT NULL, props_json TEXT NOT NULL)"
            )
            conn.execute("CREATE VIRTUAL TABLE features_rtree USING rtree(id, minx, maxx, miny, maxy)")

            offset = 0
            while True:
                if feature_count >= MAX_TILED_VECTOR_FEATURES:
                    warnings.append(f"要素数量超过 {MAX_TILED_VECTOR_FEATURES:,} 上限，已截取前段。")
                    break
                batch_limit = min(_BATCH_SIZE, MAX_TILED_VECTOR_FEATURES - feature_count)
                try:
                    _, _, wkbs, col_arrays = pyogrio.raw.read(
                        source_path,
                        layer=selected_layer,
                        columns=raw_fields,
                        skip_features=offset,
                        max_features=batch_limit,
                        read_geometry=True,
                        **read_kwargs,
                    )
                except TypeError:
                    _, _, wkbs, col_arrays = pyogrio.raw.read(
                        source_path,
                        layer=selected_layer,
                        columns=raw_fields,
                        skip_features=offset,
                        max_features=batch_limit,
                        read_geometry=True,
                    )
                except UnicodeDecodeError as exc:
                    raise MediaError(
                        f"属性表文字编码解码失败（可指定 GBK 编码重导）。{CRS_IMPORT_HINT}",
                        code="vector_encoding_error",
                        status=422,
                    ) from exc

                n_rows = len(wkbs)
                if n_rows == 0:
                    break

                feat_rows: list[tuple] = []
                rtree_rows: list[tuple] = []

                valid_indices: list[int] = []
                geoms: list[object] = []
                for i in range(n_rows):
                    raw_wkb = wkbs[i]
                    if raw_wkb is None:
                        continue
                    try:
                        geom = shapely.from_wkb(bytes(raw_wkb))
                    except Exception:
                        continue
                    if geom is None or geom.is_empty:
                        continue
                    geom = shapely.force_2d(geom)
                    valid_indices.append(i)
                    geoms.append(geom)

                if geoms:
                    geom_arr = np.array(geoms, dtype=object)
                    if transformer is not None:
                        def _reproj(coords):
                            tx, ty = transformer.transform(coords[:, 0], coords[:, 1])
                            return np.column_stack((tx, ty))
                        geom_arr = shapely.transform(geom_arr, _reproj)

                    bounds_arr = shapely.bounds(geom_arr)
                    wkb_arr = shapely.to_wkb(geom_arr)
                    coord_counts = shapely.get_num_coordinates(geom_arr)

                    for pos, orig_idx in enumerate(valid_indices):
                        gx0, gy0, gx1, gy1 = (float(v) for v in bounds_arr[pos])
                        if not all(math.isfinite(v) for v in (gx0, gy0, gx1, gy1)):
                            continue
                        if gx0 < -180.001 or gx1 > 180.001 or gy0 < -90.001 or gy1 > 90.001:
                            continue
                        gx0 = max(-180.0, gx0)
                        gx1 = min(180.0, gx1)
                        gy0 = max(-90.0, gy0)
                        gy1 = min(90.0, gy1)

                        props: dict = {}
                        for j, fname in enumerate(raw_fields):
                            val = _normalize_prop_value(col_arrays[j][orig_idx] if j < len(col_arrays) else None)
                            if val is None:
                                continue
                            props[fname] = val
                            if j < 40 and fname in total_nonnull:
                                total_nonnull[fname] += 1
                                if isinstance(val, (int, float)) and not isinstance(val, bool):
                                    numeric_count[fname] += 1
                                    if len(num_samples[fname]) < 10_000:
                                        num_samples[fname].append(float(val))
                                if fname not in cat_overflow:
                                    key_str = str(val).strip()
                                    if key_str:
                                        cat_counts[fname][key_str] += 1
                                        if len(cat_counts[fname]) > 12:
                                            cat_overflow.add(fname)

                        fid = feature_count + 1
                        feature_count = fid
                        vertex_count += int(coord_counts[pos])
                        gtype = str(geom_arr[pos].geom_type)
                        geom_types[gtype] += 1
                        minx = min(minx, gx0)
                        miny = min(miny, gy0)
                        maxx = max(maxx, gx1)
                        maxy = max(maxy, gy1)
                        feat_label = _pick_feature_label(props, fid)
                        feat_area_mu: float | None = None
                        if gtype in {"Polygon", "MultiPolygon"}:
                            mid_lat = (gy0 + gy1) * 0.5
                            feat_area_mu = round(
                                abs(float(geom_arr[pos].area))
                                * (111319.9 * math.cos(math.radians(mid_lat)))
                                * 111132.9
                                / (2000.0 / 3.0),
                                4,
                            )

                        feat_rows.append((
                            fid, gx0, gy0, gx1, gy1, gtype, feat_label, feat_area_mu, bytes(wkb_arr[pos]),
                            json.dumps(props, ensure_ascii=False, separators=(",", ":")),
                        ))
                        rtree_rows.append((fid, gx0, gx1, gy0, gy1))

                if feat_rows:
                    conn.executemany(
                        "INSERT INTO features(fid, minx, miny, maxx, maxy, geom_type, label, area_mu, wkb, props_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        feat_rows,
                    )
                    conn.executemany(
                        "INSERT INTO features_rtree(id, minx, maxx, miny, maxy) VALUES (?, ?, ?, ?, ?)",
                        rtree_rows,
                    )
                    conn.commit()

                offset += n_rows
                if n_rows < batch_limit:
                    break
        except MediaError:
            conn.close()
            raise
        except Exception as exc:
            conn.close()
            raise MediaError(f"无法建立矢量瓦片索引：{type(exc).__name__}: {exc}", code="invalid_vector", status=422) from exc
        finally:
            conn.close()

        if feature_count == 0 or not all(math.isfinite(v) for v in (minx, miny, maxx, maxy)):
            raise MediaError("矢量数据中没有有效 WGS84 范围内几何要素（请检查坐标系或内容）", code="invalid_vector", status=422)

        fields_info: list[dict] = []
        fields_lookup: dict[str, dict] = {}
        for fname in raw_fields[:40]:
            nn = total_nonnull.get(fname, 0)
            if nn == 0:
                continue
            nums = num_samples.get(fname, [])
            is_numeric = numeric_count.get(fname, 0) >= max(1, int(nn * 0.8)) and len(nums) >= 2
            cat_counter = cat_counts.get(fname, Counter())
            if fname not in cat_overflow and 1 <= len(cat_counter) <= 12 and not (is_numeric and len(cat_counter) > 6):
                ordered = cat_counter.most_common(12)
                legend = []
                cat_map = {}
                for idx, (label, cnt) in enumerate(ordered):
                    color = CATEGORICAL_PALETTE[idx % len(CATEGORICAL_PALETTE)]
                    legend.append({"label": label, "color": color, "count": cnt})
                    cat_map[label] = _parse_hex_rgb(color)
                finfo = {
                    "name": fname,
                    "kind": "categorical",
                    "distinct_count": len(ordered),
                    "legend": legend,
                }
                fields_info.append(finfo)
                fields_lookup[fname] = {"kind": "categorical", "map": cat_map}
            elif is_numeric:
                arr_v = np.array(nums, dtype=np.float64)
                vmin = float(arr_v.min())
                vmax = float(arr_v.max())
                if vmax > vmin:
                    qs = np.quantile(arr_v, [0.0, 0.2, 0.4, 0.6, 0.8, 1.0])
                    breaks = []
                    legend = []
                    for b_idx in range(len(NUMERIC_RAMP)):
                        lo = float(qs[b_idx])
                        hi = float(qs[b_idx + 1])
                        color = NUMERIC_RAMP[b_idx]
                        breaks.append((lo, hi, _parse_hex_rgb(color)))
                        legend.append({
                            "label": f"{lo:.4g} ~ {hi:.4g}",
                            "color": color,
                            "min_value": lo,
                            "max_value": hi,
                        })
                    finfo = {
                        "name": fname,
                        "kind": "numeric",
                        "distinct_count": len(cat_counter) if fname not in cat_overflow else 13,
                        "legend": legend,
                    }
                    fields_info.append(finfo)
                    fields_lookup[fname] = {"kind": "numeric", "breaks": breaks}
                    continue
                fields_info.append({"name": fname, "kind": "text", "distinct_count": len(cat_counter), "legend": []})
            else:
                fields_info.append({
                    "name": fname,
                    "kind": "text",
                    "distinct_count": len(cat_counter) if fname not in cat_overflow else 13,
                    "legend": [],
                })

        info = VectorTileInfo.model_validate({
            "tile_id": tile_id,
            "filename": display_name,
            "format": fmt,
            "source_crs": source_crs_label,
            "bounds_wgs84": [minx, miny, maxx, maxy],
            "feature_count": feature_count,
            "vertex_count": vertex_count,
            "geometry_types": [gt for gt, _ in geom_types.most_common(10)],
            "layers": layer_names,
            "selected_layer": selected_layer,
            "fields": fields_info,
            "outline_min_zoom": OUTLINE_MIN_ZOOM,
            "tile_url": f"/api/vector-tiles/{tile_id}/{{z}}/{{x}}/{{y}}.png",
            "point_url": f"/api/vector-tiles/{tile_id}/point",
            "warnings": warnings,
        }).model_dump(mode="json")

        return {
            "uid": uid,
            "tile_id": tile_id,
            "db_path": db_path,
            "work_dir": work_dir,
            "info": info,
            "fields_lookup": fields_lookup,
            "stats_cache": {},
            "last": time.monotonic(),
        }

    def _get_or_build(
        self,
        *,
        uid: int | None,
        identity_key: list,
        display_name: str,
        stage_fn,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        tile_id = hashlib.sha256(
            json.dumps(
                [uid, identity_key, layer, crs, bool(override_crs), encoding],
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()[:32]

        with self._lock:
            existing = self._indexes.get(tile_id)
            if existing is not None and existing["db_path"].is_file():
                existing["last"] = time.monotonic()
                self._indexes.move_to_end(tile_id)
                return existing["info"]

        work_dir = self.root / f"{tile_id}_{int(time.time() * 1000)}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            source_path, fmt = stage_fn(work_dir)
            entry = self._build_index(
                uid=uid,
                tile_id=tile_id,
                display_name=display_name,
                source_path=source_path,
                work_dir=work_dir,
                fmt=fmt,
                layer=layer,
                crs=crs,
                override_crs=override_crs,
                encoding=encoding,
            )
        except Exception:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise

        with self._lock:
            existing = self._indexes.get(tile_id)
            if existing is not None:
                shutil.rmtree(work_dir, ignore_errors=True)
                existing["last"] = time.monotonic()
                self._indexes.move_to_end(tile_id)
                return existing["info"]
            self._evict_indexes_if_needed()
            self._indexes[tile_id] = entry
            return entry["info"]

    def project_info(
        self,
        project_id: str,
        rel_path: str,
        *,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        from .project_files import ProjectFiles

        _, root = ProjectFiles._project_root(project_id)
        rel, target = ProjectFiles._safe_target(root, rel_path)
        if not target.is_file():
            raise MediaError("矢量文件不存在", code="file_not_found", status=404)
        st = target.stat()
        if st.st_size <= 0 or st.st_size > MAX_TILED_VECTOR_BYTES:
            raise MediaError("矢量文件为空或超过 256 MiB 安全限制", code="vector_too_large", status=413)
        suffix = target.suffix.lower()

        def stage(work_dir: Path) -> tuple[Path, str]:
            if suffix == ".zip":
                extracted = _safe_extract_zip(target, work_dir / "unzipped")
                return extracted, "zip"
            if suffix == ".shp":
                stem_cf = target.stem.casefold()
                parent_rel = str(Path(rel).parent) if "/" in rel else ""
                found_exts: set[str] = set()
                staged_shp: Path | None = None
                with os.scandir(target.parent) as it:
                    for item in it:
                        ext = Path(item.name).suffix.casefold()
                        if ext not in SHP_ALL_SUFFIXES or ext in found_exts:
                            continue
                        if Path(item.name).stem.casefold() != stem_cf:
                            continue
                        if item.is_symlink() or not item.is_file(follow_symlinks=False):
                            continue
                        cand_rel = f"{parent_rel}/{item.name}" if parent_rel else item.name
                        _, safe_p = ProjectFiles._safe_target(root, cand_rel)
                        dst = work_dir / f"{target.stem}{ext}"
                        shutil.copy2(safe_p, dst)
                        found_exts.add(ext)
                        if ext == ".shp":
                            staged_shp = dst
                missing = [req for req in (".shx", ".dbf") if req not in found_exts]
                if missing or staged_shp is None:
                    raise MediaError(
                        f"Shapefile 缺少同目录配套文件（{' / '.join(missing or ['.shp'])}），请打包为 .zip 或确保配套文件齐全。",
                        code="invalid_vector",
                        status=422,
                    )
                return staged_shp, "shp"
            if suffix not in _ALLOWED_VECTOR_SUFFIXES:
                raise MediaError("不支持的矢量文件格式", code="invalid_vector", status=415)
            dst = work_dir / target.name
            shutil.copy2(target, dst)
            return dst, suffix.lstrip(".")

        fp = ["project", project_id, rel, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
        return self._get_or_build(
            uid=None,
            identity_key=fp,
            display_name=target.name,
            stage_fn=stage,
            layer=layer,
            crs=crs,
            override_crs=override_crs,
            encoding=encoding,
        )

    def asset_info(
        self,
        uid: int,
        source_kind: str,
        asset_id: str,
        sha256: str,
        *,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        from .session_files import SessionFiles
        from .protocol import FileReference

        ref = FileReference(kind="artifact" if source_kind == "artifact" else "data", id=asset_id, sha256=sha256)
        service = SessionFiles()
        selected = service.references(uid, [ref], max_bytes=MAX_TILED_VECTOR_BYTES)
        _, expected = selected[0]
        filename = expected["filename"]
        return self._build_from_references(
            uid=uid,
            refs=[ref],
            display_name=filename,
            layer=layer,
            crs=crs,
            override_crs=override_crs,
            encoding=encoding,
        )

    def import_tiled_assets(
        self,
        uid: int,
        sources: list,
        *,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        from .session_files import SessionFiles

        service = SessionFiles()
        selected = service.references(uid, sources, max_bytes=MAX_TILED_VECTOR_BYTES)
        display_name = next(
            (meta["filename"] for _, meta in selected if Path(meta["filename"]).suffix.lower() in {".shp", ".gpkg", ".geojson", ".kml", ".gpx", ".zip", ".json"}),
            selected[0][1]["filename"],
        )
        return self._build_from_references(
            uid=uid,
            refs=[ref for ref, _ in selected],
            display_name=display_name,
            layer=layer,
            crs=crs,
            override_crs=override_crs,
            encoding=encoding,
        )

    def _build_from_references(
        self,
        *,
        uid: int,
        refs: list,
        display_name: str,
        layer: str | None,
        crs: str | None,
        override_crs: bool,
        encoding: str,
    ) -> dict:
        from .session_files import SessionFiles

        service = SessionFiles()
        identity = ["assets", [(r.kind, r.id, r.sha256) for r in refs]]

        def stage(work_dir: Path) -> tuple[Path, str]:
            staged_files: list[Path] = []
            for ref in refs:
                with service.open_reference(uid, ref) as (meta, src):
                    safe_name = Path(meta["filename"]).name
                    ext = Path(safe_name).suffix.lower()
                    if ext != ".zip" and ext not in _ALLOWED_VECTOR_SUFFIXES:
                        raise MediaError("仅支持 GeoJSON/KML/GPX/GPKG/SHP/ZIP 矢量数据集", code="invalid_vector", status=415)
                    dst = work_dir / safe_name
                    total = 0
                    with dst.open("wb") as out:
                        while chunk := src.read(512 * 1024):
                            total += len(chunk)
                            if total > MAX_TILED_VECTOR_BYTES:
                                raise MediaError("矢量原件超过 256 MiB 安全限制", code="vector_too_large", status=413)
                            out.write(chunk)
                    staged_files.append(dst)

            if len(staged_files) == 1 and staged_files[0].suffix.lower() == ".zip":
                extracted = _safe_extract_zip(staged_files[0], work_dir / "unzipped")
                return extracted, "zip"

            primary = _resolve_vector_entry_in_dir(work_dir)
            if primary.suffix.lower() == ".shp":
                stem_cf = primary.stem.casefold()
                existing_exts = {p.suffix.casefold() for p in staged_files if p.stem.casefold() == stem_cf}
                missing = [req for req in (".shx", ".dbf") if req not in existing_exts]
                if missing:
                    raise MediaError(
                        "Shapefile 缺少同名的 .shx / .dbf 配套文件，无法单独切片预览；请打包为 .zip 或在地图页同时多选 .shp/.shx/.dbf/.prj 上传。",
                        code="invalid_vector",
                        status=422,
                    )
            return primary, primary.suffix.lower().lstrip(".")

        return self._get_or_build(
            uid=uid,
            identity_key=identity,
            display_name=display_name,
            stage_fn=stage,
            layer=layer,
            crs=crs,
            override_crs=override_crs,
            encoding=encoding,
        )

    def info(self, uid: int, tile_id: str) -> dict:
        return self._get_index(uid, tile_id)["info"]

    @staticmethod
    def _parse_props(props_json: str) -> dict | None:
        try:
            loaded = json.loads(props_json)
            return loaded if isinstance(loaded, dict) else None
        except Exception:
            return None

    @classmethod
    def _matches_filter(
        cls,
        props: dict | None,
        filter_field: str | None,
        filter_value: str | None,
    ) -> bool:
        if not filter_field or filter_value is None:
            return True
        if props is None:
            return False
        raw = props.get(filter_field)
        if raw is None:
            return filter_value == "未分类"
        return str(raw).strip() == filter_value.strip()

    @staticmethod
    def _resolve_field_rgb(
        props: dict | None,
        style_field: str | None,
        fields_lookup: dict,
        default_rgb: tuple[int, int, int],
    ) -> tuple[int, int, int]:
        if not style_field or style_field not in fields_lookup:
            return default_rgb
        spec = fields_lookup[style_field]
        if props is None:
            return default_rgb
        val = props.get(style_field)
        if val is None:
            return (148, 163, 184)
        if spec["kind"] == "categorical":
            return spec["map"].get(str(val).strip(), (148, 163, 184))
        if spec["kind"] == "numeric":
            try:
                num = float(val)
            except (TypeError, ValueError):
                return (148, 163, 184)
            breaks = spec["breaks"]
            for idx, (lo, hi, rgb) in enumerate(breaks):
                if (idx == len(breaks) - 1 and num <= hi) or (lo <= num <= hi):
                    return rgb
            return breaks[-1][2] if num > breaks[-1][1] else breaks[0][2]
        return default_rgb

    def render_tile(
        self,
        uid: int | None,
        tile_id: str,
        z: int,
        x: int,
        y: int,
        *,
        color: str = "#2563eb",
        style_field: str | None = None,
        filter_field: str | None = None,
        filter_value: str | None = None,
        datum: str = "wgs84",
    ) -> bytes:
        import numpy as np
        from PIL import Image, ImageDraw
        import shapely

        if datum not in {"wgs84", "gcj02"}:
            raise MediaError("瓦片坐标系基准无效", code="invalid_vector_render", status=400)
        entry = self._get_index(uid, tile_id)
        active_filter = bool(filter_field and filter_value is not None and filter_value != "")
        cache_key = (
            tile_id, z, x, y, color, style_field or "",
            filter_field or "" if active_filter else "",
            filter_value or "" if active_filter else "",
            datum,
        )
        with self._lock:
            cached = self._tiles.get(cache_key)
            if cached is not None:
                self._tiles.move_to_end(cache_key)
                return cached

        lon_left, lat_bottom, lon_right, lat_top = _tile_bounds_wgs84(z, x, y)
        if datum == "gcj02":
            qx, qy = _gcj_to_wgs_np(np.array([lon_left, lon_right]), np.array([lat_bottom, lat_top]))
            q_minx, q_maxx = float(qx.min()) - 0.015, float(qx.max()) + 0.015
            q_miny, q_maxy = float(qy.min()) - 0.015, float(qy.max()) + 0.015
        else:
            pad_x = max(1e-6, (lon_right - lon_left) * 0.04)
            pad_y = max(1e-6, (lat_top - lat_bottom) * 0.04)
            q_minx, q_maxx = lon_left - pad_x, lon_right + pad_x
            q_miny, q_maxy = lat_bottom - pad_y, lat_top + pad_y

        row_limit = 120_000 if active_filter else 60_000
        conn = sqlite3.connect(f"file:{entry['db_path']}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT f.minx, f.miny, f.maxx, f.maxy, f.geom_type, f.wkb, f.props_json "
                "FROM features_rtree r JOIN features f ON f.fid = r.id "
                f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? LIMIT {row_limit}",
                (q_minx, q_maxx, q_miny, q_maxy),
            ).fetchall()
        finally:
            conn.close()

        if not rows:
            png = _empty_tile_png()
            self._save_tile(cache_key, png)
            return png

        default_rgb = _parse_hex_rgb(color)
        fields_lookup = entry["fields_lookup"]
        draw_outline = z >= OUTLINE_MIN_ZOOM
        fill_alpha = 155 if style_field else (95 if draw_outline else 145)
        deg_per_px = max(1e-9, (lon_right - lon_left) / 256.0)
        sim_tol = deg_per_px * 0.75

        img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")

        def _coords_to_px(coords_seq) -> list[tuple[float, float]]:
            arr = np.asarray(coords_seq, dtype=np.float64)
            px, py = _lonlat_to_tile_px(arr[:, 0], arr[:, 1], z=z, x=x, y=y, datum=datum)
            return list(zip(px.tolist(), py.tolist()))

        def _draw_polygon(poly, fill_rgba, outline_rgba):
            ext_pts = _coords_to_px(poly.exterior.coords)
            if len(ext_pts) < 3:
                return
            if not poly.interiors:
                draw.polygon(ext_pts, fill=fill_rgba, outline=outline_rgba if draw_outline else None)
                return
            mask = Image.new("L", (256, 256), 0)
            mdraw = ImageDraw.Draw(mask)
            mdraw.polygon(ext_pts, fill=fill_rgba[3])
            ring_paths: list[list[tuple[float, float]]] = []
            for interior in poly.interiors:
                r_pts = _coords_to_px(interior.coords)
                if len(r_pts) >= 3:
                    mdraw.polygon(r_pts, fill=0)
                    ring_paths.append(r_pts)
            solid = Image.new("RGBA", (256, 256), (*fill_rgba[:3], 255))
            solid.putalpha(mask)
            img.alpha_composite(solid)
            if draw_outline:
                draw.line([*ext_pts, ext_pts[0]], fill=outline_rgba, width=1)
                for r_pts in ring_paths:
                    draw.line([*r_pts, r_pts[0]], fill=outline_rgba, width=1)

        def _draw_line(line, stroke_rgba):
            pts = _coords_to_px(line.coords)
            if len(pts) >= 2:
                draw.line(pts, fill=stroke_rgba, width=2 if draw_outline else 1)

        def _draw_point(pt, fill_rgba, outline_rgba):
            px_arr, py_arr = _lonlat_to_tile_px(
                np.array([pt.x], dtype=np.float64),
                np.array([pt.y], dtype=np.float64),
                z=z, x=x, y=y, datum=datum,
            )
            cx, cy = float(px_arr[0]), float(py_arr[0])
            r = 4.0 if draw_outline else 2.5
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill_rgba, outline=outline_rgba if draw_outline else None)

        need_props = active_filter or (style_field is not None and style_field in fields_lookup)
        for f_minx, f_miny, f_maxx, f_maxy, _gtype, raw_wkb, props_json in rows:
            parsed_props = self._parse_props(props_json) if need_props else None
            if active_filter and not self._matches_filter(parsed_props, filter_field, filter_value):
                continue
            rgb = self._resolve_field_rgb(parsed_props, style_field, fields_lookup, default_rgb)
            fill_rgba = (*rgb, fill_alpha)
            outline_rgba = (15, 23, 42, 195) if style_field else (
                max(0, rgb[0] - 40), max(0, rgb[1] - 40), max(0, rgb[2] - 40), 215,
            )

            bbox_w_px = (f_maxx - f_minx) / deg_per_px
            bbox_h_px = (f_maxy - f_miny) / deg_per_px
            if bbox_w_px < 1.5 and bbox_h_px < 1.5:
                cx_arr, cy_arr = _lonlat_to_tile_px(
                    np.array([(f_minx + f_maxx) * 0.5], dtype=np.float64),
                    np.array([(f_miny + f_maxy) * 0.5], dtype=np.float64),
                    z=z, x=x, y=y, datum=datum,
                )
                cx, cy = float(cx_arr[0]), float(cy_arr[0])
                draw.rectangle([cx - 1.0, cy - 1.0, cx + 1.0, cy + 1.0], fill=fill_rgba)
                continue

            geom = shapely.from_wkb(raw_wkb)
            if sim_tol > 0 and geom.geom_type in {"Polygon", "MultiPolygon", "LineString", "MultiLineString"}:
                geom = geom.simplify(sim_tol, preserve_topology=False)
                if geom.is_empty:
                    continue

            stack = [geom]
            while stack:
                g = stack.pop()
                gt = g.geom_type
                if gt == "Polygon":
                    _draw_polygon(g, fill_rgba, outline_rgba)
                elif gt == "LineString":
                    _draw_line(g, (*rgb, 220))
                elif gt == "Point":
                    _draw_point(g, (*rgb, 220), outline_rgba)
                elif hasattr(g, "geoms"):
                    stack.extend(g.geoms)

        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=3)
        png = buf.getvalue()
        self._save_tile(cache_key, png)
        return png

    def _save_tile(self, key: tuple, data: bytes):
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

    def identify_point(
        self,
        uid: int | None,
        tile_id: str,
        longitude: float,
        latitude: float,
        *,
        zoom: int = 14,
        filter_field: str | None = None,
        filter_value: str | None = None,
    ) -> dict:
        from pyproj import Geod
        import shapely
        from shapely.geometry import Point

        entry = self._get_index(uid, tile_id)
        active_filter = bool(filter_field and filter_value is not None and filter_value != "")
        tol = max(1e-5, (360.0 / (256.0 * (1 << max(0, min(int(zoom), 22))))) * 6.0)
        row_limit = 1000 if active_filter else 200
        conn = sqlite3.connect(f"file:{entry['db_path']}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT f.fid, f.wkb, f.props_json FROM features_rtree r "
                "JOIN features f ON f.fid = r.id "
                f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? LIMIT {row_limit}",
                (longitude - tol, longitude + tol, latitude - tol, latitude + tol),
            ).fetchall()
        finally:
            conn.close()

        pt = Point(longitude, latitude)
        best_poly = None
        best_poly_area = math.inf
        best_other = None
        best_other_dist = tol + 1.0

        for fid, raw_wkb, props_json in rows:
            if active_filter:
                parsed_props = self._parse_props(props_json)
                if not self._matches_filter(parsed_props, filter_field, filter_value):
                    continue
            try:
                geom = shapely.from_wkb(raw_wkb)
            except Exception:
                continue
            gt = geom.geom_type
            if gt in {"Polygon", "MultiPolygon"}:
                if geom.contains(pt) or geom.touches(pt):
                    area = geom.area
                    if area < best_poly_area:
                        best_poly_area = area
                        best_poly = (fid, geom, props_json)
            else:
                dist = geom.distance(pt)
                if dist <= tol and dist < best_other_dist:
                    best_other_dist = dist
                    best_other = (fid, geom, props_json)

        hit = best_poly or best_other
        if hit is None:
            return VectorPointInfo(
                tile_id=tile_id,
                found=False,
                longitude=longitude,
                latitude=latitude,
            ).model_dump(mode="json")

        fid, geom, props_json = hit
        try:
            props = json.loads(props_json)
        except Exception:
            props = {}
        area_mu: float | None = None
        if geom.geom_type in {"Polygon", "MultiPolygon"}:
            geod = Geod(ellps="WGS84")
            area_m2, _ = geod.geometry_area_perimeter(geom)
            area_mu = round(abs(area_m2) / (2000.0 / 3.0), 2)

        return VectorPointInfo(
            tile_id=tile_id,
            found=True,
            longitude=longitude,
            latitude=latitude,
            fid=int(fid),
            label=_pick_feature_label(props, int(fid)),
            area_mu=area_mu,
            geometry=json.loads(shapely.to_geojson(geom)),
            properties=props,
        ).model_dump(mode="json")

    def field_stats(self, uid: int | None, tile_id: str, field: str) -> dict:
        entry = self._get_index(uid, tile_id)
        field_meta = next((f for f in entry["info"].get("fields", []) if f["name"] == field), None)
        if field_meta is None or field_meta.get("kind") != "categorical":
            raise MediaError("字段不存在或不支持分类统计", code="invalid_vector_field", status=400)

        with self._lock:
            cached = entry["stats_cache"].get(field)
            if cached is not None:
                return cached

        color_map = {item["label"]: item["color"] for item in field_meta.get("legend", [])}
        counts: Counter[str] = Counter()
        areas: dict[str, float] = {}
        total_features = 0
        total_area_mu = 0.0

        conn = sqlite3.connect(f"file:{entry['db_path']}?mode=ro", uri=True)
        try:
            cursor = conn.execute("SELECT area_mu, props_json FROM features")
            for area_mu, props_json in cursor:
                total_features += 1
                area_val = float(area_mu) if area_mu is not None else 0.0
                total_area_mu += area_val
                props = self._parse_props(props_json) or {}
                raw_val = props.get(field)
                key = str(raw_val).strip() if raw_val is not None and str(raw_val).strip() else "未分类"
                counts[key] += 1
                areas[key] = areas.get(key, 0.0) + area_val
        finally:
            conn.close()

        ordered = sorted(counts.keys(), key=lambda k: (areas.get(k, 0.0), counts[k]), reverse=True)
        items: list[VectorFieldStatsItem] = []
        for idx, label in enumerate(ordered[:24]):
            cnt = counts[label]
            area = round(areas.get(label, 0.0), 2)
            share = (areas.get(label, 0.0) / total_area_mu) if total_area_mu > 0 else ((cnt / total_features) if total_features > 0 else 0.0)
            color = color_map.get(label) or ("#94a3b8" if label == "未分类" else CATEGORICAL_PALETTE[idx % len(CATEGORICAL_PALETTE)])
            items.append(
                VectorFieldStatsItem(
                    label=label[:120],
                    count=cnt,
                    area_mu=area,
                    share=round(max(0.0, min(1.0, share)), 4),
                    color=color,
                )
            )

        stats = VectorFieldStats(
            tile_id=tile_id,
            field=field,
            total_features=total_features,
            total_area_mu=round(total_area_mu, 2),
            items=items,
        ).model_dump(mode="json")
        with self._lock:
            entry["stats_cache"][field] = stats
        return stats

    def search_features(
        self,
        uid: int | None,
        tile_id: str,
        query: str,
        *,
        field: str | None = None,
        limit: int = 20,
    ) -> dict:
        entry = self._get_index(uid, tile_id)
        q_clean = query.strip()
        if not q_clean:
            return VectorSearchResult(tile_id=tile_id, query=q_clean, items=[]).model_dump(mode="json")
        capped_limit = max(1, min(int(limit), 50))
        like_pat = f"%{q_clean}%"
        q_lower = q_clean.casefold()

        conn = sqlite3.connect(f"file:{entry['db_path']}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT fid, minx, miny, maxx, maxy, label, area_mu, props_json "
                "FROM features WHERE label LIKE ? OR props_json LIKE ? LIMIT 400",
                (like_pat, like_pat),
            ).fetchall()
        finally:
            conn.close()

        items: list[VectorSearchItem] = []
        for fid, minx, miny, maxx, maxy, label, area_mu, props_json in rows:
            props = self._parse_props(props_json) or {}
            if field:
                raw_target = props.get(field)
                matched = raw_target is not None and q_lower in str(raw_target).casefold()
            else:
                matched = q_lower in str(label).casefold() or any(
                    q_lower in str(v).casefold() for v in props.values() if v is not None
                )
            if not matched:
                continue
            items.append(
                VectorSearchItem(
                    fid=int(fid),
                    label=str(label) or _pick_feature_label(props, int(fid)),
                    area_mu=round(float(area_mu), 2) if area_mu is not None else None,
                    bounds_wgs84=[float(minx), float(miny), float(maxx), float(maxy)],
                    properties=props,
                )
            )
            if len(items) >= capped_limit:
                break

        return VectorSearchResult(tile_id=tile_id, query=q_clean, items=items).model_dump(mode="json")
