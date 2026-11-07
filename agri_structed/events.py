
from __future__ import annotations

import copy
import hashlib
import json
import uuid

from pydantic import ValidationError

from .field_state import bind_event_fields, bind_field_paths, event_path, field_value, indexed_path, parent_paths
from .schema import (CostItem, FertilizationItem, HarvestItem, PhenologyItem,
                     ProtectionItem, SalesItem, ScoutingItem, TillageOperation, WaterItem)
from .validation import RecordError, meaningful, normalize_dates, resolve_field_issues, validate_fact_model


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
