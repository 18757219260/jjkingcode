"""Strict web-domain models and agronomic validation adapters."""
from __future__ import annotations

import datetime as dt
import math
import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

try:
    from agri_skills_once.schema import AgriculturalRecord, soft_validate
except ImportError:  # pragma: no cover - installed skill package layout
    AgriculturalRecord = None
    soft_validate = None


class AgriError(ValueError):
    """A user-actionable workflow error with an HTTP-ready code and details."""

    def __init__(self, *args: Any, code: str = "agri_error", status: int = 400,
                 details: dict[str, Any] | None = None):
        # Supports the shared HTTP contract AgriError(code, status, message, details)
        # and the concise internal form AgriError(message, code=..., status=...).
        if len(args) >= 3 and isinstance(args[1], int):
            code, status, message = str(args[0]), args[1], str(args[2])
            if len(args) >= 4:
                details = args[3]
        elif args:
            message = str(args[0])
        else:
            message = "农事操作失败"
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message
        self.details = details or {}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SourceReference(StrictModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    kind: Literal["text", "attachment", "transcript", "manual", "structured"]
    raw: str
    field: str | None = None
    attachment_id: str | None = None
    page: int | None = Field(None, ge=1)
    sheet: str | None = None
    cell_range: str | None = None
    start_seconds: float | None = Field(None, ge=0)
    end_seconds: float | None = Field(None, ge=0)
    processor: str | None = None
    reviewed: bool = False


class DateValue(StrictModel):
    """A date fact that preserves precision and never manufactures a year."""

    raw: str
    precision: Literal["day", "month", "range", "relative", "unknown"]
    value: str | None = None
    state: Literal["known", "unknown", "unrecorded", "not_implemented"] = "known"
    source: str | None = None
    reference_date: str | None = None

    @classmethod
    def from_input(cls, value: Any, *, source: str | None = None,
                   reference_date: str | None = None) -> "DateValue":
        if value is None or (isinstance(value, str) and value.strip() in ("", "未知", "不知道")):
            return cls(raw="未知" if value is None else str(value).strip(),
                       precision="unknown", value=None, state="unknown", source=source)
        text = str(value).strip()
        if text in ("未記錄", "未记录"):
            return cls(raw=text, precision="unknown", value=None, state="unrecorded", source=source)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            try:
                parsed = dt.date.fromisoformat(text)
            except ValueError as exc:
                raise AgriError(f"无效日期：{text}") from exc
            return cls(raw=text, precision="day", value=parsed.isoformat(), source=source)
        if re.fullmatch(r"\d{4}年\d{1,2}月", text) or re.fullmatch(r"\d{4}-\d{1,2}", text):
            return cls(raw=text, precision="month", value=None, state="unknown", source=source)
        if re.fullmatch(r"\d{1,2}月", text):
            return cls(raw=text, precision="month", value=None, state="unknown", source=source)
        if re.search(r"至|到|~|～|—|–", text):
            return cls(raw=text, precision="range", value=None, state="unknown", source=source)
        if re.search(r"今天|昨天|前天|上周|本周|去年|今年|明天", text):
            if not reference_date:
                return cls(raw=text, precision="relative", value=None, state="unknown", source=source)
            try:
                ref = dt.date.fromisoformat(reference_date)
            except ValueError as exc:
                raise AgriError("相对日期参照必须是完整 ISO 日期") from exc
            offsets = {"今天": 0, "昨天": -1, "前天": -2, "明天": 1}
            match = next((key for key in offsets if key in text), None)
            if match:
                return cls(raw=text, precision="relative", value=(ref + dt.timedelta(days=offsets[match])).isoformat(),
                           source=source, reference_date=reference_date)
            return cls(raw=text, precision="relative", value=None, state="unknown", source=source,
                       reference_date=reference_date)
        if re.fullmatch(r"\d{1,2}月\d{1,2}[日号]?", text):
            raise AgriError("日期缺少年份，须由农户明确年份后才能保存为精确日期")
        raise AgriError(f"日期精度或格式不明确，请确认：{text}")


class Measurement(StrictModel):
    raw: str
    value: float | None = None
    unit: str | None = None
    basis: Literal["per_mu", "total", "unknown"] = "unknown"
    state: Literal["known", "unknown", "unrecorded", "not_implemented"] = "known"
    source: str | None = None


class FertilizerNutrients(StrictModel):
    period: Literal["base", "topdress", "底肥", "追肥", "unknown"] = "unknown"
    date: str | None = None
    n: float | None = Field(None, ge=0, le=100)
    p2o5: float | None = Field(None, ge=0, le=100)
    k2o: float | None = Field(None, ge=0, le=100)
    npk_ratio: str | None = None
    product_name: str | None = None
    product_amount_raw: str | None = None
    amount_basis: Literal["per_mu", "total", "unknown"] = "unknown"
    product_amount_kg_per_mu: float | None = Field(None, ge=0)
    nutrient_amount_kg_per_mu: float | None = Field(None, ge=0)
    application_method: str | None = None


class ContactInfo(StrictModel):
    name: str | None = None
    phone: str | None = None
    location: str | None = None
    longitude: float | None = Field(None, ge=-180, le=180)
    latitude: float | None = Field(None, ge=-90, le=90)


class SalePrice(StrictModel):
    raw: str
    value: float | None = Field(None, ge=0)
    unit: Literal["元/亩", "元/斤", "元/kg", "元/公斤", "unknown"]
    state: Literal["known", "unknown", "unrecorded", "not_implemented"] = "known"
    derived: bool = False
    source: str | None = None


class ExtendedRecord(StrictModel):
    contact: ContactInfo = Field(default_factory=ContactInfo)
    fertilizer_nutrients: list[FertilizerNutrients] = Field(default_factory=list)
    sowing_technology: list[str] = Field(default_factory=list)
    drip_tape: Literal["播种时铺设", "苗后铺设", "暂不考虑"] | None = None
    sales_price: SalePrice | None = None
    sales_revenue_per_mu: float | None = Field(None, ge=0)
    sales_revenue_derived: bool = False


def convert_measurement(raw: str | float | int, *, dimension: Literal["mass", "water", "nutrient"],
                        basis: Literal["per_mu", "total", "unknown"],
                        area_mu: float | None = None) -> Measurement:
    """Convert only explicit compatible units and known per-area denominators."""
    text = str(raw).strip()
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([\w%％/亩每亩立方米方公斤千克斤市斤克kgKG吨t]+)\s*", text)
    if not match:
        raise AgriError(f"数值或单位不明确，保留原始值并请确认：{text}")
    amount, unit = float(match.group(1)), match.group(2).lower()
    if not math.isfinite(amount) or amount < 0:
        raise AgriError("数量必须是非负有限值")
    if dimension == "nutrient":
        raise AgriError("肥料产品量不能直接当作养分量；请分别确认产品量与 N-P₂O₅-K₂O")
    explicit_per_mu = unit.endswith("/亩") or unit.endswith("每亩")
    if explicit_per_mu and basis == "total":
        raise AgriError("原始单位已明确为每亩，与 total 数量基准冲突")
    if explicit_per_mu:
        basis = "per_mu"
    unit_clean = re.sub(r"(?:/亩|每亩)$", "", unit)
    mass_factors = {"kg": 1, "公斤": 1, "千克": 1, "斤": .5, "市斤": .5, "克": .001, "吨": 1000, "t": 1000}
    water_factors = {"毫米": 1, "mm": 1, "厘米": 10, "cm": 10, "立方米": 1, "方": 1}
    if dimension == "mass":
        if unit_clean not in mass_factors:
            raise AgriError(f"不支持的质量单位：{unit}")
        value = amount * mass_factors[unit_clean]
        canonical = "kg"
    else:
        if unit_clean not in water_factors:
            raise AgriError(f"灌溉单位不明确或不支持：{unit}")
        value = amount * water_factors[unit_clean]
        canonical = "mm" if unit_clean in ("毫米", "mm", "厘米", "cm") else "m3"
    if basis == "unknown":
        return Measurement(raw=text, unit=canonical, basis=basis, value=None, state="unknown")
    if basis == "total":
        if area_mu is None or not math.isfinite(area_mu) or area_mu <= 0:
            return Measurement(raw=text, unit=canonical, basis=basis, value=None, state="unknown")
        value /= area_mu
    # One m3 per mu is approximately 1.5 mm. This is intentionally distinct
    # from converting an unqualified volume without area/basis context.
    if dimension == "water" and canonical == "m3":
        value *= 1.5
        canonical = "mm"
    return Measurement(raw=text, value=value, unit=canonical, basis="per_mu")


_DATE_KEYS = {
    "field_soaking_date", "tillage_date", "puddling_date", "land_leveling_date",
    "sowing_date", "seedling_date", "transplanting_date", "date", "harvest_date",
    "emergence_date", "overwintering_date", "greening_date", "tillering_date",
    "jointing_date", "booting_date", "heading_date", "flowering_date", "filling_date",
    "maturity_stage",
}


def _validate_date_fields(value: Any, path: str = "") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in _DATE_KEYS and child not in (None, ""):
                # The legacy parser defaults a missing year and winter-wheat logic can
                # rewrite one. Only pass complete, calendar-valid ISO dates through it.
                if not isinstance(child, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", child):
                    raise AgriError(f"{path + key} 必须是已核实的 YYYY-MM-DD；未知或不完整日期请单独保留精度与来源")
                try:
                    dt.date.fromisoformat(child)
                except ValueError as exc:
                    raise AgriError(f"{path + key} 日期无效：{child}") from exc
            _validate_date_fields(child, f"{path}{key}.")
    elif isinstance(value, list):
        for child in value:
            _validate_date_fields(child, path)


def _reject_explicit_date_conflicts(payload: dict[str, Any]) -> None:
    sowing = payload.get("sowing_info", {})
    harvest = payload.get("harvest_info", {})
    if not isinstance(sowing, dict) or not isinstance(harvest, dict):
        return
    sowing_date = sowing.get("sowing_date") or sowing.get("seedling_date")
    harvest_date = harvest.get("harvest_date")
    if sowing_date and harvest_date and harvest_date < sowing_date:
        raise AgriError(f"播种日期 {sowing_date} 晚于收获日期 {harvest_date}，请核对明确年份")
    transplant = sowing.get("transplanting_date")
    if sowing_date and transplant and transplant < sowing_date:
        raise AgriError("移栽日期不能早于播种日期，请核对明确年份")
    if harvest_date:
        for section in ("fertilization_records", "irrigation_records", "plant_protection_records"):
            for index, event in enumerate(payload.get(section, []) or [], 1):
                event_date = event.get("date") if isinstance(event, dict) else None
                if event_date and event_date > harvest_date:
                    raise AgriError(f"{section} 第{index}条日期晚于收获日期，请核对")


def _validate_explicit_measurement_basis(payload: dict[str, Any]) -> None:
    """Prevent legacy normalizers from treating total amounts as per-mu values."""
    checks: list[tuple[str, Any, str]] = []
    sowing = payload.get("sowing_info", {})
    harvest = payload.get("harvest_info", {})
    if isinstance(sowing, dict):
        checks.append(("sowing_info.seed_rate_kg_per_mu", sowing.get("seed_rate_kg_per_mu"), "mass"))
    if isinstance(harvest, dict):
        checks.append(("harvest_info.yield_kg_per_mu", harvest.get("yield_kg_per_mu"), "mass"))
    for index, item in enumerate(payload.get("fertilization_records", []) or []):
        if isinstance(item, dict):
            checks.append((f"fertilization_records[{index}].amount_kg_per_mu", item.get("amount_kg_per_mu"), "mass"))
    for index, item in enumerate(payload.get("irrigation_records", []) or []):
        if isinstance(item, dict):
            checks.append((f"irrigation_records[{index}].amount_mm", item.get("amount_mm"), "water"))
    for path, raw, dimension in checks:
        if not isinstance(raw, str):
            continue  # canonical numeric model values are already in the documented unit
        match = re.fullmatch(r"\s*\d+(?:\.\d+)?\s*([^\d\s].*?)\s*", raw)
        if not match:
            continue
        unit = match.group(1).lower()
        if dimension == "mass" and unit and not ("/亩" in unit or "每亩" in unit):
            raise AgriError(f"{path} 的原始质量单位未说明是总量还是亩用量；请保留原量并确认面积基准")
        if dimension == "water" and any(word in unit for word in ("方", "立方", "m3")) \
                and not ("/亩" in unit or "每亩" in unit):
            raise AgriError(f"{path} 是体积总量，需提供面积或明确每亩用量后才能换算")


def validate_record(data: dict[str, Any]) -> dict[str, Any]:
    """Validate Once-compatible fields plus survey-standard web extensions."""
    if not isinstance(data, dict):
        raise AgriError("农事记录必须是 JSON 对象")
    payload = dict(data)
    extension_keys = {"contact", "fertilizer_nutrients", "sowing_technology", "drip_tape",
                     "sales_price", "sales_revenue_per_mu", "sales_revenue_derived"}
    extension_data = {key: payload.pop(key) for key in extension_keys if key in payload}
    basic = payload.get("basic_info", {})
    if isinstance(basic, dict) and basic.get("crop_type") == "wheat":
        raise AgriError("小麦亚类（冬小麦/春小麦）未明确，不能猜测，请向农户确认")
    _validate_date_fields(payload)
    _validate_date_fields(extension_data)
    _reject_explicit_date_conflicts(payload)
    _validate_explicit_measurement_basis(payload)
    try:
        if AgriculturalRecord is not None:
            validated = AgriculturalRecord.model_validate(payload).model_dump(mode="json")
        else:  # keep import error visible as a validation error, not silent success
            raise AgriError("Once 农事结构校验模块不可用")
        extended = ExtendedRecord.model_validate(extension_data).model_dump(mode="json")
    except AgriError:
        raise
    except (ValidationError, ValueError, TypeError) as exc:
        raise AgriError(f"农事记录校验失败：{exc}") from exc
    validated.update(extended)
    return validated


def soft_warnings(record: dict[str, Any]) -> list[dict[str, Any]]:
    if AgriculturalRecord is None or soft_validate is None:
        return []
    once_fields = {k: v for k, v in record.items() if k not in {
        "contact", "fertilizer_nutrients", "sowing_technology", "drip_tape",
        "sales_price", "sales_revenue_per_mu", "sales_revenue_derived"}}
    try:
        return soft_validate(AgriculturalRecord.model_validate(once_fields))
    except (ValidationError, ValueError):
        return []
