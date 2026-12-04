"""事实校验、字段路径绑定、事件对齐、可选追问与计算视图；保存完整性不靠填满所有字段。"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from typing import Any

from pydantic import ValidationError

from .schema import (AgriRecord, CostItem, FertilizationItem, HarvestItem, InputShapeError, Measurement,
                     PhenologyItem, ProtectionItem, SalesItem, ScoutingItem, TillageOperation, WaterItem,
                     date_value, standard_measurement)


_KEY = r"[A-Za-z_]\w*"
_SEGMENT = rf"(?:{_KEY}|\d+)"
_BRACKET = r'\[(?:[^\[\]"]+|"(?:[^"\\]|\\.)*")\]'
_PATH = re.compile(rf"{_KEY}(?:{_BRACKET})?(?:\.{_SEGMENT}(?:{_BRACKET})?)*")
_PART = re.compile(rf'\[(?P<quoted>"(?:[^"\\]|\\.)*")\]|\[(?P<bare>[^\[\]"]+)\]|(?:\.(?P<dot_index>\d+))|(?:\.?(?P<key>{_KEY}))')

SECTIONS = {
    "tillage": ("tillage_info", "operations"),
    "fertilization": ("fertilization_records",),
    "irrigation": ("water_management", "records"),
    "protection": ("plant_protection_records",),
    "observation": ("scouting_records",),
    "phenology": ("phenology_records",),
    "harvest": ("harvest_records",),
    "cost": ("economics_info", "cost_records"),
    "sale": ("economics_info", "sales_records"),
}
MODELS = dict(zip(SECTIONS, (TillageOperation, FertilizationItem, WaterItem, ProtectionItem,
                            ScoutingItem, PhenologyItem, HarvestItem, CostItem, SalesItem)))
CONTROLS = {"category", "intent", "target_event_id"}


def path_parts(path: str) -> tuple[tuple[str, Any], ...]:
    if not isinstance(path, str) or not _PATH.fullmatch(path):
        raise ValueError("字段状态路径无效")
    parts = []
    for match in _PART.finditer(path):
        if match["key"]:
            parts.append(("field", match["key"]))
        elif match["dot_index"] is not None:
            parts.append(("index", int(match["dot_index"])))
        elif match["quoted"] is not None:
            identifier = json.loads(match["quoted"])
            if not identifier.strip():
                raise ValueError("事件标识不能为空")
            parts.append(("event", identifier))
        elif match["bare"] is not None:
            bare = match["bare"]
            if bare.isdigit():
                parts.append(("index", int(bare)))
            else:
                parts.append(("event", bare))
    if parts and parts[0] == ("field", "record"):
        parts.pop(0)
    if not parts:
        raise ValueError("字段状态路径不能为空")
    return tuple(parts)


def field_path(parts: tuple[tuple[str, Any], ...]) -> str:
    result = ""
    for kind, value in parts:
        if kind == "field":
            result += ("." if result else "") + value
        elif kind == "index":
            result += f"[{value}]"
        else:
            result += "[" + json.dumps(value, ensure_ascii=False) + "]"
    return result


def event_path(identifier: str, field: str | None = None) -> str:
    prefix = "events[" + json.dumps(identifier, ensure_ascii=False) + "]"
    return prefix + "." + field if field else prefix


def parent_paths(path: str):
    parts = path_parts(path)
    minimum = 2 if parts[0] == ("field", "events") else 1
    for length in range(len(parts), minimum - 1, -1):
        yield field_path(parts[:length])


def field_value(value: Any, path: str, default=None):
    current = value
    for kind, part in path_parts(path):
        if isinstance(current, dict):
            if part not in current:
                return default
            current = current[part]
        elif isinstance(current, list) and kind == "index":
            current = current[part] if part < len(current) else default
        elif isinstance(current, list) and kind == "event":
            current = next((item for item in current if isinstance(item, dict) and item.get("event_id") == part), default)
        else:
            return None
    return current


def iter_fields(value: Any, location=(), path="", *, skip=frozenset({"metadata"})):
    """依次给出业务位置、稳定路径、父容器和键；允许调用者移除当前字段。"""
    if isinstance(value, dict):
        items = list(value.items())
        if value.get("event_id"):
            path = event_path(value["event_id"])
    elif isinstance(value, list):
        items = enumerate(value)
    else:
        return
    for key, child in items:
        if key in skip:
            continue
        position = (*location, key)
        child_path = f"{path}[{key}]" if isinstance(key, int) else f"{path}.{key}".strip(".")
        yield position, child_path, value, key
        yield from iter_fields(child, position, child_path, skip=skip)


def indexed_path(location) -> str:
    return field_path(tuple(("index" if isinstance(part, int) else "field", part) for part in location))


def bind_field_paths(field_meta: dict, references: dict, roots: set) -> dict:
    result = {}
    for path, info in field_meta.items():
        parts = path_parts(path)
        if parts[0] == ("field", "events") and (len(parts) < 2 or parts[1][0] not in {"index", "event"}):
            raise ValueError("事件字段状态必须绑定事件标识")
        position = next((i for i, (kind, _) in enumerate(parts) if kind in {"index", "event"}), None)
        if position is not None and parts[:position] in roots:
            prefix = parts[:position + 1]
            if parts[0] != ("field", "events") or parts[position][0] == "index":
                if prefix not in references:
                    raise ValueError("字段状态引用的输入事件不存在")
                identifier = references[prefix]
                if not isinstance(identifier, str) or not identifier.strip():
                    raise ValueError("事件标识不能为空")
                parts = (("field", "events"), ("event", identifier), *parts[position + 1:])
        canonical = field_path(parts)
        if canonical in result and result[canonical] != info:
            raise ValueError("同一字段的状态存在冲突")
        result[canonical] = copy.deepcopy(info)
    return result


def bind_event_fields(field_meta: dict, events: list[dict]) -> dict:
    root = (("field", "events"),)
    references = {(*root, ("index", index)): event.get("event_id") for index, event in enumerate(events)}
    return bind_field_paths(field_meta, references, {root})


class RecordError(ValueError):
    def __init__(self, message: str, *, code="invalid_record", status=422, details=None):
        super().__init__(message)
        self.message, self.code, self.status, self.details = message, code, status, details or {}


def meaningful(value: Any) -> bool:
    if isinstance(value, dict):
        return any(meaningful(child) for key, child in value.items()
                   if key not in {"event_id", "source_ids", "metadata", "basis", "schema_version"})
    if isinstance(value, list):
        return any(meaningful(child) for child in value)
    return value is not None and value != "" and value not in ("unknown", "未知", "未记录")


def is_measurement(value: Any) -> bool:
    return isinstance(value, dict) and "basis" in value and ("value" in value or "raw" in value)


def known_field(value: Any) -> bool:
    return value.get("value") is not None if isinstance(value, dict) and "basis" in value else meaningful(value)


def raw_text(value: Any) -> str:
    raw = value.get("raw") if isinstance(value, dict) else value
    return raw if isinstance(raw, str) else json.dumps(value, ensure_ascii=False, allow_nan=False)


def record_issue(meta: dict, path: str, value: Any, message: str, *, code="invalid_value"):
    raw = raw_text(value)
    previous = meta.get(path, {})
    meta[path] = {**previous, "state": "unknown", "raw": raw, "value": None,
                  "source": previous.get("source") or "farmer_reported",
                  "issue": {"code": code, "raw": raw, "message": message}}


def resolve_field_issues(value: Any, meta: dict, path=""):
    for _, field, parent, key in iter_fields(value, path=path):
        child, info = parent[key], meta.get(field, {})
        if info.get("issue") and known_field(child):
            info.pop("issue")
            info.update(state="known", value=copy.deepcopy(child), raw=raw_text(child))


def validation_warnings(meta: dict) -> list[dict]:
    return [{"field": path, "code": info["issue"]["code"],
             "message": f"{path}：原述“{info['issue']['raw']}”未作为标准事实采纳：{info['issue']['message']}，请核对。"}
            for path, info in meta.items() if info.get("issue")]


def validate_fact_model(model, value: dict, meta: dict, *, path="", tolerant=False, exclude_unset=True, context=None):
    """一次隔离全部可恢复字段，再校验；载荷形态和模型整体约束仍严格拒绝。"""
    candidate = copy.deepcopy(value)
    recoverable = {"value_error", "greater_than", "greater_than_equal", "less_than", "less_than_equal",
                   "float_parsing", "int_parsing", "int_from_float"}
    protected = {"event_id", "plot_id", "season_id", "parent_season_id", "source_ids"}
    try:
        checked = model.model_validate(candidate, context=context)
    except ValidationError as exc:
        if not tolerant:
            raise
        fields = {location: (field, parent, key) for location, field, parent, key in iter_fields(candidate, path=path, skip=())}
        for error in exc.errors(include_url=False):
            location = error["loc"]
            if not location or error["type"] not in recoverable or location[-1] in protected or location not in fields:
                raise
            field, parent, key = fields[location]
            if not isinstance(parent, dict) or isinstance(error.get("ctx", {}).get("error"), InputShapeError):
                raise
            if key not in parent:
                continue
            rejected = parent[key]
            if isinstance(rejected, list) or isinstance(rejected, dict) and not rejected.keys() <= Measurement.model_fields.keys():
                raise
            record_issue(meta, field, parent.pop(key), error["msg"])
        checked = model.model_validate(candidate, context=context)
    return checked.model_dump(mode="json", exclude_unset=exclude_unset)


def validate_field_meta(value: Any) -> dict:
    if not isinstance(value, dict):
        raise RecordError("字段状态必须是对象")
    result = {}
    allowed = {"state", "raw", "precision", "source", "reference_date", "value", "basis", "issue"}
    for path, meta in value.items():
        try:
            canonical = field_path(path_parts(path))
        except ValueError as exc:
            raise RecordError("字段状态路径无效") from exc
        if not isinstance(meta, dict) or set(meta) - allowed:
            raise RecordError("字段状态属性无效")
        if meta.get("state", "known") not in {"known", "unknown", "unrecorded", "not_implemented"}:
            raise RecordError("字段状态无效")
        if meta.get("basis", "unknown") not in {"per_mu", "total", "unknown"}:
            raise RecordError("数量基准无效")
        if "issue" in meta:
            issue = meta["issue"]
            if not isinstance(issue, dict) or set(issue) != {"code", "raw", "message"} or any(not isinstance(child, str) for child in issue.values()):
                raise RecordError("字段核对问题无效")
        if canonical in result and result[canonical] != meta:
            raise RecordError("同一字段的状态存在冲突")
        result[canonical] = copy.deepcopy(meta)
    return result


def normalize_dates(data: dict, meta: dict, *, year=None, reference_date=None, tolerant=False) -> dict:
    result = copy.deepcopy(data)
    season = result.get("season_info") or {}
    winter = season.get("crop_type") == "wheat" and season.get("wheat_type") == "winter"

    for _, path, parent, key in iter_fields(result):
        if not isinstance(key, str) or not (key.endswith("_date") or key == "date"):
            continue
        child = parent[key]
        if child is None or child == "":
            continue
        supplied = meta.get(path, meta.get(f"record.{path}", {}))
        try:
            if supplied.get("state") in {"unknown", "unrecorded", "not_implemented"} and supplied.get("precision") != "day" and supplied.get("raw") == child:
                date_value(child)
                parsed, raw, precision = None, str(child), supplied.get("precision", "unknown")
            else:
                month = re.match(r"(\d{1,2})月", child) if isinstance(child, str) else None
                chosen_year = year - 1 if winter and year and month and int(month[1]) >= 8 else year
                parsed, raw, precision = date_value(child, year=chosen_year, reference_date=reference_date)
        except (ValueError, TypeError) as exc:
            if not tolerant or not isinstance(child, str):
                raise
            record_issue(meta, path, child, str(exc), code="invalid_date")
            parent.pop(key)
            continue
        parent[key] = parsed
        if raw:
            if parsed and supplied.get("value") == parsed and supplied.get("raw") and str(child) == parsed:
                raw, precision = supplied["raw"], supplied.get("precision", precision)
            source = supplied.get("source") or ("relative_date" if precision == "relative" and parsed else "context_year" if parsed and not re.search(r"\d{4}[-/.年]", raw) else "farmer_reported")
            if source == "unknown" and parsed:
                source = "farmer_reported"
            meta[path] = {**supplied, "raw": raw, "value": parsed, "precision": precision,
                          "state": "known" if parsed else supplied.get("state", "unknown"), "source": source}
            if key == "date" and "date_raw" not in parent:
                parent["date_raw"] = raw if parsed is None or raw != parsed else None
    return result


def validate_record(data: dict, *, exclude_unset=False, field_meta=None, default_year=None, reference_date=None, tolerant=False) -> dict:
    if not isinstance(data, dict):
        raise RecordError("农事记录必须是对象")
    meta = validate_field_meta(field_meta if field_meta is not None else (data.get("metadata") or {}).get("field_meta", {}))
    year = default_year or (data.get("season_info") or {}).get("crop_year")
    try:
        normalized = normalize_dates(data, meta, year=year, reference_date=reference_date, tolerant=tolerant)
        season = normalized.get("season_info") or {}
        context = {"crop_type": season.get("crop_type")} if isinstance(season, dict) else None
        record = validate_fact_model(AgriRecord, normalized, meta, tolerant=tolerant,
                                     exclude_unset=exclude_unset, context=context)
    except (ValidationError, ValueError, TypeError) as exc:
        raise RecordError(f"农事记录校验失败：{exc}") from exc
    record.setdefault("metadata", {})["field_meta"] = meta
    if field_meta is not None:
        field_meta.update(meta)
    sowing = record.get("sowing_info") or {}
    nursery, direct, transplant = (sowing.get(key) for key in ("nursery_sowing_date", "field_sowing_date", "transplanting_date"))
    if nursery and transplant and transplant < nursery:
        raise RecordError("移栽日期不能早于育秧落谷日期")
    dates = [value for value in (nursery, direct, transplant) if value]
    for harvest in record.get("harvest_records", []):
        if harvest.get("date") and dates and harvest["date"] < max(dates):
            raise RecordError("收获日期不能早于本季建植日期")
    for event in iter_events(record):
        if event.get("date") and event.get("end_date") and event["end_date"] < event["date"]:
            raise RecordError("作业结束日期不能早于开始日期")
    return record


def iter_events(record: dict):
    for parts in SECTIONS.values():
        node = record
        for part in parts[:-1]:
            node = node.get(part) or {}
        yield from node.get(parts[-1]) or []


def events_from_record(record: dict, field_meta: dict | None = None) -> list[dict]:
    result, references = [], {}
    for category, parts in SECTIONS.items():
        rows = field_value(record, indexed_path(parts), [])
        if not isinstance(rows, list):
            raise RecordError("农事明细必须是对象数组", code="invalid_events")
        prefix = tuple(("field", part) for part in parts)
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise RecordError("农事明细必须是对象数组", code="invalid_events")
            event = copy.deepcopy(row)
            if event.get("event_id") is None:
                event["event_id"] = str(uuid.uuid4())
            if not isinstance(event["event_id"], str) or not event["event_id"].strip():
                raise RecordError("事件标识必须是非空文本", code="invalid_events")
            if field_meta is not None:
                references[(*prefix, ("index", index))] = event["event_id"]
                references[(*prefix, ("event", event["event_id"]))] = event["event_id"]
            if category == "cost" and "category" in event:
                event["cost_category"] = event.pop("category")
            result.append({**event, "category": category})
    if field_meta is not None:
        roots = {tuple(("field", part) for part in parts) for parts in SECTIONS.values()}
        try:
            bound = bind_field_paths(field_meta, references, roots)
        except ValueError as exc:
            raise RecordError(str(exc), code="invalid_events") from exc
        field_meta.clear()
        field_meta.update(bound)
    return result


def without_events(record: dict) -> dict:
    result = copy.deepcopy(record)
    for parts in SECTIONS.values():
        parent = field_value(result, indexed_path(parts[:-1]), {}) if len(parts) > 1 else result
        if not isinstance(parent, dict):
            raise RecordError("农事分组必须是对象", code="invalid_events")
        parent.pop(parts[-1], None)
    return result


def normalize_events(value, field_meta: dict, *, default_year=None,
                     crop_type=None, wheat_type=None, index_offset=0, inherited_meta=None, tolerant=False) -> list[dict]:
    if not isinstance(value, list):
        raise RecordError("农事事件必须是数组", code="invalid_events")
    converted = []
    controls = []
    for raw in value:
        if not isinstance(raw, dict):
            raise RecordError("农事事件必须是对象", code="invalid_events")
        category = raw.get("category")
        if not isinstance(category, str) or category not in MODELS:
            raise RecordError("农事事件类别无效", code="invalid_events")
        intent = raw.get("intent", "add")
        if not isinstance(intent, str) or intent not in {"add", "supplement", "correct"}:
            raise RecordError("事件意图仅支持 add、supplement、correct", code="invalid_events")
        target = raw.get("target_event_id")
        event = {key: child for key, child in raw.items() if key not in CONTROLS}
        if category == "cost" and "cost_category" in event:
            event["category"] = event.pop("cost_category")
        if intent != "add":
            target = target or event.get("event_id")
            if not isinstance(target, str) or not target.strip():
                raise RecordError("补充或纠错必须提供目标事件标识，请先读取历史记录", code="event_target_required")
            if event.get("event_id") and event["event_id"] != target:
                raise RecordError("目标事件标识与事件标识冲突", code="invalid_events")
            event["event_id"] = target
        elif target is not None:
            raise RecordError("新增事件不能同时指定修改目标", code="invalid_events")
        if event.get("event_id") is None:
            event["event_id"] = str(uuid.uuid4())
        if not isinstance(event["event_id"], str) or not event["event_id"].strip():
            raise RecordError("事件标识必须是非空文本", code="invalid_events")
        converted.append(event)
        controls.append({"category": category, "intent": intent, **({"target_event_id": target} if target else {})})
    try:
        current_meta = bind_event_fields(field_meta, converted[index_offset:])
        field_meta.clear()
        field_meta.update(copy.deepcopy(inherited_meta or {}))
        field_meta.update(current_meta)
        for event, control in zip(converted, controls):
            for key, value in event.items():
                path = event_path(event["event_id"], key)
                if value is None and control["intent"] == "correct":
                    for previous in list(field_meta):
                        if path in parent_paths(previous):
                            field_meta.pop(previous)
                    field_meta[path] = {"state": "unknown", "raw": "用户明确清空", "source": "farmer_reported", "value": None}
                elif value is not None and (key == "date" or key.endswith("_date")):
                    previous = field_meta.get(path, {})
                    if path not in current_meta and (control["intent"] == "correct" or value not in (previous.get("value"), previous.get("raw"))):
                        field_meta.pop(path, None)
        normalized = normalize_dates({"season_info": {"crop_type": crop_type, "wheat_type": wheat_type}, "events": converted},
                                     field_meta, year=default_year, tolerant=tolerant)["events"]
        result = []
        for event, control in zip(normalized, controls):
            model = MODELS[control["category"]]
            # 局部补丁只补齐缺失的必需项；合并原事件后执行完整校验。
            required = {name: "待核实" for name, field in model.model_fields.items()
                        if control["intent"] != "add" and field.is_required() and name not in event}
            checked = validate_fact_model(model, {**required, **event}, field_meta,
                                          path=event_path(event["event_id"]), tolerant=tolerant, context={"crop_type": crop_type})
            for key in required:
                checked.pop(key, None)
            resolve_field_issues(checked, field_meta, event_path(event["event_id"]))
            if control["category"] == "phenology" and checked.get("stage") is not None:
                path = event_path(event["event_id"], "stage")
                if path not in current_meta:
                    field_meta[path] = {**field_meta.get(path, {}), "state": "known", "raw": checked["stage"],
                                        "value": checked["stage"], "source": "farmer_reported"}
            if control["category"] == "cost" and "category" in checked:
                checked["cost_category"] = checked.pop("category")
            result.append({**checked, **control})
        return result
    except (ValidationError, ValueError, TypeError) as exc:
        raise RecordError(f"事件校验失败：{exc}", code="invalid_events") from exc


def event_signature(event: dict) -> str:
    ignored = CONTROLS | {"event_id", "source_ids"}

    def prune(value):
        if isinstance(value, dict):
            return {key: prune(child) for key, child in value.items() if key not in ignored and child not in (None, "", [])}
        if isinstance(value, list):
            return [prune(child) for child in value]
        return value

    value = prune(event)
    value["category"] = event.get("category")
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _patch(old, new, *, correct=False, path=""):
    result = copy.deepcopy(old)
    for key, value in new.items():
        if key in CONTROLS or key == "event_id":
            continue
        previous = result.get(key)
        if key == "source_ids":
            result[key] = list(dict.fromkeys([*(previous or []), *(value or [])]))
        elif isinstance(value, dict) and isinstance(previous, dict):
            result[key] = _patch(previous, value, correct=correct, path=f"{path}{key}.")
        elif key == "date_raw" and new.get("date") is not None:
            result[key] = copy.deepcopy(value)
        elif key == "notes" and previous and value and not correct:
            result[key] = previous if previous == value else previous + "\n" + value
        elif correct or not meaningful(previous) or previous == value:
            if correct or value is not None:
                result[key] = copy.deepcopy(value)
        elif value is not None:
            raise RecordError(f"补充内容与原值冲突：{path}{key}；确为纠错时请使用 correct", code="event_conflict", status=409)
    return result


def merge_events(previous: list[dict], incoming: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    merged, changed, duplicates = copy.deepcopy(previous), [], []
    for raw in incoming:
        event = copy.deepcopy(raw)
        category, intent = event["category"], event.get("intent", "add")
        identifier = event.get("target_event_id") or event.get("event_id") or str(uuid.uuid4())
        matches = [index for index, old in enumerate(merged) if old.get("event_id") == identifier]
        if len(matches) > 1:
            raise RecordError("历史事件标识重复，需要先核对", code="ambiguous_event", status=409)
        if intent != "add":
            if not matches or merged[matches[0]]["category"] != category:
                raise RecordError("目标事件不存在或类别不符", code="event_not_found", status=404)
            index = matches[0]
            event = {**_patch(merged[index], event, correct=intent == "correct"), "category": category, "event_id": identifier}
            merged[index] = event
        elif matches:
            if event_signature(merged[matches[0]]) != event_signature(event):
                raise RecordError("已有事件不能作为新增覆盖，请明确使用 supplement 或 correct", code="event_conflict", status=409)
            continue
        else:
            event = {key: value for key, value in event.items() if key not in CONTROLS}
            event.update(category=category, event_id=identifier)
            duplicate = next((old for old in merged if event_signature(old) == event_signature(event)), None)
            if duplicate:
                duplicates.append({"event_id": identifier, "existing_event_id": duplicate["event_id"], "category": category, "date": event.get("date")})
            merged.append(event)
        changed.append({**copy.deepcopy(event), "intent": intent})
    return merged, changed, duplicates


def record_with_events(record: dict, events: list[dict]) -> dict:
    result = without_events(record)
    for category, parts in SECTIONS.items():
        parent = result
        for part in parts[:-1]:
            parent = parent.setdefault(part, {})
        parent[parts[-1]] = []
        for event in events:
            if event["category"] != category:
                continue
            row = {key: value for key, value in event.items() if key in MODELS[category].model_fields and key != "category"}
            if category == "cost":
                row["category"] = event.get("cost_category")
            parent[parts[-1]].append(row)
    return result


def question_suppressed(field_meta: dict, path: str) -> bool:
    return any(field_meta.get(parent, {}).get("state") in {"unknown", "unrecorded", "not_implemented"}
               and field_meta[parent].get("source") not in (None, "unknown")
               for parent in parent_paths(path))


def optional_questions(events: list[dict], field_meta: dict) -> list[dict]:
    questions = []

    def ask(eid, subpath, message):
        path = event_path(eid, subpath)
        if question_suppressed(field_meta, path):
            return
        questions.append({"field": path, "event_id": eid, "message": message, "required": False})

    for event in events:
        category = event["category"]
        eid = event.get("event_id")
        if not isinstance(eid, str) or not eid.strip():
            raise RecordError("追问必须绑定事件标识", code="invalid_events")
        if category == "fertilization":
            if not event.get("fertilizer_name"):
                ask(eid, "fertilizer_name", "这次用的是什么肥料？不记得也可以先保存。")
            if not meaningful(event.get("quantity")):
                ask(eid, "quantity", "这次大概用了多少肥料？可以稍后补充。")
        if category == "protection" and not event.get("pesticide_name"):
            ask(eid, "pesticide_name", "这次用的是什么药剂？不记得可以先保存。")
        for key in ("quantity", "dosage", "water_quantity", "amount"):
            quantity = event.get(key)
            if isinstance(quantity, dict) and meaningful(quantity):
                if not quantity.get("unit"):
                    ask(eid, f"{key}.unit", "这个用量的单位是什么？不明确时先保留原述。")
                elif quantity.get("basis", "unknown") == "unknown":
                    ask(eid, f"{key}.basis", "这个数量是每亩用量还是本次总量？不回答也能保存，暂不计算亩用量。")
    return questions


def calculated_view(record: dict) -> dict:
    """全部结果由唯一事实计算，不作为可独立修改的第二份档案。"""
    result = {"measurements": {}, "nutrients": {}}
    area = (record.get("basic_info") or {}).get("area_mu")
    meta = (record.get("metadata") or {}).get("field_meta", {})

    for location, path, parent, key in iter_fields(record):
        value = parent[key]
        if not is_measurement(value):
            continue
        conversion_area = area
        if location == ("sowing_info", "seed_quantity"):
            sowing = record.get("sowing_info") or {}
            if sowing.get("seed_quantity_scope") != "main_field" and (record.get("season_info") or {}).get("crop_type") != "wheat" and "直播" not in str(sowing.get("planting_method") or ""):
                conversion_area = None
        elif location[0] == "harvest_records" and key == "quantity":
            conversion_area = parent.get("harvested_area_mu")
        converted = standard_measurement(value, area_mu=conversion_area)
        if converted is not None:
            if meta.get(path, meta.get(indexed_path(location), {})).get("precision") == "approximate":
                converted["precision"] = "approximate"
            result["measurements"][indexed_path(location)] = converted
    for index, item in enumerate(record.get("fertilization_records", [])):
        standard = result["measurements"].get(f"fertilization_records[{index}].quantity")
        if item.get("npk_ratio") and standard and standard["unit"] == "kg" and standard["basis"] == "per_mu":
            result["nutrients"][item.get("event_id")] = {key: standard["value"] * float(part) / 100
                for key, part in zip(("n_kg_per_mu", "p2o5_kg_per_mu", "k2o_kg_per_mu"), item["npk_ratio"].split("-"))}
    sowing = record.get("sowing_info") or {}
    row, plant = sowing.get("row_spacing_cm"), sowing.get("plant_spacing_cm")
    hills = sowing.get("hills_per_sqm")
    if hills is None and row and plant:
        hills = 10000 / (row * plant)
        result["hills_per_sqm"] = hills
    if hills is not None and sowing.get("plants_per_hill") is not None:
        result["base_seedlings_wan_per_mu"] = hills * sowing["plants_per_hill"] / 15
    return result
