"""事实校验、可选追问与计算视图；保存完整性不靠填满所有字段。"""
from __future__ import annotations

import copy
import re
from typing import Any

from pydantic import ValidationError

from .field_state import event_path, field_path, parent_paths, path_parts
from .parsing import date_value, standard_measurement
from .schema import AgriRecord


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


def validate_field_meta(value: Any) -> dict:
    if not isinstance(value, dict):
        raise RecordError("字段状态必须是对象")
    result = {}
    allowed = {"state", "raw", "precision", "source", "reference_date", "value", "basis"}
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
        if canonical in result and result[canonical] != meta:
            raise RecordError("同一字段的状态存在冲突")
        result[canonical] = copy.deepcopy(meta)
    return result


def normalize_dates(data: dict, meta: dict, *, year=None, reference_date=None) -> dict:
    result = copy.deepcopy(data)
    season = result.get("season_info") or {}
    winter = season.get("crop_type") == "wheat" and season.get("wheat_type") == "winter"

    def walk(value, path=""):
        if isinstance(value, dict):
            if value.get("event_id") is not None:
                path = event_path(value["event_id"])
            for key, child in list(value.items()):
                child_path = f"{path}.{key}".strip(".")
                if key == "metadata":
                    continue
                if key.endswith("_date") or key == "date":
                    if child is None or child == "":
                        continue
                    supplied = meta.get(child_path, meta.get(f"record.{child_path}", {}))
                    if supplied.get("state") in {"unknown", "unrecorded", "not_implemented"} and supplied.get("precision") != "day" and supplied.get("raw") == child:
                        parsed, raw, precision = None, str(child), supplied.get("precision", "unknown")
                    else:
                        chosen_year = year
                        month = re.match(r"(\d{1,2})月", child) if isinstance(child, str) else None
                        if winter and year and month and int(month[1]) >= 8:
                            chosen_year = year - 1
                        parsed, raw, precision = date_value(child, year=chosen_year, reference_date=reference_date)
                    value[key] = parsed
                    if raw:
                        if parsed and supplied.get("value") == parsed and supplied.get("raw") and str(child) == parsed:
                            raw, precision = supplied["raw"], supplied.get("precision", precision)
                        source = supplied.get("source") or ("relative_date" if precision == "relative" and parsed else "context_year" if parsed and not re.search(r"\d{4}[-/.年]", raw) else "farmer_reported")
                        if source == "unknown" and parsed:
                            source = "farmer_reported"
                        meta[child_path] = {**supplied, "raw": raw, "value": parsed, "precision": precision,
                                            "state": "known" if parsed else supplied.get("state", "unknown"), "source": source}
                        if key == "date" and "date_raw" not in value:
                            value["date_raw"] = raw if parsed is None or raw != parsed else None
                else:
                    walk(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")

    walk(result)
    return result


def validate_record(data: dict, *, exclude_unset=False, field_meta=None, default_year=None, reference_date=None) -> dict:
    if not isinstance(data, dict):
        raise RecordError("农事记录必须是对象")
    meta = validate_field_meta(field_meta if field_meta is not None else (data.get("metadata") or {}).get("field_meta", {}))
    year = default_year or (data.get("season_info") or {}).get("crop_year")
    try:
        normalized = normalize_dates(data, meta, year=year, reference_date=reference_date)
        record = AgriRecord.model_validate(normalized).model_dump(mode="json", exclude_unset=exclude_unset)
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
    for section in ("fertilization_records", "plant_protection_records", "scouting_records", "phenology_records", "harvest_records"):
        yield from record.get(section, []) or []
    yield from (record.get("tillage_info") or {}).get("operations", []) or []
    yield from (record.get("water_management") or {}).get("records", []) or []
    for section in ("cost_records", "sales_records"):
        yield from (record.get("economics_info") or {}).get(section, []) or []


def optional_questions(events: list[dict], field_meta: dict) -> list[dict]:
    questions = []

    def ask(eid, subpath, message):
        path = event_path(eid, subpath)
        for parent in parent_paths(path):
            meta = field_meta.get(parent, {})
            if meta.get("state") in {"unknown", "unrecorded", "not_implemented"} and meta.get("source") not in (None, "unknown"):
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

    def walk(value, path=""):
        if isinstance(value, dict):
            if "basis" in value and "value" in value:
                conversion_area = area
                if path == "sowing_info.seed_quantity":
                    sowing = record.get("sowing_info") or {}
                    if sowing.get("seed_quantity_scope") != "main_field" and (record.get("season_info") or {}).get("crop_type") != "wheat" and "直播" not in str(sowing.get("planting_method") or ""):
                        conversion_area = None
                harvest_match = re.fullmatch(r"harvest_records\[(\d+)\]\.quantity", path)
                if harvest_match:
                    conversion_area = record["harvest_records"][int(harvest_match[1])].get("harvested_area_mu")
                converted = standard_measurement(value, area_mu=conversion_area)
                if converted is not None:
                    result["measurements"][path] = converted
            else:
                for key, child in value.items():
                    if key != "metadata":
                        walk(child, f"{path}.{key}".strip("."))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")

    walk(record)
    for item in record.get("fertilization_records", []):
        standard = standard_measurement(item.get("quantity"), area_mu=area)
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
