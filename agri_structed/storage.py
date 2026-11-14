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
import uuid
from pathlib import Path

from .schema import BasicInfo, SeasonInfo, SourceReference, crop_identity, season_year
from .validation import (RecordError, bind_event_fields, calculated_view, event_path, events_from_record,
                         field_value, is_measurement, iter_fields, known_field, meaningful, merge_events,
                         normalize_events, optional_questions, path_parts, question_suppressed, record_with_events,
                         resolve_field_issues, validate_fact_model, validate_field_meta, validate_record,
                         validation_warnings, without_events)


PREVIEW_SECONDS = 3600
_DDL_VERSION = 2
_init_lock = threading.Lock()
_initialized_dbs: set[tuple[str, int, int, int]] = set()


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


def _merge(old, new, conflicts=None, path=""):
    if isinstance(old, dict) and isinstance(new, dict):
        result = copy.deepcopy(old)
        for key, value in new.items():
            if value is not None:
                result[key] = _merge(old.get(key), value, conflicts, f"{path}.{key}".strip("."))
        return result
    if isinstance(old, list) and isinstance(new, list):
        return copy.deepcopy(old + [item for item in new if item not in old])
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


LABELS = {
    "basic_info": "地块", "plot_name": "管理分区", "field_location": "位置", "area_mu": "面积（亩）",
    "season_info": "作季", "season_label": "作季名称", "crop_type": "作物", "wheat_type": "小麦亚类", "crop_year": "收获年份", "season_role": "季别", "cropping_system": "种植制度", "variety_name": "品种",
    "tillage_info": "整地", "previous_crop": "前茬", "straw_management": "秸秆处理", "straw_quantity": "秸秆数量",
    "sowing_info": "建植", "planting_method": "种植方式", "nursery_method": "育秧方式", "nursery_sowing_date": "育秧落谷日期", "field_sowing_date": "大田直播日期", "transplanting_date": "移栽日期", "seed_quantity": "播种用量", "seed_quantity_scope": "播量面积范围", "sowing_depth_cm": "播深（cm）", "transplanting_depth_cm": "插秧深度（cm）", "row_spacing_cm": "行距（cm）", "plant_spacing_cm": "穴距（cm）", "plants_per_hill": "每穴株数", "hills_per_sqm": "穴数/平方米", "base_seedlings_wan_per_mu": "基本苗（万株/亩）",
    "water_management": "水浆", "irrigation_mode": "全季灌溉模式", "management_notes": "水浆管理描述",
    "fertilization": "施肥", "irrigation": "灌排", "protection": "植保", "observation": "巡田", "phenology": "生育期", "harvest": "收获", "tillage": "整地作业", "cost": "费用", "sale": "销售",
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
        lines.append(f"| **{cell(LABELS[event['category']])}** | {cell(event.get('date') or event.get('date_raw') or '日期未提供')} |")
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
    def _read_context_rows(db, tables, user_id):
        if db is None or not {"plots", "seasons"} <= tables:
            return {"plots": [], "seasons": []}
        plots = db.execute("SELECT id,name,area_mu FROM plots WHERE user_id=? ORDER BY name", (str(user_id),)).fetchall()
        seasons = db.execute("SELECT id,plot_id,label,crop_type,version FROM seasons WHERE user_id=? ORDER BY label", (str(user_id),)).fetchall()
        rows = [dict(row) for row in seasons]
        for row in rows:
            row["crop_type"], subtype = crop_identity(row["crop_type"])
            if subtype:
                row["wheat_type"] = subtype
        return {"plots": [dict(row) for row in plots], "seasons": rows}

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
    def _resolve_context(state, context, plot_id, season_id):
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
                raise RecordError("面积与已确认地块冲突", code="context_conflict", status=409)
            if old_area is not None:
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
            state = self._read_context_rows(db, tables, str(user_id))
            pid, sid, version = self._resolve_context(state, context, plot_id or basic.get("plot_id"), season_id or season.get("season_id"))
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
        return pid, sid, version, pending, latest_row, base_pending

    def preview(self, user_id, session_id, data, *, context=None, plot_id=None, season_id=None,
                record_id=None, base_preview=None):
        if not user_id or not session_id or not isinstance(data, dict):
            raise RecordError("用户、会话及记录对象不能为空", code="invalid_identity")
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
        pid, sid, version, pending, latest_row, base_pending = self._read_preview_snapshot(
            str(user_id), raw_record, incoming, meta, context, plot_id, season_id, record_id, base_preview
        )
        reference_year = season.get("crop_year") or season_year(context.get("season_label"))
        input_events = events_from_record(raw_record, meta)
        index_offset = len(input_events) if "events" in incoming else 0
        input_events.extend(incoming.get("events", []))
        input_record = validate_record(without_events(raw_record), exclude_unset=True, field_meta=meta, default_year=reference_year, tolerant=True)
        reported_profile.update({key: value for key, value in input_record.items()
                                 if key not in {"basic_info", "season_info", "metadata"}})
        if (not meaningful(input_record) and not input_events and not incoming.get("raw_inputs")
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
        warnings = [*conflicts, *validation_warnings(meta)]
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
        snapshot["digest"] = _digest(snapshot)
        snapshot["markdown"] = _markdown(snapshot)
        return snapshot

    def commit(self, user_id, session_id, preview, *, confirmed=False, acknowledge_warnings=False,
               allow_duplicate=False):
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
        now, rid = _now(), str(uuid.uuid4())
        assigned = preview["save_mode"] == "assigned"
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for table in ("records", "pending_records"):
                saved = db.execute(f"SELECT * FROM {table} WHERE draft_id=? AND user_id=?", (preview["id"], str(user_id))).fetchone()
                if saved:
                    db.commit()
                    return self._record_row(saved)
            pending_id = preview.get("pending_record_id")
            if pending_id:
                pending = db.execute("SELECT * FROM pending_records WHERE id=? AND user_id=?", (pending_id, str(user_id))).fetchone()
                if not pending or pending["resolved_by"]:
                    raise RecordError("待归属记录已被其他提交处理，请重新预览", code="pending_conflict", status=409)
            pid, sid = preview["plot_id"], preview["season_id"]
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
                crop, subtype = record["season_info"]["crop_type"], record["season_info"].get("wheat_type")
                if season:
                    old_crop, old_subtype = crop_identity(season["crop_type"])
                    if old_crop and old_crop != crop or old_subtype and subtype and old_subtype != subtype:
                        raise RecordError("作季作物与既有档案冲突", code="season_conflict", status=409)
                sid = season["id"] if season else str(uuid.uuid4())
                if not plot:
                    db.execute("INSERT INTO plots VALUES(?,?,?,?,?)", (pid, str(user_id), context["plot_name"], area, now))
                elif plot["area_mu"] is None and area is not None:
                    db.execute("UPDATE plots SET area_mu=? WHERE id=?", (area, pid))
                stored_crop = "winter_wheat" if subtype == "winter" else "spring_wheat" if subtype == "spring" else crop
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
            db.commit()
        return self.get_record(str(user_id), rid)
