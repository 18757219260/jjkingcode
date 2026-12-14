"""只读预览、明确确认、原子保存；归属不明的记录单独暂存。"""
from __future__ import annotations

from contextlib import contextmanager
import copy
import datetime as dt
import hashlib
import json
import math
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .schema import BasicInfo, SeasonInfo, SourceReference, crop_identity, season_year
from .validation import (RecordError, bind_event_fields, calculated_view, event_path, events_from_record,
                         field_value, is_measurement, iter_fields, known_field, meaningful, merge_events,
                         normalize_events, optional_questions, path_parts, question_suppressed, record_with_events,
                         resolve_field_issues, validate_fact_model, validate_field_meta, validate_record,
                         validation_warnings, without_events)


PREVIEW_SECONDS = 24 * 3600
_DDL_VERSION = 5
_GEOJSON_TYPES = {"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon"}
_MAX_GEOJSON_VERTICES = 200_000
_MAX_GEOJSON_BYTES = 8 * 1024 * 1024
_EARTH_RADIUS_M = 6378137.0
_init_lock = threading.Lock()
_initialized_dbs: set[tuple[str, int, int, int]] = set()
_UNSET = object()

_EVENT_CONTENT_FIELD = {
    "fertilization": "fertilizer_name",
    "protection": "pesticide_name",
    "irrigation": "operation",
    "tillage": "operation",
    "observation": "observation",
    "phenology": "stage",
    "cost": "cost_category",
    "harvest": "harvest_method",
    "sale": "notes",
}

_EVENT_QUANTITY_FIELD = {
    "fertilization": "quantity",
    "irrigation": "water_quantity",
    "protection": "dosage",
    "harvest": "quantity",
    "cost": "amount",
    "sale": "reported_revenue",
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def record_payload(data):
    if not isinstance(data, dict):
        raise RecordError("data 必须是农事对象", code="invalid_payload")
    envelope = {"record", "events", "field_meta", "sources", "raw_inputs"}
    result = dict(data) if set(data) & envelope else {"record": data}
    if set(result) - envelope:
        raise RecordError("记录载荷包含未知字段", code="invalid_payload")
    result.setdefault("record", {})
    if not isinstance(result["record"], dict):
        raise RecordError("record 必须是对象", code="invalid_payload")
    for name in ("basic_info", "season_info", "metadata"):
        if name in result["record"] and not isinstance(result["record"][name], dict):
            raise RecordError(f"{name} 必须是对象", code="invalid_payload")
    for name in ("events", "sources", "raw_inputs"):
        if name in result and not isinstance(result[name], list):
            raise RecordError(f"{name} 必须是数组", code="invalid_events" if name == "events" else "invalid_payload")
    return result


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def _digest(preview):
    return hashlib.sha256(encode({key: value for key, value in preview.items() if key not in {"digest", "markdown"}}).encode()).hexdigest()


def _comparison_key(value):
    if isinstance(value, dict):
        return frozenset((key, _comparison_key(child)) for key, child in value.items())
    if isinstance(value, list):
        return tuple(map(_comparison_key, value))
    return value


def _area_mismatch_warning(plot_name: str, plot_area: float, reported_area: float) -> dict:
    return {
        "field": "basic_info.area_mu",
        "message": (
            f"本次记录面积（{reported_area:g} 亩）与已确认地块「{plot_name}」档案面积（{plot_area:g} 亩）不一致；"
            f"本稿暂沿用档案面积 {plot_area:g} 亩，如需更改地块面积请在地块管理中单独更新。"
        ),
    }


def _merge(old, new, conflicts=None, path=""):
    if isinstance(old, dict) and isinstance(new, dict):
        result = dict(old)
        for key, value in old.items():
            if new.get(key) is None:
                result[key] = copy.deepcopy(value)
        for key, value in new.items():
            if value is not None:
                result[key] = _merge(old.get(key), value, conflicts, f"{path}.{key}".strip("."))
        return result
    if isinstance(old, list) and isinstance(new, list):
        if path == "notes":
            old_keys = {_comparison_key(item) for item in old}
            new_keys = {_comparison_key(item) for item in new}
            if conflicts is not None and old and not old_keys.issubset(new_keys):
                conflicts.append({
                    "field": "notes",
                    "message": f"notes：原备注 {len(old)} 条 → 本次 {len(new)} 条，请核对。",
                })
            return copy.deepcopy(new)
        # Preserve repeats within the incoming batch; compare only against prior records.
        if not old or not new:
            return copy.deepcopy(old or new)
        existing = {_comparison_key(item) for item in old}
        additions = [item for item in new if _comparison_key(item) not in existing]
        return copy.deepcopy(old + additions)
    if conflicts is not None and not path.startswith("metadata.") and meaningful(old) and meaningful(new) and old != new:
        conflicts.append({"field": path, "message": f"{path}：原值 {old!r} → 本次 {new!r}，请核对。"})
    return copy.deepcopy(new if new is not None else old)


def _sources(rows):
    unique = {}
    for source in rows:
        try:
            value = SourceReference.model_validate(source).model_dump(mode="json", exclude_none=True)
        except ValueError as exc:
            raise RecordError("来源引用格式无效") from exc
        signature = encode({key: child for key, child in value.items() if key != "id"})
        value.setdefault("id", str(uuid.uuid5(uuid.NAMESPACE_URL, signature)))
        unique.setdefault(signature, value)
    return list(unique.values())


EVENT_CATEGORY_LABELS = {
    "fertilization": "施肥", "irrigation": "灌排", "protection": "植保", "observation": "巡田",
    "phenology": "生育期", "harvest": "收获", "tillage": "整地作业", "cost": "费用", "sale": "销售",
}

LABELS = {
    "basic_info": "地块", "plot_name": "管理分区", "field_location": "位置", "area_mu": "面积（亩）",
    "season_info": "作季", "season_label": "作季名称", "crop_type": "作物", "wheat_type": "小麦亚类", "crop_year": "收获年份", "season_role": "季别", "cropping_system": "种植制度", "variety_name": "品种",
    "tillage_info": "整地", "previous_crop": "前茬", "straw_management": "秸秆处理", "straw_quantity": "秸秆数量",
    "sowing_info": "建植", "planting_method": "种植方式", "nursery_method": "育秧方式", "nursery_sowing_date": "育秧落谷日期", "field_sowing_date": "大田直播日期", "transplanting_date": "移栽日期", "seed_quantity": "播种用量", "seed_quantity_scope": "播量面积范围", "sowing_depth_cm": "播深（cm）", "transplanting_depth_cm": "插秧深度（cm）", "row_spacing_cm": "行距（cm）", "plant_spacing_cm": "穴距（cm）", "plants_per_hill": "每穴株数", "hills_per_sqm": "穴数/平方米", "base_seedlings_wan_per_mu": "基本苗（万株/亩）",
    "water_management": "水浆", "irrigation_mode": "全季灌溉模式", "management_notes": "水浆管理描述",
    "fertilization": "施肥", "irrigation": "灌排", "protection": "植保", "phenology": "生育期", "harvest": "收获", "tillage": "整地作业", "cost": "费用", "sale": "销售",
    "date": "日期", "date_raw": "时间原述", "end_date": "结束日期", "growth_stage": "作业时生育期", "notes": "备注", "period": "施肥时期", "fertilizer_name": "肥料", "quantity": "数量", "application_method": "作业方式", "npk_ratio": "N-P₂O₅-K₂O配比", "operation": "操作", "method": "方式", "depth_cm": "深度（cm）", "water_depth_description": "灌排水深描述", "water_layer_after_cm": "操作后水层（cm）", "water_quantity": "灌排水量", "duration_days": "持续天数", "purpose": "防治用途", "target": "对象", "pesticide_name": "药剂", "dosage": "药剂用量", "spray_water_quantity": "配药水量", "leaf_age": "叶龄", "observation": "巡田记录", "issue_type": "问题类别", "stage": "生育阶段", "harvest_method": "收获方式", "harvested_area_mu": "本次收获面积（亩）", "moisture_content_pct": "含水量（%）", "category": "类别", "amount": "金额", "unit_price": "销售单价", "reported_revenue": "报告收入",
    "extensions": "扩展", "soil_info": "土壤", "texture": "土质", "soil_test_available": "是否测土", "organic_matter_g_per_kg": "有机质（g/kg）", "available_n_mg_per_kg": "碱解氮（mg/kg）", "available_p_mg_per_kg": "有效磷（mg/kg）", "available_k_mg_per_kg": "速效钾（mg/kg）", "ph": "pH", "bulk_density_g_per_cm3": "容重（g/cm³）", "data_source": "来源", "gis_ref": "地块空间资料", "weather_ref": "天气资料",
}


def _markdown(preview):
    def cell(value):
        if isinstance(value, bool):
            value = "是" if value else "否"
        return str(value if value is not None else "未记录").replace("|", "\\|").replace("\n", " ")

    def label(location):
        return " · ".join(f"第{part + 1}项" if isinstance(part, int) else LABELS.get(part, part) for part in location)

    def rows(value):
        hidden = {"metadata", "event_id", "source_ids", "plot_id", "season_id", "parent_season_id", "related_event_id"}
        for location, path, parent, key in iter_fields(value, skip=hidden):
            child, field_meta = parent[key], preview["field_meta"].get(path, {})
            if is_measurement(parent):
                continue
            if is_measurement(child):
                text = child.get("raw") or f"{child.get('value', '未知')} {child.get('unit') or '单位未知'}"
                if child.get("raw") and child.get("value") is not None:
                    approximate = "约" if field_meta.get("precision") == "approximate" else ""
                    text += f"；结构化候选：{approximate}{child['value']:g} {child.get('unit') or '单位未知'}"
                basis = {"per_mu": "每亩", "total": "总量", "unknown": "数量基准待补充"}[child.get("basis", "unknown")]
                text += "；" + basis
            elif isinstance(child, (dict, list)):
                continue
            elif ((location[0] == "sowing_info" and isinstance(key, str) and key.endswith("_date")) or key == "stage") and field_meta.get("raw") and field_meta["raw"] != child and not field_meta.get("issue"):
                pending = "标准阶段待确定" if key == "stage" else "标准日期待确定"
                text = f"{child}；原述：{field_meta['raw']}" if child else f"{field_meta['raw']}（{pending}）"
            elif meaningful(child):
                text = {"rice": "水稻", "wheat": "小麦", "winter": "冬小麦", "spring": "春小麦"}.get(child, child) if isinstance(child, str) else child
            else:
                continue
            yield f"| {cell(label(location))} | {cell(text)} |"

    mode = "保存到地块作季档案" if preview["save_mode"] == "assigned" else "保存为待归属记录，不写入任何猜测的地块作季"
    lines = ["### 农事记录核对（尚未保存）", f"本次保存方式：**{mode}**", "| 项目 | 内容 |", "|---|---|"]
    lines.extend(rows(without_events(preview["record"])))
    for event in events_from_record(preview["record"]):
        cat_label = EVENT_CATEGORY_LABELS.get(event['category'], LABELS.get(event['category'], event['category']))
        lines.append(f"| **{cell(cat_label)}** | {cell(event.get('date') or event.get('date_raw') or '日期未提供')} |")
        lines.extend(rows({key: value for key, value in event.items() if key != "category"}))
    calculations = preview["calculated"]
    for path, value in calculations["measurements"].items():
        basis = {"per_mu": "/亩", "total": "（总量）", "unknown": "（基准未知）"}[value["basis"]]
        approximate = "约" if value.get("precision") == "approximate" else ""
        lines.append(f"| 标准化计算 · {cell(path)} | {approximate}{value['value']:g} {cell(value['unit'])}{basis} |")
    for event_id, amounts in calculations["nutrients"].items():
        approximate = "约" if preview["field_meta"].get(event_path(event_id, "quantity"), {}).get("precision") == "approximate" else ""
        lines.append(f"| 施肥折纯计算 · {cell(event_id)} | " + cell("；".join(f"{key}={approximate}{value:g}" for key, value in amounts.items())) + " |")
    if preview["questions"]:
        lines.extend(["\n**可以补充（不回答也能保存当前事实）：**", *[f"- {row['message']}" for row in preview["questions"]]])
    if preview["warnings"]:
        lines.extend(["\n**请核对：**", *[f"- {row['message']}" for row in preview["warnings"]]])
    if preview["possible_duplicates"]:
        lines.append("\n**存在疑似重复事件，请确认确为另一次操作后再保存。**")
    lines.append(f"\n预览编号：`{preview['id']}`；明确确认后保存，未知项保持未知，可随后补充或纠错。")
    return "\n".join(lines)


def _spherical_ring_area_m2(ring) -> float:
    if len(ring) < 3:
        return 0.0
    total = 0.0
    n = len(ring)
    for i in range(n):
        p1 = ring[i]
        p2 = ring[(i + 1) % n]
        lon1 = math.radians(p1[0])
        lat1 = math.radians(p1[1])
        lon2 = math.radians(p2[0])
        lat2 = math.radians(p2[1])
        total += (lon2 - lon1) * (math.sin(lat1) + math.sin(lat2))
    return abs(total) * (_EARTH_RADIUS_M * _EARTH_RADIUS_M / 2.0)


def _polygon_area_m2(rings) -> float:
    if not rings:
        return 0.0
    area = _spherical_ring_area_m2(rings[0])
    for hole in rings[1:]:
        area -= _spherical_ring_area_m2(hole)
    return max(0.0, area)


def _validate_geojson_geometry(geometry) -> tuple[dict, dict]:
    if not isinstance(geometry, dict):
        raise RecordError("空间边界必须是 GeoJSON Geometry 对象", code="invalid_payload")
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if gtype not in _GEOJSON_TYPES or not isinstance(coords, list):
        raise RecordError("仅支持 Point/LineString/Polygon 及其 Multi GeoJSON 几何类型", code="invalid_payload")

    vertices: list[tuple[float, float]] = []

    def check_pos(pos):
        if not isinstance(pos, list) or len(pos) < 2:
            raise RecordError("GeoJSON 坐标点须为至少包含经纬度的数组", code="invalid_payload")
        lon, lat = pos[0], pos[1]
        if isinstance(lon, bool) or isinstance(lat, bool) or not isinstance(lon, (int, float)) or not isinstance(lat, (int, float)):
            raise RecordError("GeoJSON 坐标必须为数字", code="invalid_payload")
        lon_f, lat_f = float(lon), float(lat)
        if not (math.isfinite(lon_f) and math.isfinite(lat_f)) or abs(lon_f) > 180 or abs(lat_f) > 90:
            raise RecordError("GeoJSON 经纬度超出有效 WGS84 范围", code="invalid_payload")
        if len(vertices) >= _MAX_GEOJSON_VERTICES:
            raise RecordError(f"空间边界顶点数超过 {_MAX_GEOJSON_VERTICES} 上限", code="invalid_payload")
        vertices.append((lon_f, lat_f))
        return [lon_f, lat_f]

    def check_seq(seq, min_len):
        if not isinstance(seq, list) or len(seq) < min_len:
            raise RecordError("GeoJSON 坐标序列点数不足", code="invalid_payload")
        return [check_pos(item) for item in seq]

    def check_rings(rings):
        if not isinstance(rings, list) or not rings:
            raise RecordError("Polygon 至少需要一个闭合环", code="invalid_payload")
        return [check_seq(ring, 4) for ring in rings]

    if gtype == "Point":
        clean_coords = check_pos(coords)
    elif gtype == "MultiPoint":
        clean_coords = check_seq(coords, 1)
    elif gtype == "LineString":
        clean_coords = check_seq(coords, 2)
    elif gtype == "MultiLineString":
        if not coords:
            raise RecordError("MultiLineString 不能为空", code="invalid_payload")
        clean_coords = [check_seq(line, 2) for line in coords]
    elif gtype == "Polygon":
        clean_coords = check_rings(coords)
    else:  # MultiPolygon
        if not coords:
            raise RecordError("MultiPolygon 不能为空", code="invalid_payload")
        clean_coords = [check_rings(poly) for poly in coords]

    clean_geom = {"type": gtype, "coordinates": clean_coords}
    if len(encode(clean_geom).encode("utf-8")) > _MAX_GEOJSON_BYTES:
        raise RecordError(f"空间边界 JSON 体积过大（上限 {_MAX_GEOJSON_BYTES // (1024 * 1024)} MiB）", code="invalid_payload")

    lons = [p[0] for p in vertices]
    lats = [p[1] for p in vertices]
    centroid = [round((min(lons) + max(lons)) / 2.0, 6), round((min(lats) + max(lats)) / 2.0, 6)]
    bbox = [round(min(lons), 6), round(min(lats), 6), round(max(lons), 6), round(max(lats), 6)]

    area_m2 = 0.0
    if gtype == "Polygon":
        area_m2 = _polygon_area_m2(clean_coords)
    elif gtype == "MultiPolygon":
        area_m2 = sum(_polygon_area_m2(poly) for poly in clean_coords)
    area_mu = round(area_m2 / (2000.0 / 3.0), 2) if area_m2 > 0 else None

    meta = {
        "geometry_type": gtype,
        "centroid": centroid,
        "bbox": bbox,
        "computed_area_mu": area_mu,
        "vertex_count": len(vertices),
    }
    return clean_geom, meta


class _Connection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


class SQLiteStore:
    def __init__(self, base_dir=None):
        root = base_dir or os.environ.get("JJKINGCODE_AGRI_DIR")
        self.base_dir = Path(root).expanduser() if root else Path.home() / ".jjkingcode" / "agri"
        self.db_path = self.base_dir / "agri.sqlite3"
        self.attachments_dir = self.base_dir / "attachments"

    def _connect(self, *, readonly=False):
        target = self.db_path.resolve().as_uri() + "?mode=ro" if readonly else str(self.db_path)
        db = sqlite3.connect(target, uri=readonly, timeout=10, isolation_level=None, factory=_Connection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _initialize(self):
        self.base_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.base_dir.chmod(0o700)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS plots (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                    area_mu REAL, created_at TEXT NOT NULL, UNIQUE(user_id,name));
                CREATE TABLE IF NOT EXISTS seasons (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, plot_id TEXT NOT NULL,
                    label TEXT NOT NULL, crop_type TEXT, version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL, UNIQUE(user_id,plot_id,label), FOREIGN KEY(plot_id) REFERENCES plots(id));
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, draft_id TEXT NOT NULL UNIQUE,
                    plot_id TEXT NOT NULL, season_id TEXT NOT NULL, data TEXT NOT NULL,
                    events TEXT NOT NULL, sources TEXT NOT NULL, field_meta TEXT NOT NULL,
                    raw_inputs TEXT NOT NULL, created_at TEXT NOT NULL,
                    FOREIGN KEY(plot_id) REFERENCES plots(id), FOREIGN KEY(season_id) REFERENCES seasons(id));
                CREATE INDEX IF NOT EXISTS records_owner_plot ON records(user_id,plot_id,season_id);
                CREATE INDEX IF NOT EXISTS records_owner_plot_latest ON records(user_id,plot_id,season_id,created_at);
                CREATE INDEX IF NOT EXISTS records_owner_season_latest ON records(user_id,season_id,created_at);
                CREATE TABLE IF NOT EXISTS pending_records (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, draft_id TEXT NOT NULL UNIQUE,
                    plot_id TEXT, season_id TEXT, data TEXT NOT NULL, events TEXT NOT NULL,
                    sources TEXT NOT NULL, field_meta TEXT NOT NULL, raw_inputs TEXT NOT NULL,
                    created_at TEXT NOT NULL, resolved_by TEXT);
                CREATE INDEX IF NOT EXISTS pending_owner ON pending_records(user_id,resolved_by);
            """)
            existing_geom_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plot_geometries'"
            ).fetchone()
            if existing_geom_table is not None:
                cols = {row["name"] for row in db.execute("PRAGMA table_info(plot_geometries)").fetchall()}
                if "id" not in cols:
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        db.execute("ALTER TABLE plot_geometries RENAME TO _plot_geometries_v3")
                        db.executescript("""
                            CREATE TABLE plot_geometries (
                                id TEXT PRIMARY KEY,
                                plot_id TEXT NOT NULL,
                                user_id TEXT NOT NULL,
                                name TEXT NOT NULL,
                                geometry_geojson TEXT NOT NULL,
                                geometry_meta TEXT NOT NULL,
                                updated_at TEXT NOT NULL,
                                FOREIGN KEY(plot_id) REFERENCES plots(id) ON DELETE CASCADE
                            );
                        """)
                        legacy_rows = db.execute(
                            "SELECT g.plot_id, g.user_id, g.geometry_geojson, g.geometry_meta, g.updated_at, "
                            "p.name AS plot_name "
                            "FROM _plot_geometries_v3 g LEFT JOIN plots p ON p.id=g.plot_id AND p.user_id=g.user_id"
                        ).fetchall()
                        for lrow in legacy_rows:
                            gname = (lrow["plot_name"] or "").strip() or "地块边界 1"
                            db.execute(
                                "INSERT INTO plot_geometries(id,plot_id,user_id,name,geometry_geojson,geometry_meta,updated_at) "
                                "VALUES(?,?,?,?,?,?,?)",
                                (
                                    str(uuid.uuid4()),
                                    lrow["plot_id"],
                                    lrow["user_id"],
                                    gname,
                                    lrow["geometry_geojson"],
                                    lrow["geometry_meta"],
                                    lrow["updated_at"],
                                ),
                            )
                        db.execute("DROP TABLE _plot_geometries_v3")
                        db.commit()
                    except BaseException:
                        db.rollback()
                        raise
            db.executescript("""
                CREATE TABLE IF NOT EXISTS plot_geometries (
                    id TEXT PRIMARY KEY,
                    plot_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    geometry_geojson TEXT NOT NULL,
                    geometry_meta TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(plot_id) REFERENCES plots(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS plot_geometries_owner ON plot_geometries(user_id);
                CREATE INDEX IF NOT EXISTS plot_geometries_owner_plot ON plot_geometries(user_id, plot_id);
                CREATE TABLE IF NOT EXISTS commit_journal (
                    record_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    draft_id TEXT NOT NULL,
                    table_name TEXT NOT NULL,
                    plot_id TEXT,
                    season_id TEXT,
                    plot_name TEXT,
                    season_label TEXT,
                    crop_type TEXT,
                    created_plot INTEGER NOT NULL DEFAULT 0,
                    updated_plot_area INTEGER NOT NULL DEFAULT 0,
                    prev_plot_area_mu REAL,
                    created_season INTEGER NOT NULL DEFAULT 0,
                    prev_season_version INTEGER,
                    new_season_version INTEGER,
                    prev_season_crop_type TEXT,
                    promoted_pending_id TEXT,
                    created_at TEXT NOT NULL,
                    created_ts REAL NOT NULL,
                    reverted_at TEXT
                );
                CREATE INDEX IF NOT EXISTS commit_journal_session ON commit_journal(user_id, session_id, created_ts);
            """)
        self.db_path.chmod(0o600)

    def _ensure_initialized(self):
        resolved = str(self.db_path.resolve())
        with _init_lock:
            try:
                st = os.stat(self.db_path)
            except FileNotFoundError:
                st = None
            if st is not None and st.st_size > 0 and (resolved, st.st_dev, st.st_ino, _DDL_VERSION) in _initialized_dbs:
                return
            for entry in [item for item in _initialized_dbs if item[0] == resolved]:
                _initialized_dbs.discard(entry)
            self._initialize()
            st = os.stat(self.db_path)
            _initialized_dbs.add((resolved, st.st_dev, st.st_ino, _DDL_VERSION))

    @contextmanager
    def _read_tx(self):
        if not self.db_path.is_file():
            yield None, set()
            return
        with self._connect(readonly=True) as db:
            db.execute("BEGIN")
            try:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                yield db, tables
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def _record_row(row):
        result = dict(row)
        for key in ("data", "events", "sources", "field_meta", "raw_inputs"):
            result[key] = json.loads(result[key])
        result["context"] = result["data"].get("context", {})
        original = result["data"].get("record", {})
        if result["data"].get("schema_version") != 3:
            raise RecordError("记录格式不符合当前数据结构", code="invalid_record")
        result["record"] = copy.deepcopy(original)
        return result

    @staticmethod
    def _summarize_geometries(rows) -> dict:
        items = []
        area_values = []
        bboxes = []
        any_approx = False
        for entry in rows:
            meta = entry.get("meta") or {}
            comp = meta.get("computed_area_mu")
            if isinstance(comp, (int, float)) and comp > 0:
                area_values.append(float(comp))
            bbox = meta.get("bbox")
            if isinstance(bbox, list) and len(bbox) == 4:
                bboxes.append(bbox)
            if meta.get("approximate"):
                any_approx = True
            items.append({
                "id": entry["id"],
                "name": entry["name"],
                "computed_area_mu": comp,
                "centroid": meta.get("centroid"),
                "geometry_type": meta.get("geometry_type"),
                "approximate": bool(meta.get("approximate")),
                "source": meta.get("source"),
            })
        count = len(items)
        total_area = round(sum(area_values), 2) if area_values else None
        centroid = None
        if len(items) == 1:
            centroid = items[0].get("centroid")
        elif bboxes:
            min_lng = min(b[0] for b in bboxes)
            min_lat = min(b[1] for b in bboxes)
            max_lng = max(b[2] for b in bboxes)
            max_lat = max(b[3] for b in bboxes)
            centroid = [round((min_lng + max_lng) / 2.0, 6), round((min_lat + max_lat) / 2.0, 6)]
        elif items:
            centroid = items[0].get("centroid")
        return {
            "geometries": items,
            "geometry_count": count,
            "has_geometry": count > 0,
            "total_computed_area_mu": total_area,
            "computed_area_mu": total_area,
            "centroid": centroid,
            "geometry_approximate": any_approx if count > 0 else None,
        }

    @staticmethod
    def _read_context_rows(db, tables, user_id):
        if db is None or not {"plots", "seasons"} <= tables:
            return {"plots": [], "seasons": []}
        plots = db.execute("SELECT id,name,area_mu FROM plots WHERE user_id=? ORDER BY name", (str(user_id),)).fetchall()
        seasons = db.execute("SELECT id,plot_id,label,crop_type,version FROM seasons WHERE user_id=? ORDER BY label", (str(user_id),)).fetchall()
        plot_name_map = {row["id"]: row["name"] for row in plots}
        geom_by_plot: dict[str, list[dict]] = {}
        if "plot_geometries" in tables:
            cols = {row["name"] for row in db.execute("PRAGMA table_info(plot_geometries)").fetchall()}
            if "id" in cols and "name" in cols:
                grows = db.execute(
                    "SELECT id,plot_id,name,geometry_meta FROM plot_geometries WHERE user_id=? ORDER BY updated_at ASC, rowid ASC",
                    (str(user_id),),
                ).fetchall()
                for grow in grows:
                    try:
                        meta = json.loads(grow["geometry_meta"])
                    except (TypeError, ValueError):
                        meta = {}
                    geom_by_plot.setdefault(grow["plot_id"], []).append({
                        "id": grow["id"],
                        "name": grow["name"],
                        "meta": meta,
                    })
            else:
                for grow in db.execute("SELECT plot_id,geometry_meta FROM plot_geometries WHERE user_id=?", (str(user_id),)).fetchall():
                    try:
                        meta = json.loads(grow["geometry_meta"])
                    except (TypeError, ValueError):
                        meta = {}
                    geom_by_plot.setdefault(grow["plot_id"], []).append({
                        "id": grow["plot_id"],
                        "name": plot_name_map.get(grow["plot_id"], "地块边界 1"),
                        "meta": meta,
                    })
        latest_by_season: dict[str, int] = {}
        if "records" in tables and seasons:
            for rrow in db.execute(
                "SELECT season_id, data FROM ("
                "  SELECT season_id, data, "
                "         ROW_NUMBER() OVER (PARTITION BY season_id ORDER BY created_at DESC, rowid DESC) AS rn "
                "  FROM records WHERE user_id=?"
                ") WHERE rn = 1",
                (str(user_id),),
            ).fetchall():
                sid_val = rrow["season_id"]
                try:
                    rec_obj = (json.loads(rrow["data"]) or {}).get("record") or {}
                    latest_by_season[sid_val] = len(events_from_record(rec_obj))
                except (TypeError, ValueError):
                    latest_by_season[sid_val] = 0
        season_count_by_plot: dict[str, int] = {}
        event_count_by_plot: dict[str, int] = {}
        for srow in seasons:
            pid_val = srow["plot_id"]
            season_count_by_plot[pid_val] = season_count_by_plot.get(pid_val, 0) + 1
            event_count_by_plot[pid_val] = event_count_by_plot.get(pid_val, 0) + latest_by_season.get(srow["id"], 0)
        plot_rows = []
        for row in plots:
            item = dict(row)
            summary = SQLiteStore._summarize_geometries(geom_by_plot.get(item["id"], []))
            item.update(summary)
            item["season_count"] = season_count_by_plot.get(item["id"], 0)
            item["event_count"] = event_count_by_plot.get(item["id"], 0)
            plot_rows.append(item)
        rows = [dict(row) for row in seasons]
        for row in rows:
            row["crop_type"], subtype = crop_identity(row["crop_type"])
            if subtype:
                row["wheat_type"] = subtype
        return {"plots": plot_rows, "seasons": rows}

    def _find_record(self, db, tables, user_id, record_id, *, search_tables=("records", "pending_records")):
        if db is None:
            return None
        for table in search_tables:
            if table in tables:
                row = db.execute(f"SELECT * FROM {table} WHERE id=? AND user_id=?", (record_id, str(user_id))).fetchone()
                if row:
                    return self._record_row(row)
        return None

    def _read_latest_record(self, db, tables, user_id, plot_id, season_id):
        if db is None or "records" not in tables or not season_id:
            return None
        row = db.execute(
            "SELECT * FROM records WHERE user_id=? AND plot_id=? AND season_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",
            (str(user_id), plot_id, season_id),
        ).fetchone()
        return self._record_row(row) if row else None

    def context(self, user_id):
        with self._read_tx() as (db, tables):
            return self._read_context_rows(db, tables, user_id)

    def list_records(self, user_id, plot_id=None, season_id=None):
        rows = []
        with self._read_tx() as (db, tables):
            if db is None:
                return []
            for table in ("records", "pending_records"):
                if table not in tables:
                    continue
                query, args = f"SELECT * FROM {table} WHERE user_id=?", [str(user_id)]
                if table == "pending_records":
                    query += " AND resolved_by IS NULL"
                for key, value in (("plot_id", plot_id), ("season_id", season_id)):
                    if value:
                        query += f" AND {key}=?"
                        args.append(value)
                rows.extend(self._record_row(row) for row in db.execute(query + " ORDER BY created_at DESC,rowid DESC", args).fetchall())
        return sorted(rows, key=lambda row: row["created_at"], reverse=True)

    def get_record(self, user_id, record_id):
        with self._read_tx() as (db, tables):
            found = self._find_record(db, tables, user_id, record_id)
        if found is not None:
            return found
        raise RecordError("农事记录不存在或无权访问", code="record_not_found", status=404)

    @staticmethod
    def _resolve_context(state, context, plot_id, season_id, *, warnings: list[dict] | None = None):
        season = next((row for row in state["seasons"] if row["id"] == season_id), None) if season_id else None
        if season_id and season is None:
            raise RecordError("作季不存在或无权访问", code="context_conflict", status=409)
        if season and plot_id and season["plot_id"] != plot_id:
            raise RecordError("作季不属于所选地块", code="context_conflict", status=409)
        plot_id = plot_id or (season["plot_id"] if season else None)
        plot = next((row for row in state["plots"] if row["id"] == plot_id), None) if plot_id else next((row for row in state["plots"] if row["name"] == context.get("plot_name")), None)
        if plot_id and plot is None:
            raise RecordError("地块不存在或无权访问", code="context_conflict", status=409)
        if plot:
            if context.get("plot_name") and context["plot_name"] != plot["name"]:
                raise RecordError("地块名称与所选地块冲突", code="context_conflict", status=409)
            context["plot_name"] = plot["name"]
            old_area, area = plot["area_mu"], context.get("area_mu")
            if old_area is not None and area is not None and not math.isclose(old_area, area, rel_tol=1e-9):
                if warnings is not None:
                    warnings.append(_area_mismatch_warning(plot["name"], old_area, area))
                context["area_mu"] = old_area
            elif old_area is not None:
                context.setdefault("area_mu", old_area)
            if not season:
                season = next((row for row in state["seasons"] if row["plot_id"] == plot["id"] and row["label"] == context.get("season_label")), None)
        if season:
            for key, old_key in (("season_label", "label"), ("crop_type", "crop_type"), ("wheat_type", "wheat_type")):
                old, new = season.get(old_key), context.get(key)
                if old and new and old != new:
                    raise RecordError("作季信息与已有档案冲突", code="context_conflict", status=409)
                if old:
                    context.setdefault(key, old)
        return (plot["id"] if plot else None, season["id"] if season else None, season["version"] if season else 0)

    def _read_preview_snapshot(self, user_id, raw_record, incoming, meta, context,
                               plot_id, season_id, record_id, base_preview):
        basic = raw_record["basic_info"]
        season = raw_record["season_info"]
        pending = None
        pairs = (("plot_name", basic, "plot_name"), ("area_mu", basic, "area_mu"),
                 ("season_label", season, "season_label"), ("crop_type", season, "crop_type"), ("wheat_type", season, "wheat_type"))
        with self._read_tx() as (db, tables):
            if record_id:
                origin = self._find_record(db, tables, str(user_id), record_id)
                if origin is None:
                    raise RecordError("农事记录不存在或无权访问", code="record_not_found", status=404)
                if origin.get("resolved_by"):
                    raise RecordError("待归属记录已被处理，请读取最新版本", code="pending_conflict", status=409)
                if "resolved_by" not in origin:
                    if season_id and season_id != origin["season_id"]:
                        raise RecordError("所选记录与作季不符", code="context_conflict", status=409)
                    plot_id, season_id = origin["plot_id"], origin["season_id"]
                else:
                    pending = origin
                    for group, values in ((basic, origin["record"].get("basic_info", {})), (season, origin["record"].get("season_info", {}))):
                        for key, value in values.items():
                            if value is not None:
                                group.setdefault(key, value)
            for key, group, field in pairs:
                if context.get(key) is not None and group.get(field) is not None and context[key] != group[field]:
                    raise RecordError(f"上下文 {key} 与本次事实冲突", code="context_conflict", status=409)
                if group.get(field) is not None:
                    context.setdefault(key, group[field])
            for key in ("plot_name", "season_label"):
                if key in context and (not isinstance(context[key], str) or not context[key].strip()):
                    raise RecordError(f"{key} 必须是非空文本")
            if basic.get("plot_id") and plot_id and basic["plot_id"] != plot_id or season.get("season_id") and season_id and season["season_id"] != season_id:
                raise RecordError("记录与选择的地块作季标识冲突", code="context_conflict", status=409)
            context_warnings: list[dict] = []
            state = self._read_context_rows(db, tables, str(user_id))
            pid, sid, version = self._resolve_context(
                state, context, plot_id or basic.get("plot_id"), season_id or season.get("season_id"),
                warnings=context_warnings,
            )
            for key, group, field in pairs:
                if context.get(key) is not None:
                    if group.get(field) is None:
                        prefix = "basic_info" if group is basic else "season_info"
                        meta.setdefault(f"{prefix}.{field}", {"state": "known", "source": "context", "value": context[key], "raw": str(context[key])})
                    group[field] = context[key]
            if season.get("parent_season_id"):
                parent = next((row for row in state["seasons"] if row["id"] == season["parent_season_id"]), None)
                if not parent or not pid or parent["plot_id"] != pid:
                    raise RecordError("关联前季不存在或不属于本地块", code="context_conflict", status=409)
            latest_row = self._read_latest_record(db, tables, str(user_id), pid, sid) if sid else None
            base_pending_id = base_preview.get("pending_record_id") if base_preview is not None else None
            base_pending = self._find_record(db, tables, str(user_id), base_pending_id, search_tables=("pending_records",)) if (base_pending_id and pending is None) else None
        return pid, sid, version, pending, latest_row, base_pending, context_warnings

    @staticmethod
    def _validate_assignment_hint(hint, plots: list[dict]) -> dict | None:
        if hint is None:
            return None
        if not isinstance(hint, dict):
            raise RecordError("归属建议格式必须是对象", code="invalid_payload")
        unknown_keys = set(hint) - {"recommended_action", "candidate_plot_ids", "reason"}
        if unknown_keys:
            raise RecordError(f"归属建议包含未知字段：{', '.join(sorted(unknown_keys))}", code="invalid_payload")
        action = str(hint.get("recommended_action") or "unassigned").strip()
        if action not in {"use_existing", "create_new", "unassigned"}:
            raise RecordError("归属建议 recommended_action 必须是 use_existing / create_new / unassigned", code="invalid_payload")
        owned_ids = {p["id"] for p in plots}
        candidates: list[str] = []
        raw_candidates = hint.get("candidate_plot_ids")
        if raw_candidates is not None:
            if not isinstance(raw_candidates, list) or any(not isinstance(x, str) for x in raw_candidates):
                raise RecordError("candidate_plot_ids 必须是地块 ID 数组", code="invalid_payload")
            for cid in raw_candidates:
                clean = cid.strip()
                if clean and clean in owned_ids and clean not in candidates:
                    candidates.append(clean)
                    if len(candidates) >= 5:
                        break
        raw_reason = hint.get("reason")
        if raw_reason is not None and not isinstance(raw_reason, str):
            raise RecordError("归属建议 reason 必须是文本", code="invalid_payload")
        clean_reason = raw_reason.strip()[:300] if isinstance(raw_reason, str) and raw_reason.strip() else None
        return {
            "recommended_action": action,
            "candidate_plot_ids": candidates,
            "reason": clean_reason,
        }

    def preview(self, user_id, session_id, data, *, context=None, plot_id=None, season_id=None,
                record_id=None, base_preview=None, assignment_hint=None):
        if not user_id or not session_id or not isinstance(data, dict):
            raise RecordError("用户、会话及记录对象不能为空", code="invalid_identity")
        clean_hint = None
        if assignment_hint is not None:
            clean_hint = self._validate_assignment_hint(assignment_hint, self.context(str(user_id))["plots"])
        incoming = copy.deepcopy(record_payload(data))
        raw_record = incoming["record"]
        meta = validate_field_meta(raw_record.get("metadata", {}).get("field_meta", {}))
        meta.update(validate_field_meta(incoming.get("field_meta", {})))
        raw_record.setdefault("metadata", {})["field_meta"] = meta
        for key in ("record_id", "user_id", "version", "created_at", "updated_at", "assignment_state", "completeness"):
            raw_record["metadata"].pop(key, None)
        context = copy.deepcopy(context or {})
        if not isinstance(context, dict) or set(context) - {"plot_name", "season_label", "area_mu", "crop_type", "wheat_type"}:
            raise RecordError("地块/作季上下文包含未知字段")
        if context.get("crop_type"):
            context["crop_type"], subtype = crop_identity(context["crop_type"])
            if subtype:
                context.setdefault("wheat_type", subtype)
        basic = raw_record["basic_info"] = validate_fact_model(BasicInfo, raw_record.get("basic_info", {}), meta,
                                                               path="basic_info", tolerant=True)
        season = raw_record["season_info"] = validate_fact_model(SeasonInfo, raw_record.get("season_info", {}), meta,
                                                                 path="season_info", tolerant=True)
        if "area_mu" in context:
            checked_area = validate_fact_model(BasicInfo, {"area_mu": context["area_mu"]}, meta,
                                               path="basic_info", tolerant=True).get("area_mu")
            if checked_area is None:
                context.pop("area_mu")
            else:
                context["area_mu"] = checked_area
        reported_profile = {"basic_info": copy.deepcopy(basic), "season_info": copy.deepcopy(season)}
        pid, sid, version, pending, latest_row, base_pending, context_warnings = self._read_preview_snapshot(
            str(user_id), raw_record, incoming, meta, context, plot_id, season_id, record_id, base_preview
        )
        reference_year = season.get("crop_year") or season_year(context.get("season_label"))
        input_events = events_from_record(raw_record, meta)
        index_offset = len(input_events) if "events" in incoming else 0
        input_events.extend(incoming.get("events", []))
        input_record = validate_record(without_events(raw_record), exclude_unset=True, field_meta=meta, default_year=reference_year, tolerant=True)
        reported_profile.update({key: value for key, value in input_record.items()
                                 if key not in {"basic_info", "season_info", "metadata"}})
        explicit_notes_clear = (
            "notes" in input_record
            and input_record.get("notes") == []
            and bool(latest_row or pending or base_preview is not None)
        )
        if (not meaningful(input_record) and not explicit_notes_clear and not input_events and not incoming.get("raw_inputs")
                and not any(info.get("raw") or info.get("issue") for info in meta.values())):
            raise RecordError("没有可保存的农事信息", code="empty_confirmation")
        previous = [latest_row] if latest_row else []
        if pending:
            previous.append(pending)
        if base_preview is not None:
            if base_preview.get("digest") != _digest(base_preview) or base_preview.get("user_id") != str(user_id) or base_preview.get("session_id") != session_id:
                raise RecordError("前轮预览不属于当前会话", code="preview_not_found", status=404)
            old_context = base_preview.get("context", {})
            if any(context.get(key) != value for key, value in old_context.items() if value is not None) or base_preview.get("season_id") and (base_preview["season_id"] != sid or base_preview.get("base_version") != version):
                raise RecordError("前轮预览的作季已变化，请重新核对", code="preview_changed", status=409)
            previous.append({"record": base_preview["record"]})
            if base_pending is not None:
                pending = base_pending
        profile, old_events, inherited_meta = {}, {}, {}
        for row in previous:
            if row.get("resolved_by"):
                continue
            row_meta = validate_field_meta(row["record"].get("metadata", {}).get("field_meta", {}))
            row_events = events_from_record(row["record"], row_meta)
            try:
                inherited_meta.update(bind_event_fields(row_meta, row_events))
            except ValueError as exc:
                raise RecordError(str(exc)) from exc
            profile = _merge(profile, without_events(row["record"]))
            old_events.update((event["event_id"], event) for event in row_events)
        conflicts = []
        merged = _merge(profile, input_record, conflicts)
        normalized = normalize_events(input_events, meta,
                                      default_year=(merged.get("season_info") or {}).get("crop_year") or reference_year,
                                      crop_type=(merged.get("season_info") or {}).get("crop_type"),
                                      wheat_type=(merged.get("season_info") or {}).get("wheat_type"),
                                      index_offset=index_offset, inherited_meta=inherited_meta, tolerant=True)
        resolve_field_issues(reported_profile, meta)
        all_events, delta, duplicates = merge_events(list(old_events.values()), normalized)
        final = validate_record(record_with_events(merged, all_events), field_meta=meta, tolerant=True)
        all_events = events_from_record(final)
        event_index = {event["event_id"]: event for event in all_events}
        delta = [{**event_index[event["event_id"]], "intent": event["intent"]} for event in delta]
        holder = {**final, "events": event_index, "context": context}
        for path, info in meta.items():
            parts = path_parts(path)
            if parts[0] == ("field", "events") and parts[1][1] not in event_index:
                raise RecordError("字段状态引用的事件不存在", code="event_not_found")
            value = field_value(holder, path)
            if known_field(value):
                if info.get("issue"):
                    issue = info["issue"]
                    info.clear()
                    info.update(copy.deepcopy(inherited_meta.get(path, {})))
                    info["issue"] = issue
                info.update(state="known", value=copy.deepcopy(value))
                if info.get("source") in (None, "unknown"):
                    info["source"] = "farmer_reported"
                if isinstance(value, dict) and value.get("raw"):
                    info["raw"] = value["raw"]
            elif info.get("state", "known") == "known":
                info.update(state="unknown", value=None)
        if pid:
            final["basic_info"]["plot_id"] = pid
        if sid:
            final["season_info"]["season_id"] = sid
        missing, assignment_questions = [], []
        for key, path, message in (("plot_name", "basic_info.plot_name", "这次记录属于哪块地？暂不回答也可保存为待归属记录。"),
                                   ("crop_type", "season_info.crop_type", "这次记录的是水稻还是小麦？可稍后补充。"),
                                   ("season_label", "season_info.season_label", "这次属于哪一季？不明确时先单独保存，避免串季。")):
            if not context.get(key):
                question = {"field": f"context.{key}", "message": message, "required_for_archive": True}
                missing.append(question)
                if not question_suppressed(meta, path) and not question_suppressed(meta, f"context.{key}"):
                    assignment_questions.append(question)
        questions = [*assignment_questions, *optional_questions(delta, meta)][:2]
        warnings = [*context_warnings, *conflicts, *validation_warnings(meta)]
        for path, info in meta.items():
            if info.get("source") in {"context_year", "relative_date", "model_derived"} and info.get("value"):
                warning = {"field": path, "message": f"原述“{info.get('raw', '')}”依据已确认参照转换为 {info['value']}，请核对。"}
                if warning not in warnings:
                    warnings.append(warning)
        event_sources = [{"kind": "structured", "raw": encode(incoming["events"]), "processor": "event_input"}] if incoming.get("events") else []
        if incoming.get("field_meta"):
            event_sources.append({"kind": "structured", "raw": encode(incoming["field_meta"]), "processor": "field_meta_input"})
        raw_inputs = incoming.get("raw_inputs", [])
        if not isinstance(raw_inputs, list) or any(not isinstance(text, str) for text in raw_inputs):
            raise RecordError("原始输入必须为文本数组")
        raw_inputs = list(dict.fromkeys(raw_inputs))
        if sum(len(text) for text in raw_inputs) > 32 * 1024:
            raise RecordError("原始输入超过32K字符，请拆分记录", code="input_too_large", status=413)
        sources = _sources([*(profile.get("metadata") or {}).get("sources", []),
                            *raw_record["metadata"].get("sources", []), *incoming.get("sources", []), *event_sources,
                            *[{"kind": "text", "raw": text} for text in raw_inputs]])
        current_source_ids = [source["id"] for source in sources if source.get("processor") == "event_input" and any(source["raw"] == value["raw"] for value in event_sources)]
        for event in delta:
            event["source_ids"] = list(dict.fromkeys([*event.get("source_ids", []), *current_source_ids]))
            event_index[event["event_id"]]["source_ids"] = event["source_ids"]
        final = record_with_events(final, all_events)
        unknowns = [path for path, value in meta.items() if value.get("state") in {"unknown", "unrecorded", "not_implemented"}]
        mode = "unassigned" if missing else "assigned"
        final["metadata"].update(schema_version=3, assignment_state=mode,
                                  completeness="incomplete" if missing or questions or unknowns or any(info.get("issue") for info in meta.values()) or any(not event.get("date") for event in all_events) else "complete",
                                  field_meta=meta, sources=sources, version=version)
        snapshot = {"id": str(uuid.uuid4()), "user_id": str(user_id), "session_id": session_id,
                    "status": "preview", "can_save": True, "save_mode": mode, "created_at": _now(),
                    "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=PREVIEW_SECONDS)).isoformat(),
                    "plot_id": pid, "season_id": sid, "base_version": version,
                    "pending_record_id": pending["id"] if pending else None, "record": final,
                    "events": delta, "context": context, "field_meta": meta, "sources": sources,
                    "raw_inputs": raw_inputs, "warnings": warnings, "missing_fields": missing,
                    "questions": questions, "unknown_fields": unknowns,
                    "possible_duplicates": duplicates, "calculated": calculated_view(final)}
        if clean_hint is not None:
            snapshot["assignment_hint"] = clean_hint
        snapshot["digest"] = _digest(snapshot)
        snapshot["markdown"] = _markdown(snapshot)
        return snapshot

    def saved_draft(self, user_id, session_id, draft_id, digest=None):
        """Recover the original receipt even if the review process died after commit."""
        with self._read_tx() as (db, tables):
            for table in ("records", "pending_records"):
                if table not in tables:
                    continue
                row = db.execute(f"SELECT * FROM {table} WHERE user_id=? AND draft_id=?",
                                 (str(user_id), draft_id)).fetchone()
                if row is not None:
                    value = self._record_row(row)
                    if value["data"].get("session_id") == session_id and (
                            digest is None or value["data"].get("preview_digest") == digest):
                        return value
        return None

    def commit(self, user_id, session_id, preview, *, confirmed=False, acknowledge_warnings=False,
               allow_duplicate=False, attachment_guard=None):
        if confirmed is not True:
            raise RecordError("必须由用户明确确认后才能保存", code="confirmation_required")
        if not isinstance(preview, dict) or preview.get("digest") != _digest(preview):
            raise RecordError("预览内容已变化，请重新核对", code="preview_changed", status=409)
        if preview.get("user_id") != str(user_id) or preview.get("session_id") != session_id:
            raise RecordError("预览不属于当前用户或会话", code="preview_not_found", status=404)
        if dt.datetime.fromisoformat(preview["expires_at"]) <= dt.datetime.now(dt.timezone.utc):
            raise RecordError("预览已过期，请重新核对", code="preview_expired", status=409)
        record = validate_record(preview["record"])
        if preview["warnings"] and acknowledge_warnings is not True:
            raise RecordError("存在修改冲突或警告，请明确核对", code="warnings_unacknowledged")
        if preview["possible_duplicates"] and allow_duplicate is not True:
            raise RecordError("发现疑似重复事件，请确认是否为另一次操作", code="possible_duplicate", status=409)
        self._ensure_initialized()
        now, now_ts, rid = _now(), time.time(), str(uuid.uuid4())
        assigned = preview["save_mode"] == "assigned"
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for table in ("records", "pending_records"):
                saved = db.execute(f"SELECT * FROM {table} WHERE draft_id=? AND user_id=?", (preview["id"], str(user_id))).fetchone()
                if saved:
                    db.commit()
                    return self._record_row(saved)
            if attachment_guard is not None:
                attachment_guard(db, str(user_id), session_id, preview.get("attachment_versions", {}))
            pending_id = preview.get("pending_record_id")
            if pending_id:
                pending = db.execute("SELECT * FROM pending_records WHERE id=? AND user_id=?", (pending_id, str(user_id))).fetchone()
                if not pending or pending["resolved_by"]:
                    raise RecordError("待归属记录已被其他提交处理，请重新预览", code="pending_conflict", status=409)
            pid, sid = preview["plot_id"], preview["season_id"]
            created_plot = 0
            updated_plot_area = 0
            prev_plot_area_mu = None
            created_season = 0
            prev_season_version = None
            new_season_version = None
            prev_season_crop_type = None
            plot_name = (preview.get("context") or {}).get("plot_name")
            season_label = (preview.get("context") or {}).get("season_label")
            crop_type = record["season_info"].get("crop_type")
            if assigned:
                context = preview["context"]
                plot = db.execute("SELECT * FROM plots WHERE user_id=? AND name=?", (str(user_id), context["plot_name"])).fetchone()
                if pid and (not plot or plot["id"] != pid):
                    raise RecordError("地块信息已变化，请重新预览", code="context_conflict", status=409)
                area = record["basic_info"].get("area_mu")
                if plot and area is not None and plot["area_mu"] is not None and not math.isclose(area, plot["area_mu"], rel_tol=1e-9):
                    raise RecordError("地块面积已变化，请重新预览", code="context_conflict", status=409)
                pid = plot["id"] if plot else str(uuid.uuid4())
                season = db.execute("SELECT * FROM seasons WHERE user_id=? AND plot_id=? AND label=?", (str(user_id), pid, context["season_label"])).fetchone()
                if (season["version"] if season else 0) != preview["base_version"] or sid and (not season or season["id"] != sid):
                    raise RecordError("作季已更新，请重新预览", code="season_conflict", status=409)
                crop, subtype = record["season_info"].get("crop_type"), record["season_info"].get("wheat_type")
                if season:
                    old_crop, old_subtype = crop_identity(season["crop_type"])
                    if old_crop and crop and old_crop != crop or old_subtype and subtype and old_subtype != subtype:
                        raise RecordError("作季作物与既有档案冲突", code="season_conflict", status=409)
                sid = season["id"] if season else str(uuid.uuid4())
                created_plot = 1 if not plot else 0
                updated_plot_area = 1 if (plot and plot["area_mu"] is None and area is not None) else 0
                prev_plot_area_mu = None if not plot else plot["area_mu"]
                created_season = 1 if not season else 0
                prev_season_version = season["version"] if season else None
                new_season_version = (season["version"] + 1) if season else 1
                prev_season_crop_type = season["crop_type"] if season else None
                if not plot:
                    db.execute("INSERT INTO plots(id,user_id,name,area_mu,created_at) VALUES(?,?,?,?,?)", (pid, str(user_id), context["plot_name"], area, now))
                elif plot["area_mu"] is None and area is not None:
                    db.execute("UPDATE plots SET area_mu=? WHERE id=?", (area, pid))
                stored_crop = (
                    "winter_wheat" if subtype == "winter"
                    else "spring_wheat" if subtype == "spring"
                    else (crop if crop else (season["crop_type"] if season else None))
                )
                crop_type = stored_crop
                if not season:
                    db.execute("INSERT INTO seasons(id,user_id,plot_id,label,crop_type,version,created_at) VALUES(?,?,?,?,?,1,?)", (sid, str(user_id), pid, context["season_label"], stored_crop, now))
                else:
                    db.execute("UPDATE seasons SET version=version+1,crop_type=? WHERE id=?", (stored_crop, sid))
                record["basic_info"]["plot_id"], record["season_info"]["season_id"] = pid, sid
            record["metadata"].update(record_id=rid, user_id=str(user_id), created_at=now, updated_at=now,
                                       version=preview["base_version"] + 1 if assigned else 1)
            payload = {"schema_version": 3, "record": record, "context": preview["context"],
                       "session_id": session_id, "preview_digest": preview["digest"]}
            table = "records" if assigned else "pending_records"
            db.execute(f"INSERT INTO {table}(id,user_id,draft_id,plot_id,season_id,data,events,sources,field_meta,raw_inputs,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (rid, str(user_id), preview["id"], pid, sid, encode(payload), encode(preview["events"]), encode(preview["sources"]), encode(preview["field_meta"]), encode(preview["raw_inputs"]), now))
            if pending_id:
                db.execute("UPDATE pending_records SET resolved_by=? WHERE id=? AND user_id=?", (rid, pending_id, str(user_id)))
            db.execute(
                """INSERT OR IGNORE INTO commit_journal(
                    record_id,user_id,session_id,draft_id,table_name,plot_id,season_id,
                    plot_name,season_label,crop_type,created_plot,updated_plot_area,
                    prev_plot_area_mu,created_season,prev_season_version,new_season_version,
                    prev_season_crop_type,promoted_pending_id,created_at,created_ts,reverted_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)""",
                (
                    rid, str(user_id), session_id, preview["id"], table, pid, sid,
                    plot_name, season_label, crop_type, created_plot, updated_plot_area,
                    prev_plot_area_mu, created_season, prev_season_version, new_season_version,
                    prev_season_crop_type, pending_id, now, now_ts,
                ),
            )
            db.commit()
        return self.get_record(str(user_id), rid)

    def update_plot(self, user_id, plot_id, *, name=None, area_mu=_UNSET):
        """Directly update plot name and/or area_mu from the workbench UI."""
        uid = str(user_id)
        new_area = None
        has_area = area_mu is not _UNSET
        if has_area and area_mu not in (None, ""):
            try:
                new_area = BasicInfo.model_validate({"area_mu": area_mu}).area_mu
            except ValueError as exc:
                raise RecordError(f"地块面积无效：{exc}", code="invalid_payload") from exc
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise RecordError("地块名称不能为空", code="invalid_payload")
            name = name.strip()
        if name is None and not has_area:
            raise RecordError("请至少提供地块名称或面积", code="invalid_payload")

        self._ensure_initialized()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plot = db.execute("SELECT * FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
            if plot is None:
                raise RecordError("地块不存在或无权访问", code="plot_not_found", status=404)
            target_name = name if name is not None else plot["name"]
            target_area = new_area if has_area else plot["area_mu"]
            if target_name != plot["name"]:
                dup = db.execute(
                    "SELECT id FROM plots WHERE user_id=? AND name=? AND id!=?",
                    (uid, target_name, plot_id),
                ).fetchone()
                if dup is not None:
                    raise RecordError(f"地块「{target_name}」已存在", code="context_conflict", status=409)
            db.execute(
                "UPDATE plots SET name=?, area_mu=? WHERE id=? AND user_id=?",
                (target_name, target_area, plot_id, uid),
            )
            db.execute(
                "UPDATE seasons SET version=version+1 WHERE user_id=? AND plot_id=?",
                (uid, plot_id),
            )
            rows = db.execute(
                "SELECT id, data FROM records WHERE user_id=? AND plot_id=?",
                (uid, plot_id),
            ).fetchall()
            for row in rows:
                payload = json.loads(row["data"])
                ctx = payload.setdefault("context", {})
                ctx["plot_name"] = target_name
                if target_area is None:
                    ctx.pop("area_mu", None)
                else:
                    ctx["area_mu"] = target_area
                rec = payload.setdefault("record", {})
                basic = rec.setdefault("basic_info", {})
                basic["plot_name"] = target_name
                if target_area is None:
                    basic.pop("area_mu", None)
                else:
                    basic["area_mu"] = target_area
                db.execute("UPDATE records SET data=? WHERE id=? AND user_id=?", (encode(payload), row["id"], uid))
            db.commit()
        return {"id": plot_id, "name": target_name, "area_mu": target_area}

    @staticmethod
    def _sync_plot_records_meta(db, uid: str, plot_id: str, *, name: str, area_mu):
        rows = db.execute(
            "SELECT id, data FROM records WHERE user_id=? AND plot_id=?",
            (uid, plot_id),
        ).fetchall()
        for row in rows:
            payload = json.loads(row["data"])
            ctx = payload.setdefault("context", {})
            ctx["plot_name"] = name
            if area_mu is None:
                ctx.pop("area_mu", None)
            else:
                ctx["area_mu"] = area_mu
            rec = payload.setdefault("record", {})
            basic = rec.setdefault("basic_info", {})
            basic["plot_name"] = name
            if area_mu is None:
                basic.pop("area_mu", None)
            else:
                basic["area_mu"] = area_mu
            db.execute("UPDATE records SET data=? WHERE id=? AND user_id=?", (encode(payload), row["id"], uid))

    @staticmethod
    def _normalize_crop(crop_type, wheat_type=None) -> tuple[str | None, str | None, str | None]:
        if crop_type in (None, "") and wheat_type in (None, ""):
            return None, None, None
        raw_crop = None if crop_type in (None, "") else str(crop_type).strip()
        base_crop, base_subtype = crop_identity(raw_crop)
        sub = wheat_type if wheat_type not in (None, "") else base_subtype
        try:
            validated = SeasonInfo.model_validate({"crop_type": base_crop, "wheat_type": sub})
        except ValueError as exc:
            raise RecordError(f"作物类型无效：{exc}", code="invalid_payload") from exc
        stored = "winter_wheat" if validated.wheat_type == "winter" else "spring_wheat" if validated.wheat_type == "spring" else validated.crop_type
        return validated.crop_type, validated.wheat_type, stored

    def create_plot(
        self,
        user_id,
        *,
        name,
        area_mu=None,
        geometry=None,
        geometry_name=None,
        source="map_draw",
        approximate=False,
    ):
        """Create a management zone (plot) manually, optionally with an initial named GeoJSON boundary."""
        uid = str(user_id)
        if not isinstance(name, str) or not name.strip():
            raise RecordError("管理分区名称不能为空", code="invalid_payload")
        clean_name = name.strip()
        clean_area = None
        if area_mu not in (None, ""):
            try:
                clean_area = BasicInfo.model_validate({"area_mu": area_mu}).area_mu
            except ValueError as exc:
                raise RecordError(f"地块面积无效：{exc}", code="invalid_payload") from exc

        clean_geom = gmeta = clean_gname = gid = None
        if geometry is not None:
            clean_geom, stats = _validate_geojson_geometry(geometry)
            gmeta = {**stats, "source": str(source or "map_draw"), "approximate": bool(approximate)}
            clean_gname = geometry_name.strip() if isinstance(geometry_name, str) and geometry_name.strip() else clean_name
            gid = str(uuid.uuid4())
            if clean_area is None and stats.get("computed_area_mu") is not None:
                clean_area = stats["computed_area_mu"]

        self._ensure_initialized()
        now = _now()
        pid = str(uuid.uuid4())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT id FROM plots WHERE user_id=? AND name=?", (uid, clean_name)).fetchone():
                raise RecordError(f"管理分区「{clean_name}」已存在", code="context_conflict", status=409)
            db.execute(
                "INSERT INTO plots(id,user_id,name,area_mu,created_at) VALUES(?,?,?,?,?)",
                (pid, uid, clean_name, clean_area, now),
            )
            if clean_geom is not None and gmeta is not None and gid is not None and clean_gname is not None:
                db.execute(
                    "INSERT INTO plot_geometries(id,plot_id,user_id,name,geometry_geojson,geometry_meta,updated_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (gid, pid, uid, clean_gname, encode(clean_geom), encode(gmeta), now),
                )
            db.commit()
        entries = [{"id": gid, "name": clean_gname, "meta": gmeta}] if gid and clean_gname and gmeta else []
        summary = self._summarize_geometries(entries)
        return {
            "id": pid,
            "name": clean_name,
            "area_mu": clean_area,
            **summary,
        }

    def create_season(self, user_id, *, plot_id, label, crop_type=None, wheat_type=None):
        """Create a crop season under an owned plot directly from the workbench UI."""
        uid = str(user_id)
        if not isinstance(plot_id, str) or not plot_id.strip():
            raise RecordError("请选择所属地块", code="invalid_payload")
        if not isinstance(label, str) or not label.strip():
            raise RecordError("作季名称不能为空", code="invalid_payload")
        clean_label = label.strip()
        base_crop, base_subtype, stored_crop = self._normalize_crop(crop_type, wheat_type)

        self._ensure_initialized()
        now = _now()
        sid = str(uuid.uuid4())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT id FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone():
                raise RecordError("地块不存在或无权访问", code="plot_not_found", status=404)
            if db.execute("SELECT id FROM seasons WHERE user_id=? AND plot_id=? AND label=?", (uid, plot_id, clean_label)).fetchone():
                raise RecordError(f"该地块下已存在作季「{clean_label}」", code="season_conflict", status=409)
            db.execute(
                "INSERT INTO seasons(id,user_id,plot_id,label,crop_type,version,created_at) VALUES(?,?,?,?,?,1,?)",
                (sid, uid, plot_id, clean_label, stored_crop, now),
            )
            db.commit()
        result = {"id": sid, "plot_id": plot_id, "label": clean_label, "crop_type": base_crop, "version": 1}
        if base_subtype:
            result["wheat_type"] = base_subtype
        return result

    def update_season(self, user_id, season_id, *, label=None, crop_type=_UNSET, wheat_type=_UNSET):
        """Update season label and/or crop identity from the workbench UI."""
        uid = str(user_id)
        if label is not None:
            if not isinstance(label, str) or not label.strip():
                raise RecordError("作季名称不能为空", code="invalid_payload")
            label = label.strip()
        has_crop = crop_type is not _UNSET or wheat_type is not _UNSET
        if label is None and not has_crop:
            raise RecordError("请至少提供作季名称或作物类型", code="invalid_payload")

        self._ensure_initialized()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            season = db.execute("SELECT * FROM seasons WHERE id=? AND user_id=?", (season_id, uid)).fetchone()
            if season is None:
                raise RecordError("作季不存在或无权访问", code="season_not_found", status=404)
            target_label = label if label is not None else season["label"]
            if target_label != season["label"]:
                dup = db.execute(
                    "SELECT id FROM seasons WHERE user_id=? AND plot_id=? AND label=? AND id!=?",
                    (uid, season["plot_id"], target_label, season_id),
                ).fetchone()
                if dup is not None:
                    raise RecordError(f"该地块下已存在作季「{target_label}」", code="season_conflict", status=409)

            old_crop, old_subtype = crop_identity(season["crop_type"])
            if has_crop:
                next_crop = old_crop if crop_type is _UNSET else crop_type
                next_sub = old_subtype if wheat_type is _UNSET else wheat_type
                base_crop, base_subtype, stored_crop = self._normalize_crop(next_crop, next_sub)
            else:
                base_crop, base_subtype, stored_crop = old_crop, old_subtype, season["crop_type"]

            new_version = int(season["version"]) + 1
            db.execute(
                "UPDATE seasons SET label=?, crop_type=?, version=? WHERE id=? AND user_id=?",
                (target_label, stored_crop, new_version, season_id, uid),
            )
            rows = db.execute(
                "SELECT id, data FROM records WHERE user_id=? AND season_id=?",
                (uid, season_id),
            ).fetchall()
            for row in rows:
                payload = json.loads(row["data"])
                ctx = payload.setdefault("context", {})
                ctx["season_label"] = target_label
                if base_crop is None:
                    ctx.pop("crop_type", None)
                else:
                    ctx["crop_type"] = base_crop
                if base_subtype is None:
                    ctx.pop("wheat_type", None)
                else:
                    ctx["wheat_type"] = base_subtype
                rec = payload.setdefault("record", {})
                sinfo = rec.setdefault("season_info", {})
                sinfo["season_label"] = target_label
                if base_crop is None:
                    sinfo.pop("crop_type", None)
                else:
                    sinfo["crop_type"] = base_crop
                if base_subtype is None:
                    sinfo.pop("wheat_type", None)
                else:
                    sinfo["wheat_type"] = base_subtype
                db.execute("UPDATE records SET data=? WHERE id=? AND user_id=?", (encode(payload), row["id"], uid))
            db.commit()
        result = {
            "id": season_id,
            "plot_id": season["plot_id"],
            "label": target_label,
            "crop_type": base_crop,
            "version": new_version,
        }
        if base_subtype:
            result["wheat_type"] = base_subtype
        return result

    def delete_season(self, user_id, season_id):
        """Delete an owned season and any committed records bound to it."""
        uid = str(user_id)
        if not isinstance(season_id, str) or not season_id.strip():
            raise RecordError("作季不存在或无权访问", code="season_not_found", status=404)

        self._ensure_initialized()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            season = db.execute("SELECT id, plot_id, label FROM seasons WHERE id=? AND user_id=?", (season_id, uid)).fetchone()
            if season is None:
                raise RecordError("作季不存在或无权访问", code="season_not_found", status=404)
            record_ids = [
                row["id"]
                for row in db.execute("SELECT id FROM records WHERE user_id=? AND season_id=?", (uid, season_id)).fetchall()
            ]
            if record_ids:
                placeholders = ",".join("?" for _ in record_ids)
                db.execute(
                    f"UPDATE pending_records SET resolved_by=NULL WHERE user_id=? AND resolved_by IN ({placeholders})",
                    (uid, *record_ids),
                )
                db.execute("DELETE FROM records WHERE user_id=? AND season_id=?", (uid, season_id))
            db.execute("UPDATE pending_records SET season_id=NULL WHERE user_id=? AND season_id=?", (uid, season_id))
            db.execute("DELETE FROM seasons WHERE id=? AND user_id=?", (season_id, uid))
            db.commit()
        return {
            "id": season_id,
            "plot_id": season["plot_id"],
            "label": season["label"],
            "deleted": True,
            "deleted_records": len(record_ids),
        }

    def _load_plot_geometries_summary(self, db, uid: str, plot_id: str) -> dict:
        rows = db.execute(
            "SELECT id,name,geometry_meta FROM plot_geometries WHERE plot_id=? AND user_id=? ORDER BY updated_at ASC, rowid ASC",
            (plot_id, uid),
        ).fetchall()
        parsed = []
        for row in rows:
            try:
                meta = json.loads(row["geometry_meta"])
            except (TypeError, ValueError):
                meta = {}
            parsed.append({"id": row["id"], "name": row["name"], "meta": meta})
        return self._summarize_geometries(parsed)

    def add_plot_geometries(
        self,
        user_id,
        plot_id,
        *,
        items,
        apply_area_mu=False,
        fill_empty_area=False,
    ):
        """Append one or multiple named GeoJSON boundaries to an existing management zone."""
        uid = str(user_id)
        if not isinstance(items, list) or not items:
            raise RecordError("请至少提供 1 个待绑定的空间边界", code="invalid_payload")
        if len(items) > 200:
            raise RecordError("单次最多批量绑定 200 块地块边界", code="invalid_payload")
        validated_items = []
        for entry in items:
            if not isinstance(entry, dict) or "geometry" not in entry:
                raise RecordError("每个边界项必须包含 geometry 对象", code="invalid_payload")
            clean_geom, stats = _validate_geojson_geometry(entry["geometry"])
            gmeta = {
                **stats,
                "source": str(entry.get("source") or "map_draw"),
                "approximate": bool(entry.get("approximate", False)),
            }
            raw_name = entry.get("name")
            if raw_name is not None and not isinstance(raw_name, str):
                raise RecordError("地块边界名称必须是文本", code="invalid_payload")
            validated_items.append((raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None, clean_geom, gmeta))

        self._ensure_initialized()
        now = _now()
        added = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plot = db.execute("SELECT * FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
            if plot is None:
                raise RecordError("管理分区不存在或无权访问", code="plot_not_found", status=404)
            existing_count = db.execute(
                "SELECT COUNT(*) AS cnt FROM plot_geometries WHERE plot_id=? AND user_id=?",
                (plot_id, uid),
            ).fetchone()["cnt"]
            for idx, (opt_name, clean_geom, gmeta) in enumerate(validated_items):
                seq = existing_count + idx + 1
                clean_name = opt_name or (plot["name"] if seq == 1 else f"{plot['name']}-{seq}")
                gid = str(uuid.uuid4())
                db.execute(
                    "INSERT INTO plot_geometries(id,plot_id,user_id,name,geometry_geojson,geometry_meta,updated_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (gid, plot_id, uid, clean_name, encode(clean_geom), encode(gmeta), now),
                )
                added.append({"id": gid, "name": clean_name, "geometry": clean_geom, "meta": gmeta})
            summary = self._load_plot_geometries_summary(db, uid, plot_id)
            target_area = plot["area_mu"]
            total_mu = summary.get("total_computed_area_mu")
            if total_mu is not None and total_mu > 0 and (apply_area_mu or (fill_empty_area and target_area is None)):
                target_area = total_mu
                db.execute("UPDATE plots SET area_mu=? WHERE id=? AND user_id=?", (target_area, plot_id, uid))
                db.execute("UPDATE seasons SET version=version+1 WHERE user_id=? AND plot_id=?", (uid, plot_id))
                self._sync_plot_records_meta(db, uid, plot_id, name=plot["name"], area_mu=target_area)
            db.commit()
        return {
            "plot_id": plot_id,
            "plot_name": plot["name"],
            "area_mu": target_area,
            "added": added,
            **summary,
        }

    def add_plot_geometry(
        self,
        user_id,
        plot_id,
        *,
        geometry,
        name=None,
        source="map_draw",
        approximate=False,
        apply_area_mu=False,
        fill_empty_area=False,
    ):
        """Append a single named GeoJSON boundary to an existing management zone."""
        result = self.add_plot_geometries(
            user_id,
            plot_id,
            items=[{"geometry": geometry, "name": name, "source": source, "approximate": approximate}],
            apply_area_mu=apply_area_mu,
            fill_empty_area=fill_empty_area,
        )
        created = result["added"][0]
        return {
            "id": created["id"],
            "plot_id": plot_id,
            "plot_name": result["plot_name"],
            "name": created["name"],
            "area_mu": result["area_mu"],
            "total_computed_area_mu": result["total_computed_area_mu"],
            "geometry_count": result["geometry_count"],
            "geometry": created["geometry"],
            "meta": created["meta"],
        }

    def update_plot_geometry(
        self,
        user_id,
        plot_id,
        geometry_id,
        *,
        name=None,
        geometry=None,
        source=None,
        approximate=None,
    ):
        """Rename or update a specific bound boundary under a management zone."""
        uid = str(user_id)
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise RecordError("地块边界名称不能为空", code="invalid_payload")
            name = name.strip()
        if name is None and geometry is None:
            raise RecordError("请至少提供地块边界名称或空间几何", code="invalid_payload")
        clean_geom = stats = None
        if geometry is not None:
            clean_geom, stats = _validate_geojson_geometry(geometry)

        self._ensure_initialized()
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM plot_geometries WHERE id=? AND plot_id=? AND user_id=?",
                (geometry_id, plot_id, uid),
            ).fetchone()
            if row is None:
                raise RecordError("地块边界不存在或无权访问", code="geometry_not_found", status=404)
            target_name = name if name is not None else row["name"]
            old_geom = json.loads(row["geometry_geojson"])
            old_meta = json.loads(row["geometry_meta"])
            target_geom = clean_geom if clean_geom is not None else old_geom
            if stats is not None:
                target_meta = {
                    **stats,
                    "source": str(source if source is not None else old_meta.get("source") or "map_draw"),
                    "approximate": bool(approximate if approximate is not None else old_meta.get("approximate", False)),
                }
            else:
                target_meta = old_meta
            db.execute(
                "UPDATE plot_geometries SET name=?, geometry_geojson=?, geometry_meta=?, updated_at=? "
                "WHERE id=? AND plot_id=? AND user_id=?",
                (target_name, encode(target_geom), encode(target_meta), now, geometry_id, plot_id, uid),
            )
            summary = self._load_plot_geometries_summary(db, uid, plot_id)
            db.commit()
        return {
            "id": geometry_id,
            "plot_id": plot_id,
            "name": target_name,
            "geometry": target_geom,
            "meta": target_meta,
            "total_computed_area_mu": summary["total_computed_area_mu"],
            "geometry_count": summary["geometry_count"],
        }

    def set_plot_geometry(
        self,
        user_id,
        plot_id,
        *,
        geometry,
        name=None,
        source="map_draw",
        approximate=False,
        apply_area_mu=False,
        fill_empty_area=False,
    ):
        """Attach or replace GeoJSON boundary for an existing plot without breaking agri records."""
        uid = str(user_id)
        clean_geom, stats = _validate_geojson_geometry(geometry)
        gmeta = {**stats, "source": str(source or "map_draw"), "approximate": bool(approximate)}
        self._ensure_initialized()
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plot = db.execute("SELECT * FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
            if plot is None:
                raise RecordError("地块不存在或无权访问", code="plot_not_found", status=404)
            clean_name = name.strip() if isinstance(name, str) and name.strip() else plot["name"]
            gid = str(uuid.uuid4())
            db.execute("DELETE FROM plot_geometries WHERE plot_id=? AND user_id=?", (plot_id, uid))
            db.execute(
                "INSERT INTO plot_geometries(id,plot_id,user_id,name,geometry_geojson,geometry_meta,updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (gid, plot_id, uid, clean_name, encode(clean_geom), encode(gmeta), now),
            )
            target_area = plot["area_mu"]
            computed_mu = stats.get("computed_area_mu")
            if computed_mu is not None and computed_mu > 0 and (apply_area_mu or (fill_empty_area and target_area is None)):
                target_area = computed_mu
                db.execute("UPDATE plots SET area_mu=? WHERE id=? AND user_id=?", (target_area, plot_id, uid))
                db.execute("UPDATE seasons SET version=version+1 WHERE user_id=? AND plot_id=?", (uid, plot_id))
                self._sync_plot_records_meta(db, uid, plot_id, name=plot["name"], area_mu=target_area)
            db.commit()
        return {
            "id": gid,
            "plot_id": plot_id,
            "name": plot["name"],
            "geometry_name": clean_name,
            "area_mu": target_area,
            "geometry": clean_geom,
            "meta": gmeta,
        }

    def delete_plot_geometry(self, user_id, plot_id, geometry_id=None):
        """Remove one bound boundary (if geometry_id given) or all boundary links for a plot without deleting agri records."""
        uid = str(user_id)
        self._ensure_initialized()
        unbound = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plot = db.execute("SELECT id FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
            if plot is None:
                raise RecordError("地块不存在或无权访问", code="plot_not_found", status=404)
            if geometry_id is not None:
                rows = db.execute(
                    "SELECT id,name,geometry_geojson,geometry_meta FROM plot_geometries "
                    "WHERE id=? AND plot_id=? AND user_id=?",
                    (geometry_id, plot_id, uid),
                ).fetchall()
                if not rows:
                    raise RecordError("地块边界不存在或无权访问", code="geometry_not_found", status=404)
                db.execute(
                    "DELETE FROM plot_geometries WHERE id=? AND plot_id=? AND user_id=?",
                    (geometry_id, plot_id, uid),
                )
            else:
                rows = db.execute(
                    "SELECT id,name,geometry_geojson,geometry_meta FROM plot_geometries "
                    "WHERE plot_id=? AND user_id=? ORDER BY updated_at ASC, rowid ASC",
                    (plot_id, uid),
                ).fetchall()
                db.execute("DELETE FROM plot_geometries WHERE plot_id=? AND user_id=?", (plot_id, uid))
            for row in rows:
                try:
                    geom = json.loads(row["geometry_geojson"])
                    meta = json.loads(row["geometry_meta"]) if row["geometry_meta"] else {}
                except (TypeError, ValueError):
                    continue
                unbound.append({
                    "id": row["id"],
                    "name": row["name"],
                    "geometry": geom,
                    "meta": meta,
                })
            db.commit()
        return {
            "plot_id": plot_id,
            **({"geometry_id": geometry_id} if geometry_id is not None else {}),
            "deleted": True,
            "unbound_geometries": unbound,
        }

    def get_plot_geometry(self, user_id, plot_id):
        """Return persisted boundary GeoJSON(s) and computed metadata for one plot."""
        uid = str(user_id)
        with self._read_tx() as (db, tables):
            if db is None or "plots" not in tables:
                raise RecordError("地块不存在或无权访问", code="plot_not_found", status=404)
            plot = db.execute("SELECT id,name,area_mu FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
            if plot is None:
                raise RecordError("地块不存在或无权访问", code="plot_not_found", status=404)
            entries = []
            if "plot_geometries" in tables:
                cols = {row["name"] for row in db.execute("PRAGMA table_info(plot_geometries)").fetchall()}
                if "id" in cols and "name" in cols:
                    rows = db.execute(
                        "SELECT id,name,geometry_geojson,geometry_meta FROM plot_geometries "
                        "WHERE plot_id=? AND user_id=? ORDER BY updated_at ASC, rowid ASC",
                        (plot_id, uid),
                    ).fetchall()
                    for row in rows:
                        entries.append({
                            "id": row["id"],
                            "name": row["name"],
                            "geometry": json.loads(row["geometry_geojson"]),
                            "meta": json.loads(row["geometry_meta"]),
                        })
                else:
                    row = db.execute(
                        "SELECT geometry_geojson,geometry_meta FROM plot_geometries WHERE plot_id=? AND user_id=?",
                        (plot_id, uid),
                    ).fetchone()
                    if row is not None:
                        entries.append({
                            "id": plot["id"],
                            "name": plot["name"],
                            "geometry": json.loads(row["geometry_geojson"]),
                            "meta": json.loads(row["geometry_meta"]),
                        })
        summary = self._summarize_geometries(entries)
        if len(entries) == 0:
            compat_geom = compat_meta = None
        elif len(entries) == 1:
            compat_geom = entries[0]["geometry"]
            compat_meta = entries[0]["meta"]
        else:
            if all(e["geometry"].get("type") == "Polygon" for e in entries):
                compat_geom = {"type": "MultiPolygon", "coordinates": [e["geometry"]["coordinates"] for e in entries]}
            else:
                compat_geom = entries[0]["geometry"]
            compat_meta = {
                "geometry_type": compat_geom["type"],
                "centroid": summary["centroid"],
                "computed_area_mu": summary["total_computed_area_mu"],
                "geometry_count": summary["geometry_count"],
                "approximate": bool(summary["geometry_approximate"]),
            }
        return {
            "plot_id": plot["id"],
            "name": plot["name"],
            "area_mu": plot["area_mu"],
            "geometry_count": summary["geometry_count"],
            "total_computed_area_mu": summary["total_computed_area_mu"],
            "geometries": entries,
            "geometry": compat_geom,
            "meta": compat_meta,
        }

    def list_plot_geometries(self, user_id):
        """Return all persisted plot boundaries as a GeoJSON FeatureCollection."""
        uid = str(user_id)
        features = []
        with self._read_tx() as (db, tables):
            if db is not None and {"plots", "plot_geometries"} <= tables:
                cols = {row["name"] for row in db.execute("PRAGMA table_info(plot_geometries)").fetchall()}
                if "id" in cols and "name" in cols:
                    rows = db.execute(
                        "SELECT g.id AS geometry_id, p.id AS plot_id, p.name AS plot_name, p.area_mu, "
                        "g.name AS geom_name, g.geometry_geojson, g.geometry_meta "
                        "FROM plots p INNER JOIN plot_geometries g ON p.id=g.plot_id "
                        "WHERE p.user_id=? AND g.user_id=? ORDER BY p.name, g.updated_at ASC, g.rowid ASC",
                        (uid, uid),
                    ).fetchall()
                    for row in rows:
                        geom = json.loads(row["geometry_geojson"])
                        meta = json.loads(row["geometry_meta"])
                        features.append({
                            "type": "Feature",
                            "id": row["geometry_id"],
                            "geometry": geom,
                            "properties": {
                                "geometry_id": row["geometry_id"],
                                "plot_id": row["plot_id"],
                                "plot_name": row["plot_name"],
                                "name": row["geom_name"],
                                "area_mu": row["area_mu"],
                                "origin": "agri_plot",
                                **meta,
                            },
                        })
                else:
                    rows = db.execute(
                        "SELECT p.id,p.name,p.area_mu,g.geometry_geojson,g.geometry_meta "
                        "FROM plots p INNER JOIN plot_geometries g ON p.id=g.plot_id "
                        "WHERE p.user_id=? AND g.user_id=? ORDER BY p.name",
                        (uid, uid),
                    ).fetchall()
                    for row in rows:
                        geom = json.loads(row["geometry_geojson"])
                        meta = json.loads(row["geometry_meta"])
                        features.append({
                            "type": "Feature",
                            "id": row["id"],
                            "geometry": geom,
                            "properties": {
                                "geometry_id": row["id"],
                                "plot_id": row["id"],
                                "plot_name": row["name"],
                                "name": row["name"],
                                "area_mu": row["area_mu"],
                                "origin": "agri_plot",
                                **meta,
                            },
                        })
        return {"type": "FeatureCollection", "features": features}

    @staticmethod
    def _apply_event_patch(candidate: dict, patch: dict, category: str) -> set[str]:
        from .schema import measurement as parse_measurement
        from .validation import MODELS

        changed_fields: set[str] = set()
        if "date" in patch:
            raw_date = patch["date"]
            if raw_date in (None, ""):
                candidate.pop("date", None)
                candidate.pop("date_raw", None)
            elif isinstance(raw_date, str):
                cleaned = raw_date.strip()
                try:
                    dt.date.fromisoformat(cleaned)
                except ValueError as exc:
                    raise RecordError("日期格式须为 YYYY-MM-DD", code="invalid_payload") from exc
                candidate["date"] = cleaned
                candidate["date_raw"] = cleaned
            else:
                raise RecordError("日期必须是 YYYY-MM-DD 字符串或为空", code="invalid_payload")
            changed_fields.update({"date", "date_raw"})

        if "date_raw" in patch and "date" not in patch:
            val = patch["date_raw"]
            if val in (None, ""):
                candidate.pop("date_raw", None)
            elif isinstance(val, str):
                candidate["date_raw"] = val.strip()
            else:
                raise RecordError("时间原述必须是文本", code="invalid_payload")
            changed_fields.add("date_raw")

        if "notes" in patch:
            val = patch["notes"]
            if val in (None, ""):
                candidate.pop("notes", None)
            elif isinstance(val, str):
                candidate["notes"] = val.strip()
            else:
                raise RecordError("备注必须是文本", code="invalid_payload")
            changed_fields.add("notes")

        content_field = _EVENT_CONTENT_FIELD.get(category)
        if "content" in patch and content_field:
            val = patch["content"]
            if val in (None, ""):
                candidate.pop(content_field, None)
            elif isinstance(val, str):
                candidate[content_field] = val.strip()
            else:
                raise RecordError("操作内容必须是文本", code="invalid_payload")
            changed_fields.add(content_field)

        qty_field = _EVENT_QUANTITY_FIELD.get(category)
        if "quantity" in patch and qty_field:
            val = patch["quantity"]
            if val in (None, ""):
                candidate.pop(qty_field, None)
            else:
                try:
                    parsed = parse_measurement(val)
                except ValueError as exc:
                    raise RecordError(f"用量或金额无效：{exc}", code="invalid_payload") from exc
                candidate[qty_field] = parsed
            changed_fields.add(qty_field)

        allowed_fields = set(MODELS[category].model_fields.keys())
        if category == "cost":
            allowed_fields.add("cost_category")
        for key, value in patch.items():
            if key in {"category", "date", "date_raw", "notes", "content", "quantity", "expected_version", "plot_id", "season_id", "event_id", "source_ids"}:
                continue
            if key not in allowed_fields:
                raise RecordError(f"当前农事类别不支持字段：{key}", code="invalid_payload")
            if value in (None, ""):
                candidate.pop(key, None)
            else:
                candidate[key] = copy.deepcopy(value)
            changed_fields.add(key)
        return changed_fields

    def upsert_event_manual(
        self,
        user_id,
        *,
        plot_id=None,
        season_id=None,
        record_id=None,
        event_id=None,
        patch: dict,
        expected_version: int | None = None,
    ):
        """Create or update a single agri event directly from the workbench UI."""
        if not isinstance(patch, dict):
            raise RecordError("修改内容必须是对象", code="invalid_payload")
        uid = str(user_id)
        self._ensure_initialized()
        now = _now()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            target_pending = None
            base_row = None
            season_row = None
            plot_row = None

            if record_id:
                row = db.execute("SELECT * FROM records WHERE id=? AND user_id=?", (record_id, uid)).fetchone()
                if row is not None:
                    row_obj = self._record_row(row)
                    plot_id = row_obj["plot_id"]
                    season_id = row_obj["season_id"]
                    base_row = self._read_latest_record(db, {"records"}, uid, plot_id, season_id) or row_obj
                else:
                    pending = db.execute("SELECT * FROM pending_records WHERE id=? AND user_id=?", (record_id, uid)).fetchone()
                    if pending is None:
                        raise RecordError("农事记录不存在或无权访问", code="record_not_found", status=404)
                    if pending["resolved_by"]:
                        raise RecordError("待归属记录已归档，请刷新页面", code="pending_conflict", status=409)
                    target_pending = self._record_row(pending)
                    base_row = target_pending
            else:
                if not plot_id or not season_id:
                    raise RecordError("新增农事记录须指定地块与作季", code="invalid_payload")
                plot_row = db.execute("SELECT * FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
                season_row = db.execute(
                    "SELECT * FROM seasons WHERE id=? AND plot_id=? AND user_id=?",
                    (season_id, plot_id, uid),
                ).fetchone()
                if plot_row is None or season_row is None:
                    raise RecordError("地块或作季不存在或无权访问", code="context_conflict", status=404)
                base_row = self._read_latest_record(db, {"records"}, uid, plot_id, season_id)

            if target_pending is None:
                if plot_row is None:
                    plot_row = db.execute("SELECT * FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
                if season_row is None:
                    season_row = db.execute(
                        "SELECT * FROM seasons WHERE id=? AND plot_id=? AND user_id=?",
                        (season_id, plot_id, uid),
                    ).fetchone()
                if plot_row is None or season_row is None:
                    raise RecordError("地块或作季不存在或无权访问", code="context_conflict", status=404)
                current_version = int(season_row["version"])
                if expected_version is not None and current_version != expected_version:
                    raise RecordError("农事数据已被更新，请刷新后再试", code="season_conflict", status=409)

                base_crop, base_subtype = crop_identity(season_row["crop_type"])
                context = copy.deepcopy(base_row["context"]) if base_row else {}
                context.update({"plot_name": plot_row["name"], "season_label": season_row["label"]})
                if plot_row["area_mu"] is not None:
                    context["area_mu"] = plot_row["area_mu"]
                if base_crop:
                    context["crop_type"] = base_crop
                if base_subtype:
                    context["wheat_type"] = base_subtype
            else:
                current_version = 1
                context = copy.deepcopy(target_pending["context"])

            if base_row is not None:
                base_record = copy.deepcopy(base_row["record"])
                meta = validate_field_meta(copy.deepcopy((base_record.get("metadata") or {}).get("field_meta", {})))
                all_events = events_from_record(base_record, meta)
                existing_sources = copy.deepcopy((base_record.get("metadata") or {}).get("sources", []))
            else:
                basic_info = {"plot_id": plot_id, "plot_name": plot_row["name"]}
                if plot_row["area_mu"] is not None:
                    basic_info["area_mu"] = plot_row["area_mu"]
                season_info = {"season_id": season_id, "season_label": season_row["label"]}
                if context.get("crop_type"):
                    season_info["crop_type"] = context["crop_type"]
                if context.get("wheat_type"):
                    season_info["wheat_type"] = context["wheat_type"]
                base_record = {"basic_info": basic_info, "season_info": season_info, "metadata": {}}
                meta = {}
                all_events = []
                existing_sources = []

            if event_id is not None:
                idx = next((i for i, item in enumerate(all_events) if item.get("event_id") == event_id), None)
                if idx is None:
                    raise RecordError("目标农事事件不存在", code="event_not_found", status=404)
                candidate = copy.deepcopy(all_events[idx])
                category = str(patch.get("category") or candidate["category"])
                if category != candidate["category"]:
                    raise RecordError("不支持直接修改已有事件的农事类别", code="invalid_payload")
            else:
                category = str(patch.get("category") or "")
                from .validation import SECTIONS
                if category not in SECTIONS:
                    raise RecordError("无效的农事类别", code="invalid_payload")
                candidate = {"event_id": str(uuid.uuid4()), "category": category}
                idx = None

            changed_fields = self._apply_event_patch(candidate, patch, category)
            eid = candidate["event_id"]

            from .validation import MODELS
            model_cls = MODELS[category]
            model_input = {k: v for k, v in candidate.items() if k in model_cls.model_fields and k != "category"}
            if category == "cost":
                model_input["category"] = candidate.get("cost_category")
            try:
                crop_ctx = {"crop_type": (base_record.get("season_info") or {}).get("crop_type")}
                model_cls.model_validate(model_input, context=crop_ctx)
            except Exception as exc:
                raise RecordError(f"农事字段校验失败：{exc}", code="invalid_payload") from exc

            manual_source_list = _sources([
                *existing_sources,
                {"kind": "manual", "raw": encode(patch), "processor": "web_ui_edit", "reviewed": True},
            ])
            new_source_id = manual_source_list[-1]["id"]
            candidate["source_ids"] = list(dict.fromkeys([*(candidate.get("source_ids") or []), new_source_id]))

            for field_name in changed_fields:
                fpath = event_path(eid, field_name)
                val = candidate.get(field_name)
                if known_field(val):
                    meta[fpath] = {"state": "known", "value": copy.deepcopy(val), "source": "manual_web"}
                else:
                    meta.pop(fpath, None)

            if idx is not None:
                all_events[idx] = candidate
            else:
                all_events.append(candidate)

            ref_year = (base_record.get("season_info") or {}).get("crop_year") or season_year(context.get("season_label"))
            final = validate_record(record_with_events(base_record, all_events), field_meta=meta, default_year=ref_year, tolerant=True)
            final_events = events_from_record(final)
            updated_event = next((item for item in final_events if item.get("event_id") == eid), candidate)

            if target_pending is None:
                new_version = current_version + 1
                new_rid = str(uuid.uuid4())
                draft_id = f"manual-{uuid.uuid4()}"
                final["basic_info"]["plot_id"] = plot_id
                final["season_info"]["season_id"] = season_id
                final["metadata"].update(
                    schema_version=3,
                    assignment_state="assigned",
                    completeness="incomplete" if any(not ev.get("date") for ev in final_events) else "complete",
                    field_meta=meta,
                    sources=manual_source_list,
                    record_id=new_rid,
                    user_id=uid,
                    created_at=now,
                    updated_at=now,
                    version=new_version,
                )
                payload = {
                    "schema_version": 3,
                    "record": final,
                    "context": context,
                    "session_id": base_row["data"].get("session_id", "") if base_row else "",
                    "preview_digest": hashlib.sha256(encode(final).encode()).hexdigest(),
                }
                db.execute("UPDATE seasons SET version=? WHERE id=? AND user_id=?", (new_version, season_id, uid))
                db.execute(
                    "INSERT INTO records(id,user_id,draft_id,plot_id,season_id,data,events,sources,field_meta,raw_inputs,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (new_rid, uid, draft_id, plot_id, season_id, encode(payload), encode([updated_event]), encode(manual_source_list), encode(meta), encode([]), now),
                )
                db.commit()
                return {"record": self.get_record(uid, new_rid), "event": updated_event, "version": new_version}
            else:
                final["metadata"].update(
                    schema_version=3,
                    assignment_state="unassigned",
                    field_meta=meta,
                    sources=manual_source_list,
                    updated_at=now,
                )
                payload = {**target_pending["data"], "record": final, "context": context}
                db.execute(
                    "UPDATE pending_records SET data=?, events=?, sources=?, field_meta=? WHERE id=? AND user_id=?",
                    (encode(payload), encode(final_events), encode(manual_source_list), encode(meta), record_id, uid),
                )
                db.commit()
                return {"record": self.get_record(uid, record_id), "event": updated_event, "version": 1}

    def delete_event_manual(self, user_id, record_id, event_id, *, expected_version: int | None = None):
        """Delete a single agri event directly from the workbench UI using a tombstone event."""
        uid = str(user_id)
        self._ensure_initialized()
        now = _now()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            target_pending = None
            row = db.execute("SELECT * FROM records WHERE id=? AND user_id=?", (record_id, uid)).fetchone()
            if row is not None:
                row_obj = self._record_row(row)
                plot_id, season_id = row_obj["plot_id"], row_obj["season_id"]
                base_row = self._read_latest_record(db, {"records"}, uid, plot_id, season_id) or row_obj
                season_row = db.execute(
                    "SELECT * FROM seasons WHERE id=? AND plot_id=? AND user_id=?",
                    (season_id, plot_id, uid),
                ).fetchone()
                if season_row is None:
                    raise RecordError("作季不存在或无权访问", code="context_conflict", status=404)
                current_version = int(season_row["version"])
                if expected_version is not None and current_version != expected_version:
                    raise RecordError("农事数据已被更新，请刷新后再试", code="season_conflict", status=409)
            else:
                pending = db.execute("SELECT * FROM pending_records WHERE id=? AND user_id=?", (record_id, uid)).fetchone()
                if pending is None:
                    raise RecordError("农事记录不存在或无权访问", code="record_not_found", status=404)
                if pending["resolved_by"]:
                    raise RecordError("待归属记录已归档，请刷新页面", code="pending_conflict", status=409)
                target_pending = self._record_row(pending)
                base_row = target_pending
                plot_id = season_id = None
                current_version = 1

            base_record = copy.deepcopy(base_row["record"])
            meta = validate_field_meta(copy.deepcopy((base_record.get("metadata") or {}).get("field_meta", {})))
            all_events = events_from_record(base_record, meta)
            remaining = [ev for ev in all_events if ev.get("event_id") != event_id]
            if len(remaining) == len(all_events):
                raise RecordError("目标农事事件不存在", code="event_not_found", status=404)

            prefix = f'events[{json.dumps(event_id, ensure_ascii=False)}]'
            meta = {k: v for k, v in meta.items() if k != prefix and not k.startswith(prefix + ".")}
            sources = _sources([
                *((base_record.get("metadata") or {}).get("sources", [])),
                {"kind": "manual", "raw": encode({"delete_event_id": event_id}), "processor": "web_ui_edit", "reviewed": True},
            ])
            context = copy.deepcopy(base_row["context"])
            ref_year = (base_record.get("season_info") or {}).get("crop_year") or season_year(context.get("season_label"))
            final = validate_record(record_with_events(base_record, remaining), field_meta=meta, default_year=ref_year, tolerant=True)
            tombstone = {"event_id": event_id, "deleted": True}

            if target_pending is None:
                new_version = current_version + 1
                new_rid = str(uuid.uuid4())
                draft_id = f"manual-del-{uuid.uuid4()}"
                final["basic_info"]["plot_id"] = plot_id
                final["season_info"]["season_id"] = season_id
                final["metadata"].update(
                    schema_version=3,
                    assignment_state="assigned",
                    completeness="incomplete" if any(not ev.get("date") for ev in remaining) else "complete",
                    field_meta=meta,
                    sources=sources,
                    record_id=new_rid,
                    user_id=uid,
                    created_at=now,
                    updated_at=now,
                    version=new_version,
                )
                payload = {
                    "schema_version": 3,
                    "record": final,
                    "context": context,
                    "session_id": base_row["data"].get("session_id", ""),
                    "preview_digest": hashlib.sha256(encode(final).encode()).hexdigest(),
                }
                db.execute("UPDATE seasons SET version=? WHERE id=? AND user_id=?", (new_version, season_id, uid))
                db.execute(
                    "INSERT INTO records(id,user_id,draft_id,plot_id,season_id,data,events,sources,field_meta,raw_inputs,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (new_rid, uid, draft_id, plot_id, season_id, encode(payload), encode([tombstone]), encode(sources), encode(meta), encode([]), now),
                )
                db.commit()
                return {"deleted": True, "event_id": event_id, "version": new_version}
            else:
                final["metadata"].update(
                    schema_version=3,
                    assignment_state="unassigned",
                    field_meta=meta,
                    sources=sources,
                    updated_at=now,
                )
                payload = {**target_pending["data"], "record": final, "context": context}
                db.execute(
                    "UPDATE pending_records SET data=?, events=?, sources=?, field_meta=? WHERE id=? AND user_id=?",
                    (encode(payload), encode(remaining), encode(sources), encode(meta), record_id, uid),
                )
                db.commit()
                return {"deleted": True, "event_id": event_id, "version": 1}

    def patch_preview(self, user_id, session_id, current_preview: dict, patch: dict) -> dict:
        """Apply structured user edits to a staged preview without losing evidence or provenance."""
        uid = str(user_id)
        if not isinstance(patch, dict):
            raise RecordError("草稿修改内容必须是对象", code="invalid_payload")
        allowed_keys = {
            "assignment_mode", "plot_id", "plot_name", "area_mu",
            "season_id", "season_label", "crop_type", "wheat_type", "variety_name",
            "events", "acknowledged_warnings", "acknowledged_duplicates",
        }
        unknown_keys = set(patch) - allowed_keys
        if unknown_keys:
            raise RecordError(f"草稿修改包含未知字段：{', '.join(sorted(unknown_keys))}", code="invalid_payload")
        if current_preview.get("user_id") != uid or current_preview.get("session_id") != session_id:
            raise RecordError("预览不属于当前用户或会话", code="preview_not_found", status=404)

        meta = validate_field_meta(copy.deepcopy(current_preview.get("field_meta") or {}))
        context = copy.deepcopy(current_preview.get("context") or {})
        sources = copy.deepcopy(current_preview.get("sources") or [])
        old_record = copy.deepcopy(current_preview["record"])
        basic = copy.deepcopy(old_record.get("basic_info") or {})
        season_info = copy.deepcopy(old_record.get("season_info") or {})

        if "area_mu" in patch:
            raw_area = patch["area_mu"]
            if raw_area in (None, ""):
                context.pop("area_mu", None)
                basic.pop("area_mu", None)
            else:
                try:
                    checked_area = BasicInfo.model_validate({"area_mu": raw_area}).area_mu
                except ValueError as exc:
                    raise RecordError(f"地块面积无效：{exc}", code="invalid_payload") from exc
                context["area_mu"] = checked_area
                basic["area_mu"] = checked_area

        if "crop_type" in patch or "wheat_type" in patch:
            req_crop = patch.get("crop_type") if "crop_type" in patch else context.get("crop_type")
            req_sub = patch.get("wheat_type") if "wheat_type" in patch else (
                None if ("crop_type" in patch and patch.get("crop_type") != "wheat") else context.get("wheat_type")
            )
            base_crop, base_subtype, _ = self._normalize_crop(req_crop, req_sub)
            if base_crop is None:
                context.pop("crop_type", None)
                season_info.pop("crop_type", None)
            else:
                context["crop_type"] = base_crop
                season_info["crop_type"] = base_crop
            if base_subtype is None:
                context.pop("wheat_type", None)
                season_info.pop("wheat_type", None)
            else:
                context["wheat_type"] = base_subtype
                season_info["wheat_type"] = base_subtype

        if "variety_name" in patch:
            raw_var = patch["variety_name"]
            if raw_var in (None, ""):
                season_info.pop("variety_name", None)
            elif isinstance(raw_var, str):
                clean_var = raw_var.strip()
                if clean_var:
                    season_info["variety_name"] = clean_var
                else:
                    season_info.pop("variety_name", None)
            else:
                raise RecordError("作物品种必须是文本", code="invalid_payload")

        mode_val = patch.get("assignment_mode")
        if mode_val is not None and mode_val not in {"existing_plot", "new_plot", "unassigned"}:
            raise RecordError("归属方式必须是 existing_plot / new_plot / unassigned", code="invalid_payload")

        area_warnings: list[dict] = []
        with self._read_tx() as (db, tables):
            state = self._read_context_rows(db, tables, uid)
            if mode_val is None:
                if patch.get("plot_id"):
                    mode_val = "existing_plot"
                elif patch.get("plot_name") and any(p["name"] == str(patch["plot_name"]).strip() for p in state["plots"]):
                    mode_val = "existing_plot"
                elif current_preview.get("save_mode") == "assigned":
                    mode_val = "existing_plot" if current_preview.get("plot_id") else "new_plot"
                else:
                    mode_val = "unassigned"

            pid = sid = None
            version = 0
            missing = []
            if mode_val == "unassigned":
                basic.pop("plot_id", None)
                season_info.pop("season_id", None)
                if "plot_name" in patch:
                    pn = patch["plot_name"]
                    if pn in (None, "") or not str(pn).strip():
                        context.pop("plot_name", None)
                        basic.pop("plot_name", None)
                    else:
                        clean_pn = str(pn).strip()
                        context["plot_name"] = clean_pn
                        basic["plot_name"] = clean_pn
                if "season_label" in patch:
                    sl = patch["season_label"]
                    if sl in (None, "") or not str(sl).strip():
                        context.pop("season_label", None)
                        season_info.pop("season_label", None)
                    else:
                        clean_sl = str(sl).strip()
                        context["season_label"] = clean_sl
                        season_info["season_label"] = clean_sl
                save_mode = "unassigned"
                missing = [{"field": "context.plot_name", "message": "暂不关联地块，将保存为待归属记录。", "required_for_archive": True}]
            elif mode_val == "existing_plot":
                req_pid = patch.get("plot_id")
                plot = None
                if req_pid:
                    plot = next((p for p in state["plots"] if p["id"] == req_pid), None)
                elif patch.get("plot_name"):
                    plot = next((p for p in state["plots"] if p["name"] == str(patch["plot_name"]).strip()), None)
                elif current_preview.get("plot_id"):
                    plot = next((p for p in state["plots"] if p["id"] == current_preview["plot_id"]), None)
                if plot is None:
                    raise RecordError("所选地块不存在或无权访问", code="plot_not_found", status=404)
                pid = plot["id"]
                context["plot_name"] = plot["name"]
                basic["plot_id"] = pid
                basic["plot_name"] = plot["name"]
                if plot["area_mu"] is not None:
                    reported_area = context.get("area_mu")
                    if reported_area is not None and not math.isclose(reported_area, plot["area_mu"], rel_tol=1e-9):
                        area_warnings.append(_area_mismatch_warning(plot["name"], plot["area_mu"], reported_area))
                    context["area_mu"] = plot["area_mu"]
                    basic["area_mu"] = plot["area_mu"]

                req_sid = patch.get("season_id")
                season = None
                if req_sid and req_sid != "__new__":
                    season = next((s for s in state["seasons"] if s["id"] == req_sid and s["plot_id"] == pid), None)
                    if season is None:
                        raise RecordError("作季不存在或不属于所选地块", code="season_not_found", status=404)
                else:
                    raw_slabel = patch["season_label"] if "season_label" in patch else context.get("season_label")
                    clean_slabel = raw_slabel.strip() if isinstance(raw_slabel, str) and raw_slabel.strip() else "未分作季"
                    season = next((s for s in state["seasons"] if s["plot_id"] == pid and s["label"] == clean_slabel), None)

                if season is not None:
                    old_crop = season.get("crop_type")
                    old_sub = season.get("wheat_type")
                    new_crop = context.get("crop_type")
                    new_sub = context.get("wheat_type")
                    if old_crop and new_crop and old_crop != new_crop or old_sub and new_sub and old_sub != new_sub:
                        raise RecordError("作物类型与所选作季档案冲突", code="season_conflict", status=409)
                    if old_crop and not new_crop:
                        context["crop_type"] = old_crop
                        season_info["crop_type"] = old_crop
                    if old_sub and not new_sub:
                        context["wheat_type"] = old_sub
                        season_info["wheat_type"] = old_sub
                    sid = season["id"]
                    version = int(season["version"])
                    context["season_label"] = season["label"]
                    season_info["season_label"] = season["label"]
                    season_info["season_id"] = sid
                else:
                    raw_slabel = patch["season_label"] if "season_label" in patch else context.get("season_label")
                    clean_slabel = raw_slabel.strip() if isinstance(raw_slabel, str) and raw_slabel.strip() else "未分作季"
                    sid = None
                    version = 0
                    season_info.pop("season_id", None)
                    context["season_label"] = clean_slabel
                    season_info["season_label"] = clean_slabel
                save_mode = "assigned"
            else:  # new_plot
                raw_pname = patch["plot_name"] if "plot_name" in patch else context.get("plot_name")
                clean_pname = raw_pname.strip() if isinstance(raw_pname, str) else ""
                if not clean_pname:
                    raise RecordError("新建地块名称不能为空", code="invalid_payload")
                if any(p["name"] == clean_pname for p in state["plots"]):
                    raise RecordError(f"地块「{clean_pname}」已存在，请直接选择已有地块", code="context_conflict", status=409)
                basic.pop("plot_id", None)
                season_info.pop("season_id", None)
                context["plot_name"] = clean_pname
                basic["plot_name"] = clean_pname
                raw_slabel = patch["season_label"] if "season_label" in patch else context.get("season_label")
                clean_slabel = raw_slabel.strip() if isinstance(raw_slabel, str) and raw_slabel.strip() else "未分作季"
                context["season_label"] = clean_slabel
                season_info["season_label"] = clean_slabel
                save_mode = "assigned"

            latest_row = self._read_latest_record(db, tables, uid, pid, sid) if sid else None
            pending_id = current_preview.get("pending_record_id")
            pending_row = self._find_record(db, tables, uid, pending_id, search_tables=("pending_records",)) if pending_id else None

        prior_events: dict[str, dict] = {}
        profile: dict = {}
        for row in ([latest_row] if latest_row else []) + ([pending_row] if (pending_row and not pending_row.get("resolved_by")) else []):
            row_meta = validate_field_meta(row["record"].get("metadata", {}).get("field_meta", {}))
            row_events = events_from_record(row["record"], row_meta)
            profile = _merge(profile, without_events(row["record"]))
            prior_events.update((ev["event_id"], ev) for ev in row_events)

        effective_prior_events = copy.deepcopy(prior_events)
        existing_draft_events = copy.deepcopy(current_preview.get("events") or [])
        existing_draft_map = {ev["event_id"]: ev for ev in existing_draft_events if ev.get("event_id")}
        from .validation import MODELS, SECTIONS

        if "events" in patch:
            raw_events = patch["events"]
            if not isinstance(raw_events, list) or not raw_events:
                raise RecordError("农事草稿至少需保留一条农事事件", code="invalid_payload")
            draft_events = []
            seen_ids: set[str] = set()
            for item in raw_events:
                if not isinstance(item, dict):
                    raise RecordError("每条农事事件必须是对象", code="invalid_payload")
                category = str(item.get("category") or "")
                if category not in SECTIONS:
                    raise RecordError("无效的农事类别", code="invalid_payload")
                eid = str(item.get("event_id") or "").strip() or str(uuid.uuid4())
                if eid in seen_ids:
                    eid = str(uuid.uuid4())
                seen_ids.add(eid)
                prior_ev = prior_events.get(eid)
                prev_ev = existing_draft_map.get(eid)
                if prior_ev is not None and prior_ev.get("category") != category:
                    effective_prior_events.pop(eid, None)
                    prefix = f'events[{json.dumps(eid, ensure_ascii=False)}]'
                    meta = {k: v for k, v in meta.items() if k != prefix and not k.startswith(prefix + ".")}
                    candidate = {"event_id": eid, "category": category}
                    intent = "add"
                elif prior_ev is not None:
                    base_ev = prev_ev if (prev_ev and prev_ev.get("category") == category) else prior_ev
                    candidate = copy.deepcopy(base_ev)
                    candidate.pop("intent", None)
                    candidate.pop("target_event_id", None)
                    intent = "correct"
                else:
                    if prev_ev and prev_ev.get("category") == category:
                        candidate = copy.deepcopy(prev_ev)
                        candidate.pop("intent", None)
                        candidate.pop("target_event_id", None)
                    else:
                        candidate = {"event_id": eid, "category": category}
                    intent = "add"
                changed_fields = self._apply_event_patch(candidate, item, category)
                model_cls = MODELS[category]
                model_input = {k: v for k, v in candidate.items() if k in model_cls.model_fields and k != "category"}
                if category == "cost":
                    model_input["category"] = candidate.get("cost_category")
                try:
                    model_cls.model_validate(model_input, context={"crop_type": context.get("crop_type")})
                except Exception as exc:
                    raise RecordError(f"农事字段校验失败：{exc}", code="invalid_payload") from exc
                for field_name in changed_fields:
                    fpath = event_path(eid, field_name)
                    val = candidate.get(field_name)
                    if known_field(val):
                        meta[fpath] = {"state": "known", "value": copy.deepcopy(val), "source": "manual_web"}
                    else:
                        meta.pop(fpath, None)
                if intent == "correct":
                    for field_name in changed_fields:
                        if field_name not in candidate:
                            candidate[field_name] = None
                candidate["intent"] = intent
                draft_events.append(candidate)

            removed_ids = set(existing_draft_map) - seen_ids
            for old_eid in removed_ids:
                prefix = f'events[{json.dumps(old_eid, ensure_ascii=False)}]'
                meta = {k: v for k, v in meta.items() if k != prefix and not k.startswith(prefix + ".")}
        else:
            draft_events = []
            for raw_ev in existing_draft_events:
                ev = copy.deepcopy(raw_ev)
                ev.pop("target_event_id", None)
                eid = ev.get("event_id")
                cat = ev.get("category")
                prior_ev = effective_prior_events.get(eid) if eid else None
                if prior_ev is not None:
                    if prior_ev.get("category") == cat:
                        if ev.get("intent") not in ("correct", "supplement"):
                            ev["intent"] = "correct"
                    else:
                        effective_prior_events.pop(eid, None)
                        prefix = f'events[{json.dumps(eid, ensure_ascii=False)}]'
                        meta = {k: v for k, v in meta.items() if k != prefix and not k.startswith(prefix + ".")}
                        ev["intent"] = "add"
                else:
                    ev["intent"] = "add"
                draft_events.append(ev)

        base_profile = without_events(old_record)
        base_profile["basic_info"] = basic
        base_profile["season_info"] = season_info
        merged_profile = _merge(profile, base_profile)
        merged_profile["basic_info"] = basic
        merged_profile["season_info"] = season_info

        clean_draft_inputs = copy.deepcopy(draft_events)
        all_events, delta, duplicates = merge_events(list(effective_prior_events.values()), clean_draft_inputs)
        ref_year = season_info.get("crop_year") or season_year(context.get("season_label"))
        final = validate_record(record_with_events(merged_profile, all_events), field_meta=meta, default_year=ref_year, tolerant=True)
        final_events = events_from_record(final)
        event_index = {ev["event_id"]: ev for ev in final_events}
        delta = [{**event_index[ev["event_id"]], "intent": ev["intent"]} for ev in delta if ev["event_id"] in event_index]
        if pid:
            final["basic_info"]["plot_id"] = pid
        if sid:
            final["season_info"]["season_id"] = sid
        sources = _sources([*sources, {"kind": "manual", "raw": encode(patch), "processor": "web_draft_edit", "reviewed": True}])
        unknowns = [path for path, value in meta.items() if value.get("state") in {"unknown", "unrecorded", "not_implemented"}]
        final["metadata"].update(
            schema_version=3,
            assignment_state=save_mode,
            completeness="incomplete" if missing or unknowns or any(not ev.get("date") for ev in final_events) else "complete",
            field_meta=meta,
            sources=sources,
            version=version,
        )
        preserved_warnings = [
            w for w in (current_preview.get("warnings") or [])
            if not (
                isinstance(w, dict)
                and w.get("field") == "basic_info.area_mu"
                and "已确认地块" in str(w.get("message") or "")
            )
        ]
        next_warnings = [*preserved_warnings, *[w for w in area_warnings if w not in preserved_warnings]]
        updated = {
            **current_preview,
            "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=PREVIEW_SECONDS)).isoformat(),
            "save_mode": save_mode,
            "plot_id": pid,
            "season_id": sid,
            "base_version": version,
            "record": final,
            "events": delta,
            "context": context,
            "field_meta": meta,
            "sources": sources,
            "warnings": next_warnings,
            "missing_fields": missing,
            "unknown_fields": unknowns,
            "possible_duplicates": duplicates,
            "calculated": calculated_view(final),
        }
        updated["digest"] = _digest(updated)
        updated["markdown"] = _markdown(updated)
        return updated

    def delete_plot(self, user_id, plot_id, *, mode="detach"):
        """Delete an owned plot cleanly, detaching season records to pending_records or cascading."""
        uid = str(user_id)
        if not isinstance(plot_id, str) or not plot_id.strip():
            raise RecordError("地块不存在或无权访问", code="plot_not_found", status=404)
        if mode not in {"detach", "cascade"}:
            raise RecordError("删除模式必须是 detach 或 cascade", code="invalid_payload")

        self._ensure_initialized()
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            plot = db.execute("SELECT * FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
            if plot is None:
                raise RecordError("地块不存在或无权访问", code="plot_not_found", status=404)
            seasons = db.execute(
                "SELECT * FROM seasons WHERE user_id=? AND plot_id=?",
                (uid, plot_id),
            ).fetchall()
            geom_count = 0
            if "plot_geometries" in tables:
                geom_count = db.execute(
                    "SELECT COUNT(*) FROM plot_geometries WHERE user_id=? AND plot_id=?",
                    (uid, plot_id),
                ).fetchone()[0]

            detached_records = 0
            if mode == "detach":
                for season_row in seasons:
                    latest = self._read_latest_record(db, tables, uid, plot_id, season_row["id"])
                    if not latest:
                        continue
                    rec = copy.deepcopy(latest["record"])
                    meta = validate_field_meta(copy.deepcopy((rec.get("metadata") or {}).get("field_meta", {})))
                    live_events = events_from_record(rec, meta)
                    if not live_events:
                        continue
                    ctx = copy.deepcopy(latest.get("context") or {})
                    ctx["plot_name"] = plot["name"]
                    ctx["season_label"] = season_row["label"]
                    if plot["area_mu"] is not None:
                        ctx["area_mu"] = plot["area_mu"]
                    rec.setdefault("basic_info", {}).pop("plot_id", None)
                    rec["basic_info"]["plot_name"] = plot["name"]
                    rec.setdefault("season_info", {}).pop("season_id", None)
                    rec["season_info"]["season_label"] = season_row["label"]
                    rec.setdefault("metadata", {}).update(
                        schema_version=3,
                        assignment_state="unassigned",
                        updated_at=now,
                    )
                    pr_id = str(uuid.uuid4())
                    sources = copy.deepcopy(rec["metadata"].get("sources", []))
                    raw_inputs = copy.deepcopy(latest.get("raw_inputs") or [])
                    payload = {
                        "schema_version": 3,
                        "record": rec,
                        "context": ctx,
                        "session_id": latest["data"].get("session_id", ""),
                        "preview_digest": hashlib.sha256(encode(rec).encode()).hexdigest(),
                    }
                    db.execute(
                        "INSERT INTO pending_records(id,user_id,draft_id,plot_id,season_id,data,events,sources,field_meta,raw_inputs,resolved_by,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,NULL,?)",
                        (pr_id, uid, f"detach-{uuid.uuid4()}", None, None, encode(payload), encode(live_events), encode(sources), encode(meta), encode(raw_inputs), now),
                    )
                    detached_records += 1

            record_ids = [
                row["id"]
                for row in db.execute("SELECT id FROM records WHERE user_id=? AND plot_id=?", (uid, plot_id)).fetchall()
            ]
            if record_ids:
                placeholders = ",".join("?" for _ in record_ids)
                db.execute(
                    f"DELETE FROM pending_records WHERE user_id=? AND resolved_by IN ({placeholders})",
                    (uid, *record_ids),
                )
                db.execute("DELETE FROM records WHERE user_id=? AND plot_id=?", (uid, plot_id))
            if mode == "detach":
                db.execute("UPDATE pending_records SET plot_id=NULL, season_id=NULL WHERE user_id=? AND plot_id=?", (uid, plot_id))
            else:
                db.execute("DELETE FROM pending_records WHERE user_id=? AND plot_id=?", (uid, plot_id))
            if "plot_geometries" in tables:
                db.execute("DELETE FROM plot_geometries WHERE user_id=? AND plot_id=?", (uid, plot_id))
            db.execute("DELETE FROM seasons WHERE user_id=? AND plot_id=?", (uid, plot_id))
            db.execute("DELETE FROM plots WHERE id=? AND user_id=?", (plot_id, uid))
            db.commit()
        return {
            "id": plot_id,
            "name": plot["name"],
            "mode": mode,
            "deleted": True,
            "detached_records": detached_records,
            "deleted_seasons": len(seasons),
            "deleted_geometries": geom_count,
        }

    def assign_pending_records(
        self,
        user_id,
        *,
        record_ids: list[str],
        plot_id=None,
        create_plot_name=None,
        area_mu=None,
        season_id=None,
        season_label=None,
        crop_type=None,
        wheat_type=None,
        event_ids: list[str] | None = None,
    ):
        """Batch-assign pending records (whole records or selected events) into a plot and season."""
        uid = str(user_id)
        if not isinstance(record_ids, list) or not record_ids or any(not isinstance(x, str) or not x.strip() for x in record_ids):
            raise RecordError("请选择待归属农事记录", code="invalid_payload")
        if len(record_ids) > 50:
            raise RecordError("单次最多批量归属 50 条暂存记录", code="invalid_payload")
        if bool(plot_id) == bool(create_plot_name and str(create_plot_name).strip()):
            raise RecordError("请明确选择已有地块或新建地块名称", code="invalid_payload")
        event_filter: set[str] | None = None
        if event_ids is not None:
            if not isinstance(event_ids, list) or not event_ids or any(not isinstance(x, str) or not x.strip() for x in event_ids):
                raise RecordError("event_ids 必须是非空事件 ID 数组", code="invalid_payload")
            event_filter = {x.strip() for x in event_ids}

        base_crop, base_subtype, stored_crop = self._normalize_crop(crop_type, wheat_type)
        clean_area = None
        if area_mu not in (None, ""):
            try:
                clean_area = BasicInfo.model_validate({"area_mu": area_mu}).area_mu
            except ValueError as exc:
                raise RecordError(f"地块面积无效：{exc}", code="invalid_payload") from exc

        self._ensure_initialized()
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" for _ in record_ids)
            pending_rows = db.execute(
                f"SELECT * FROM pending_records WHERE user_id=? AND id IN ({placeholders}) AND resolved_by IS NULL",
                (uid, *record_ids),
            ).fetchall()
            if len(pending_rows) != len(set(record_ids)):
                raise RecordError("部分待归属记录不存在或已归档，请刷新页面", code="pending_conflict", status=409)
            parsed_pending = [self._record_row(row) for row in pending_rows]

            if create_plot_name and str(create_plot_name).strip():
                clean_pname = str(create_plot_name).strip()
                if db.execute("SELECT id FROM plots WHERE user_id=? AND name=?", (uid, clean_pname)).fetchone():
                    raise RecordError(f"地块「{clean_pname}」已存在，请直接选择已有地块", code="context_conflict", status=409)
                pid = str(uuid.uuid4())
                db.execute(
                    "INSERT INTO plots(id,user_id,name,area_mu,created_at) VALUES(?,?,?,?,?)",
                    (pid, uid, clean_pname, clean_area, now),
                )
                target_area = clean_area
            else:
                plot_row = db.execute("SELECT * FROM plots WHERE id=? AND user_id=?", (plot_id, uid)).fetchone()
                if plot_row is None:
                    raise RecordError("目标地块不存在或无权访问", code="plot_not_found", status=404)
                pid = plot_row["id"]
                clean_pname = plot_row["name"]
                target_area = plot_row["area_mu"]

            season_row = None
            if season_id and season_id != "__new__":
                season_row = db.execute(
                    "SELECT * FROM seasons WHERE id=? AND plot_id=? AND user_id=?",
                    (season_id, pid, uid),
                ).fetchone()
                if season_row is None:
                    raise RecordError("作季不存在或不属于所选地块", code="season_not_found", status=404)
                clean_slabel = season_row["label"]
                old_crop, old_sub = crop_identity(season_row["crop_type"])
                if old_crop and base_crop and old_crop != base_crop or old_sub and base_subtype and old_sub != base_subtype:
                    raise RecordError("作物类型与所选作季档案冲突", code="season_conflict", status=409)
                eff_crop, eff_sub = old_crop or base_crop, old_sub or base_subtype
                eff_stored_crop = season_row["crop_type"] or stored_crop
                sid = season_row["id"]
                new_version = int(season_row["version"]) + 1
                db.execute("UPDATE seasons SET version=?, crop_type=? WHERE id=? AND user_id=?", (new_version, eff_stored_crop, sid, uid))
            else:
                clean_slabel = (season_label.strip() if isinstance(season_label, str) and season_label.strip() else None) or "未分作季"
                existing_s = db.execute(
                    "SELECT * FROM seasons WHERE user_id=? AND plot_id=? AND label=?",
                    (uid, pid, clean_slabel),
                ).fetchone()
                if existing_s is not None:
                    old_crop, old_sub = crop_identity(existing_s["crop_type"])
                    if old_crop and base_crop and old_crop != base_crop or old_sub and base_subtype and old_sub != base_subtype:
                        raise RecordError("作物类型与已有作季档案冲突", code="season_conflict", status=409)
                    eff_crop, eff_sub = old_crop or base_crop, old_sub or base_subtype
                    eff_stored_crop = existing_s["crop_type"] or stored_crop
                    sid = existing_s["id"]
                    new_version = int(existing_s["version"]) + 1
                    db.execute("UPDATE seasons SET version=?, crop_type=? WHERE id=? AND user_id=?", (new_version, eff_stored_crop, sid, uid))
                else:
                    eff_crop, eff_sub, eff_stored_crop = base_crop, base_subtype, stored_crop
                    sid = str(uuid.uuid4())
                    new_version = 1
                    db.execute(
                        "INSERT INTO seasons(id,user_id,plot_id,label,crop_type,version,created_at) VALUES(?,?,?,?,?,1,?)",
                        (sid, uid, pid, clean_slabel, eff_stored_crop, now),
                    )

            latest_row = self._read_latest_record(db, {"records"}, uid, pid, sid)
            prior_events: dict[str, dict] = {}
            profile: dict = {}
            combined_meta: dict = {}
            combined_sources: list[dict] = []
            if latest_row is not None:
                lmeta = validate_field_meta(copy.deepcopy((latest_row["record"].get("metadata") or {}).get("field_meta", {})))
                combined_meta.update(lmeta)
                levals = events_from_record(latest_row["record"], lmeta)
                prior_events.update((ev["event_id"], ev) for ev in levals)
                profile = _merge(profile, without_events(latest_row["record"]))
                combined_sources.extend(copy.deepcopy((latest_row["record"].get("metadata") or {}).get("sources", [])))

            moved_events: list[dict] = []
            moved_raw_inputs: list[str] = []
            pending_updates: list[tuple[dict, list[dict], list[dict]]] = []
            for prow in parsed_pending:
                p_rec = copy.deepcopy(prow["record"])
                p_meta = validate_field_meta(copy.deepcopy((p_rec.get("metadata") or {}).get("field_meta", {})))
                p_events = events_from_record(p_rec, p_meta)
                if event_filter is None:
                    chosen = p_events
                    remaining = []
                else:
                    chosen = [ev for ev in p_events if ev.get("event_id") in event_filter]
                    remaining = [ev for ev in p_events if ev.get("event_id") not in event_filter]
                if not chosen:
                    continue
                chosen_ids = {ev["event_id"] for ev in chosen}
                for key, value in p_meta.items():
                    parts = path_parts(key)
                    if parts and parts[0] == ("field", "events") and parts[1][1] in chosen_ids:
                        combined_meta[key] = copy.deepcopy(value)
                moved_events.extend(chosen)
                combined_sources.extend(copy.deepcopy((p_rec.get("metadata") or {}).get("sources", [])))
                moved_raw_inputs.extend(copy.deepcopy(prow.get("raw_inputs") or []))
                pending_updates.append((prow, chosen, remaining))

            if not moved_events:
                raise RecordError("未找到可归属的农事事件", code="event_not_found", status=404)

            combined_sources = _sources([
                *combined_sources,
                {"kind": "manual", "raw": encode({"assign_pending": record_ids}), "processor": "web_pending_assign", "reviewed": True},
            ])
            all_events, delta, _ = merge_events(list(prior_events.values()), moved_events)
            context = {"plot_name": clean_pname, "season_label": clean_slabel}
            if target_area is not None:
                context["area_mu"] = target_area
            if eff_crop:
                context["crop_type"] = eff_crop
            if eff_sub:
                context["wheat_type"] = eff_sub

            basic_info = {"plot_id": pid, "plot_name": clean_pname}
            if target_area is not None:
                basic_info["area_mu"] = target_area
            season_info = {"season_id": sid, "season_label": clean_slabel}
            if eff_crop:
                season_info["crop_type"] = eff_crop
            if eff_sub:
                season_info["wheat_type"] = eff_sub
            base_record = {**profile, "basic_info": basic_info, "season_info": season_info, "metadata": {}}
            ref_year = season_year(clean_slabel)
            final = validate_record(record_with_events(base_record, all_events), field_meta=combined_meta, default_year=ref_year, tolerant=True)
            final_events = events_from_record(final)
            new_rid = str(uuid.uuid4())
            final["metadata"].update(
                schema_version=3,
                assignment_state="assigned",
                completeness="incomplete" if any(not ev.get("date") for ev in final_events) else "complete",
                field_meta=combined_meta,
                sources=combined_sources,
                record_id=new_rid,
                user_id=uid,
                created_at=now,
                updated_at=now,
                version=new_version,
            )
            payload = {
                "schema_version": 3,
                "record": final,
                "context": context,
                "session_id": "",
                "preview_digest": hashlib.sha256(encode(final).encode()).hexdigest(),
            }
            db.execute(
                "INSERT INTO records(id,user_id,draft_id,plot_id,season_id,data,events,sources,field_meta,raw_inputs,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (new_rid, uid, f"assign-{uuid.uuid4()}", pid, sid, encode(payload), encode(delta), encode(combined_sources), encode(combined_meta), encode(list(dict.fromkeys(moved_raw_inputs))), now),
            )
            for prow, chosen, remaining in pending_updates:
                if not remaining:
                    db.execute("UPDATE pending_records SET resolved_by=? WHERE id=? AND user_id=?", (new_rid, prow["id"], uid))
                else:
                    rem_rec = copy.deepcopy(prow["record"])
                    rem_meta = validate_field_meta(copy.deepcopy((rem_rec.get("metadata") or {}).get("field_meta", {})))
                    for ev in chosen:
                        prefix = f'events[{json.dumps(ev["event_id"], ensure_ascii=False)}]'
                        rem_meta = {k: v for k, v in rem_meta.items() if k != prefix and not k.startswith(prefix + ".")}
                    rem_final = validate_record(record_with_events(rem_rec, remaining), field_meta=rem_meta, tolerant=True)
                    rem_final["metadata"].update(schema_version=3, assignment_state="unassigned", field_meta=rem_meta, updated_at=now)
                    rem_payload = {**prow["data"], "record": rem_final}
                    db.execute(
                        "UPDATE pending_records SET data=?, events=?, field_meta=? WHERE id=? AND user_id=?",
                        (encode(rem_payload), encode(remaining), encode(rem_meta), prow["id"], uid),
                    )
            db.commit()
        return {
            "assigned": True,
            "plot_id": pid,
            "plot_name": clean_pname,
            "season_id": sid,
            "season_label": clean_slabel,
            "record_id": new_rid,
            "moved_events": len(moved_events),
        }

    def delete_pending_records(self, user_id, *, record_ids: list[str], event_ids: list[str] | None = None):
        """Delete whole pending records or selected events within them."""
        uid = str(user_id)
        if not isinstance(record_ids, list) or not record_ids or any(not isinstance(x, str) or not x.strip() for x in record_ids):
            raise RecordError("请选择要删除的待归属记录", code="invalid_payload")
        event_filter: set[str] | None = None
        if event_ids is not None:
            if not isinstance(event_ids, list) or not event_ids or any(not isinstance(x, str) or not x.strip() for x in event_ids):
                raise RecordError("event_ids 必须是非空事件 ID 数组", code="invalid_payload")
            event_filter = {x.strip() for x in event_ids}

        self._ensure_initialized()
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" for _ in record_ids)
            rows = db.execute(
                f"SELECT * FROM pending_records WHERE user_id=? AND id IN ({placeholders}) AND resolved_by IS NULL",
                (uid, *record_ids),
            ).fetchall()
            if len(rows) != len(set(record_ids)):
                raise RecordError("部分待归属记录不存在或已归档", code="pending_conflict", status=409)
            if event_filter is None:
                db.execute(
                    f"DELETE FROM pending_records WHERE user_id=? AND id IN ({placeholders}) AND resolved_by IS NULL",
                    (uid, *record_ids),
                )
                db.commit()
                return {"deleted": True, "deleted_records": len(rows)}

            deleted_events = 0
            deleted_records = 0
            for raw in rows:
                prow = self._record_row(raw)
                p_rec = copy.deepcopy(prow["record"])
                p_meta = validate_field_meta(copy.deepcopy((p_rec.get("metadata") or {}).get("field_meta", {})))
                p_events = events_from_record(p_rec, p_meta)
                removed = [ev for ev in p_events if ev.get("event_id") in event_filter]
                remaining = [ev for ev in p_events if ev.get("event_id") not in event_filter]
                if not removed:
                    continue
                deleted_events += len(removed)
                if not remaining:
                    db.execute("DELETE FROM pending_records WHERE id=? AND user_id=?", (prow["id"], uid))
                    deleted_records += 1
                else:
                    for ev in removed:
                        prefix = f'events[{json.dumps(ev["event_id"], ensure_ascii=False)}]'
                        p_meta = {k: v for k, v in p_meta.items() if k != prefix and not k.startswith(prefix + ".")}
                    rem_final = validate_record(record_with_events(p_rec, remaining), field_meta=p_meta, tolerant=True)
                    rem_final["metadata"].update(schema_version=3, assignment_state="unassigned", field_meta=p_meta, updated_at=now)
                    rem_payload = {**prow["data"], "record": rem_final}
                    db.execute(
                        "UPDATE pending_records SET data=?, events=?, field_meta=? WHERE id=? AND user_id=?",
                        (encode(rem_payload), encode(remaining), encode(p_meta), prow["id"], uid),
                    )
            if deleted_events == 0:
                raise RecordError("目标暂存农事事件不存在", code="event_not_found", status=404)
            db.commit()
        return {"deleted": True, "deleted_events": deleted_events, "deleted_records": deleted_records}

    @staticmethod
    def _query_commit_journal(db, tables: set[str], uid: str, session_id: str,
                              *, since_ts: float | None = None,
                              record_ids: list[str] | None = None) -> list[dict]:
        if db is None or "commit_journal" not in tables:
            return []
        if since_ts is None and record_ids is not None and not record_ids:
            return []
        query = "SELECT * FROM commit_journal WHERE user_id=? AND session_id=? AND reverted_at IS NULL"
        args: list[object] = [uid, session_id]
        filters: list[str] = []
        if since_ts is not None:
            filters.append("created_ts>=?")
            args.append(float(since_ts))
        if record_ids:
            placeholders = ",".join("?" for _ in record_ids)
            filters.append(f"record_id IN ({placeholders})")
            args.extend(record_ids)
        if filters:
            query += " AND (" + " OR ".join(filters) + ")"
        query += " ORDER BY created_ts ASC, rowid ASC"
        return [dict(row) for row in db.execute(query, args).fetchall()]

    def list_session_commits(self, user_id, session_id, *, since_ts: float | None = None,
                             record_ids: list[str] | None = None) -> list[dict]:
        with self._read_tx() as (db, tables):
            return self._query_commit_journal(
                db, tables, str(user_id), session_id,
                since_ts=since_ts, record_ids=record_ids,
            )

    @staticmethod
    def _commit_action_summary(entry: dict) -> str:
        if entry["table_name"] == "pending_records":
            return "暂存农事记录（待归属）"
        if entry.get("created_plot"):
            return "新建地块、作季并保存记录"
        if entry.get("created_season"):
            return "新建作季并保存记录"
        if entry.get("promoted_pending_id"):
            return "归属暂存记录到作季"
        return "保存农事记录"

    def _evaluate_undo_batch(self, db, tables: set[str], uid: str, entries: list[dict]) -> list[dict]:
        ready_record_ids: set[str] = set()
        expected_version_by_season: dict[str, int | None] = {}
        # Each indexed cursor advances only past records already accepted for undo.
        # Keeping its head avoids rescanning the same newer suffix for every entry.
        latest_by_season: dict[str, tuple[sqlite3.Cursor, sqlite3.Row | None]] = {}
        blocked_seasons: set[str] = set()
        evaluated_rev: list[dict] = []

        for entry in reversed(entries):
            table = entry["table_name"]
            rid = entry["record_id"]
            summary = self._commit_action_summary(entry)
            status = "ready"
            conflict_reason: str | None = None

            if table not in {"records", "pending_records"} or table not in tables:
                status = "already_reverted"
            else:
                columns = "rowid,created_at" if table == "records" else "resolved_by"
                row = db.execute(
                    f"SELECT {columns} FROM {table} WHERE id=? AND user_id=?",
                    (rid, uid),
                ).fetchone()
                if row is None:
                    status = "already_reverted"
                elif table == "records":
                    sid = entry.get("season_id")
                    pid = entry.get("plot_id")
                    if not sid or sid in blocked_seasons:
                        status = "conflict"
                        conflict_reason = "该作季在此之后已被其他操作修改，无法自动撤销"
                    else:
                        if sid not in latest_by_season:
                            season = db.execute(
                                "SELECT version FROM seasons WHERE id=? AND user_id=?",
                                (sid, uid),
                            ).fetchone()
                            expected_version_by_season[sid] = season["version"] if season else None
                            cursor = db.execute(
                                "SELECT id,created_at,rowid FROM records WHERE user_id=? AND plot_id=? AND season_id=? "
                                "ORDER BY created_at DESC, rowid DESC",
                                (uid, pid, sid),
                            )
                            latest_by_season[sid] = (cursor, cursor.fetchone())
                        cursor, latest = latest_by_season[sid]
                        has_external_newer = latest is not None and (latest["created_at"], latest["rowid"]) > (
                            row["created_at"], row["rowid"],
                        )
                        current_expected = expected_version_by_season[sid]
                        if current_expected is None or current_expected != entry.get("new_season_version") or has_external_newer:
                            status = "conflict"
                            conflict_reason = "该作季在此之后已被其他操作修改，无法自动撤销"
                            blocked_seasons.add(sid)
                        else:
                            ready_record_ids.add(rid)
                            if latest is not None and latest["id"] == rid:
                                latest_by_season[sid] = (cursor, cursor.fetchone())
                            expected_version_by_season[sid] = (
                                entry["prev_season_version"] if not entry.get("created_season") else 0
                            )
                else:
                    resolved_by = row["resolved_by"]
                    if resolved_by and resolved_by not in ready_record_ids:
                        status = "conflict"
                        conflict_reason = "该暂存记录已归属到地块，无法自动撤销"
                    else:
                        ready_record_ids.add(rid)

            evaluated_rev.append({
                "record_id": rid,
                "table_name": table,
                "plot_id": entry.get("plot_id"),
                "season_id": entry.get("season_id"),
                "plot_name": entry.get("plot_name"),
                "season_label": entry.get("season_label"),
                "crop_type": entry.get("crop_type"),
                "save_mode": "unassigned" if table == "pending_records" else "assigned",
                "action_summary": summary,
                "created_at": entry.get("created_at"),
                "status": status,
                "conflict_reason": conflict_reason,
                "_journal": entry,
            })

        evaluated_rev.reverse()
        return evaluated_rev

    def preview_undo_commits(self, user_id, session_id, *, since_ts: float | None = None,
                             record_ids: list[str] | None = None) -> list[dict]:
        uid = str(user_id)
        with self._read_tx() as (db, tables):
            entries = self._query_commit_journal(
                db, tables, uid, session_id, since_ts=since_ts, record_ids=record_ids,
            )
            if not entries:
                return []
            evaluated = self._evaluate_undo_batch(db, tables, uid, entries)
            return [{k: v for k, v in item.items() if k != "_journal"} for item in evaluated]

    def undo_commits(self, user_id, session_id, *, since_ts: float | None = None,
                     record_ids: list[str] | None = None) -> dict:
        if not self.db_path.is_file():
            return {"reverted": [], "skipped": []}
        self._ensure_initialized()
        uid = str(user_id)
        reverted_at = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            entries = self._query_commit_journal(
                db, tables, uid, session_id, since_ts=since_ts, record_ids=record_ids,
            )
            if not entries:
                db.commit()
                return {"reverted": [], "skipped": []}
            evaluated = self._evaluate_undo_batch(db, tables, uid, entries)
            reverted: list[dict] = []
            skipped: list[dict] = []
            for item in reversed(evaluated):
                public_item = {k: v for k, v in item.items() if k != "_journal"}
                if item["status"] != "ready":
                    if item["status"] != "already_reverted":
                        skipped.append(public_item)
                    continue
                j = item["_journal"]
                table = j["table_name"]
                rid = j["record_id"]
                db.execute(f"DELETE FROM {table} WHERE id=? AND user_id=?", (rid, uid))
                if j.get("promoted_pending_id"):
                    db.execute(
                        "UPDATE pending_records SET resolved_by=NULL WHERE id=? AND user_id=? AND resolved_by=?",
                        (j["promoted_pending_id"], uid, rid),
                    )
                if table == "records":
                    sid = j.get("season_id")
                    pid = j.get("plot_id")
                    if j.get("created_season"):
                        rem_records = db.execute(
                            "SELECT COUNT(*) FROM records WHERE user_id=? AND season_id=?",
                            (uid, sid),
                        ).fetchone()[0]
                        if rem_records == 0:
                            db.execute("DELETE FROM seasons WHERE id=? AND user_id=?", (sid, uid))
                    else:
                        db.execute(
                            "UPDATE seasons SET version=?, crop_type=? WHERE id=? AND user_id=?",
                            (j.get("prev_season_version"), j.get("prev_season_crop_type"), sid, uid),
                        )
                    if j.get("created_plot") and pid:
                        rem_seasons = db.execute(
                            "SELECT COUNT(*) FROM seasons WHERE user_id=? AND plot_id=?",
                            (uid, pid),
                        ).fetchone()[0]
                        rem_recs = db.execute(
                            "SELECT COUNT(*) FROM records WHERE user_id=? AND plot_id=?",
                            (uid, pid),
                        ).fetchone()[0]
                        rem_geoms = 0
                        if "plot_geometries" in tables:
                            rem_geoms = db.execute(
                                "SELECT COUNT(*) FROM plot_geometries WHERE user_id=? AND plot_id=?",
                                (uid, pid),
                            ).fetchone()[0]
                        if rem_seasons == 0 and rem_recs == 0 and rem_geoms == 0:
                            db.execute("DELETE FROM plots WHERE id=? AND user_id=?", (pid, uid))
                    elif j.get("updated_plot_area") and pid:
                        other_seasons = db.execute(
                            "SELECT COUNT(*) FROM seasons WHERE user_id=? AND plot_id=? AND id!=?",
                            (uid, pid, sid),
                        ).fetchone()[0]
                        if other_seasons == 0:
                            db.execute(
                                "UPDATE plots SET area_mu=? WHERE id=? AND user_id=?",
                                (j.get("prev_plot_area_mu"), pid, uid),
                            )
                db.execute(
                    "UPDATE commit_journal SET reverted_at=? WHERE record_id=? AND user_id=?",
                    (reverted_at, rid, uid),
                )
                reverted.append({**public_item, "status": "reverted"})
            db.commit()
        reverted.reverse()
        skipped.reverse()
        return {"reverted": reverted, "skipped": skipped}
