
from __future__ import annotations

import copy
import hashlib
import json
import uuid

from pydantic import ValidationError

from .field_state import bind_event_fields, event_path, field_path, path_parts
from .schema import (CostItem, FertilizationItem, HarvestItem, PhenologyItem,
                     ProtectionItem, SalesItem, ScoutingItem, TillageOperation, WaterItem)
from .validation import RecordError, meaningful, normalize_dates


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


def events_from_record(record: dict, field_meta: dict | None = None) -> list[dict]:
    result = []
    for category, parts in SECTIONS.items():
        rows = record
        for part in parts:
            if not isinstance(rows, dict):
                raise RecordError("农事分组必须是对象", code="invalid_events")
            if part not in rows:
                rows = []
                break
            rows = rows[part]
        if not isinstance(rows, list):
            raise RecordError("农事明细必须是对象数组", code="invalid_events")
        if isinstance(rows, list):
            for index, row in enumerate(rows):
                if not isinstance(row, dict):
                    raise RecordError("农事明细必须是对象数组", code="invalid_events")
                event = copy.deepcopy(row)
                if event.get("event_id") is None:
                    event["event_id"] = str(uuid.uuid4())
                if not isinstance(event["event_id"], str) or not event["event_id"].strip():
                    raise RecordError("事件标识必须是非空文本", code="invalid_events")
                if field_meta is not None:
                    prefix = tuple(("field", part) for part in parts)
                    for path, info in list(field_meta.items()):
                        tokens = path_parts(path)
                        if tokens[:len(prefix)] != prefix or len(tokens) <= len(prefix):
                            continue
                        position = tokens[len(prefix)]
                        if position not in {("index", index), ("event", event["event_id"])}:
                            continue
                        target = field_path((("field", "events"), ("event", event["event_id"]), *tokens[len(prefix) + 1:]))
                        if target in field_meta and field_meta[target] != info:
                            raise RecordError("同一字段的状态存在冲突")
                        field_meta.pop(path)
                        field_meta[target] = copy.deepcopy(info)
                if category == "cost" and "category" in event:
                    event["cost_category"] = event.pop("category")
                result.append({**event, "category": category})
    if field_meta is not None:
        prefixes = [tuple(("field", part) for part in parts) for parts in SECTIONS.values()]
        for path in field_meta:
            tokens = path_parts(path)
            if any(tokens[:len(prefix)] == prefix and len(tokens) > len(prefix)
                   and tokens[len(prefix)][0] in {"index", "event"} for prefix in prefixes):
                raise RecordError("字段状态引用的输入事件不存在", code="invalid_events")
    return result


def without_events(record: dict) -> dict:
    result = copy.deepcopy(record)
    for parts in SECTIONS.values():
        parent = result
        for part in parts[:-1]:
            if part not in parent:
                parent = None
                break
            parent = parent[part]
            if not isinstance(parent, dict):
                raise RecordError("农事分组必须是对象", code="invalid_events")
        if parent is not None:
            parent.pop(parts[-1], None)
    return result


def normalize_events(value, field_meta: dict, *, default_year=None,
                     crop_type=None, wheat_type=None, index_offset=0, inherited_meta=None) -> list[dict]:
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
        for event, control in zip(converted, controls):
            for key, value in event.items():
                if value is None or not (key == "date" or key.endswith("_date")):
                    continue
                path = event_path(event["event_id"], key)
                previous = field_meta.get(path, {})
                if path not in current_meta and (control["intent"] == "correct" or value not in (previous.get("value"), previous.get("raw"))):
                    field_meta.pop(path, None)
        field_meta.update(current_meta)
        normalized = normalize_dates({"season_info": {"crop_type": crop_type, "wheat_type": wheat_type}, "events": converted},
                                     field_meta, year=default_year)["events"]
        result = []
        for event, control in zip(normalized, controls):
            model = MODELS[control["category"]]
            # 修改是局部补丁，类型约束在与原事件合并后完整检查。
            if control["intent"] != "add":
                extras = set(event) - set(model.model_fields)
                if extras:
                    raise ValueError("修改含未知字段：" + ",".join(sorted(extras)))
                required = {name: "待核实" for name, field in model.model_fields.items() if field.is_required() and name not in event}
                checked = model.model_validate({**required, **event}).model_dump(mode="json", exclude_unset=True)
                for key in required:
                    checked.pop(key, None)
            else:
                checked = model.model_validate(event).model_dump(mode="json", exclude_unset=True)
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
