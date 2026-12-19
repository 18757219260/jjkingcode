"""agri structed 的唯一业务结构、解析规则与单位换算；选填字段不等于必须追问的问卷。"""
from __future__ import annotations

import datetime as dt
import math
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
RECORD_SCHEMA_VERSION = 3
MASS_UNITS = {"kg": 1, "公斤": 1, "千克": 1, "斤": .5, "市斤": .5,
              "两": .05, "g": .001, "克": .001, "mg": .000001, "毫克": .000001,
              "t": 1000, "吨": 1000, "担": 50, "钱": .005}
# 容器容量、手指宽度因器具或个人而异，只保留原述，不推定升数/水深。
VOLUME_UNITS = {"l": 1, "升": 1, "ml": .001, "毫升": .001}
WATER_UNITS = {"mm": 1, "毫米": 1, "cm": 10, "厘米": 10, "寸": 100 / 3, "寸水": 100 / 3}
MONEY_UNITS = {"元": 1, "块": 1, "块钱": 1, "yuan": 1}
COUNT_UNITS = {"袋", "瓶", "包", "桶", "盒", "支", "粒", "片", "株", "穴", "次", "天"}
MISSING = {"", "未知", "不知道", "不记得", "未记录", "未实施", "none", "null"}


class InputShapeError(ValueError):
    """载荷结构错误，不作为待核实事实吞掉。"""


def number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (dict, list, tuple)):
        raise InputShapeError("数值不能是对象或数组")
    if isinstance(value, bool):
        raise ValueError("布尔值不能作为数值")
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"需要明确的数值：{value!r}") from exc
    if not math.isfinite(result):
        raise ValueError("数值必须有限，不能使用 NaN 或 Infinity")
    return result


def nonnegative(value: Any) -> float | None:
    result = number(value)
    if result is not None and result < 0:
        raise ValueError("数量不能为负数")
    return result


def measurement(value: Any) -> dict | None:
    """接受原述或明确的数值/单位；缺单位或基准时保留未知，不猜测。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise InputShapeError("布尔值不能作为用量")
    if isinstance(value, (int, float)):
        return {"raw": str(value), "value": nonnegative(value), "basis": "unknown"}
    if isinstance(value, str):
        result = {"raw": value}
    elif isinstance(value, dict):
        result = dict(value)
    else:
        raise InputShapeError("用量必须是原始文字或数值/单位对象")
    raw = result.get("raw")
    if raw is not None and not isinstance(raw, str):
        raise InputShapeError("用量原述必须是文本")
    basis = result.get("basis", "unknown")
    if not isinstance(basis, str) or basis not in {"per_mu", "total", "unknown"}:
        raise InputShapeError("数量基准仅支持 per_mu、total、unknown")
    supplied_unit = result.get("unit")
    if supplied_unit is not None and not isinstance(supplied_unit, str):
        raise InputShapeError("用量单位必须是文本")
    if supplied_unit and re.search(r"(?:/亩|每亩)$", supplied_unit):
        if basis == "total":
            raise ValueError("单位明确为每亩，与总量基准冲突")
        result["unit"] = re.sub(r"(?:/亩|每亩)$", "", supplied_unit)
        result["basis"] = basis = "per_mu"
    if result.get("value") is not None:
        result["value"] = nonnegative(result["value"])
    if raw and raw.strip().lower() not in MISSING:
        text = re.sub(r"\s+", "", raw).replace("每亩", "/亩")
        # 完整口述可能同时含总量和亩均。仅对独立的计量短语做一致性核对。
        prefix = next((word for word in ("总共", "总计", "一共", "共计", "合计", "共", "亩用", "/亩")
                       if text.startswith(word)), "")
        token = text.removeprefix(prefix)
        match = re.fullmatch(f"({_NUMBER})([^0-9]+)?", token.removesuffix("/亩"))
        if match:
            unit = match[2]
            if unit and not (unit_factor(unit)[0] or unit in COUNT_UNITS or unit == result.get("unit")
                             or any(unit.startswith(money + "/") for money in MONEY_UNITS)):
                match = None
        if not match and result.get("value") is None and basis == "unknown" and token.endswith("/亩"):
            result["basis"] = "per_mu"
        if match and (prefix or token.endswith("/亩")):
            inferred = "per_mu" if prefix in ("亩用", "/亩") or token.endswith("/亩") else "total"
            if basis not in ("unknown", inferred):
                raise ValueError("原述与结构化数量基准冲突")
            result["basis"] = inferred
        if match:
            amount, unit = nonnegative(match[1]), match[2]
            if result.get("value") is None:
                result["value"] = amount
                if unit and not result.get("unit"):
                    result["unit"] = unit
            elif unit:
                supplied_unit = result.get("unit") or unit
                dimension, factor = unit_factor(unit)
                other_dimension, other_factor = unit_factor(supplied_unit)
                if dimension == other_dimension and (dimension is not None or unit == supplied_unit):
                    if not math.isclose(amount * factor, result["value"] * other_factor, rel_tol=1e-9):
                        raise ValueError("原始用量与结构化数值不一致")
                elif unit != supplied_unit:
                    raise ValueError("原始用量与结构化单位不一致")
                result.setdefault("unit", unit)
    result.setdefault("basis", basis)
    return result


def unit_factor(unit: str | None) -> tuple[str | None, float]:
    text = (unit or "").lower().strip()
    for dimension, units in (("mass", MASS_UNITS), ("volume", VOLUME_UNITS),
                             ("water", WATER_UNITS), ("money", MONEY_UNITS)):
        if text in units:
            return dimension, units[text]
    if text in {"方", "立方", "立方米", "m3", "m³"}:
        return "water_volume", 1
    return None, 1


def standard_measurement(value: dict | None, *, area_mu: float | None = None) -> dict | None:
    """计算视图，不回写原量；未知面积仍能保留标准总量。"""
    if not value or value.get("value") is None or not value.get("unit"):
        return None
    dimension, factor = unit_factor(value["unit"])
    if dimension is None:
        return None
    amount = nonnegative(value["value"]) * factor
    unit = {"mass": "kg", "volume": "L", "water": "mm", "money": "元", "water_volume": "m³"}[dimension]
    basis = value.get("basis", "unknown")
    if basis == "total" and dimension != "water" and area_mu is not None and area_mu > 0:
        amount /= area_mu
        basis = "per_mu"
    if dimension == "water_volume" and basis == "per_mu":
        amount *= 1.5
        unit = "mm"
    return {"value": amount, "unit": unit, "basis": basis}


def date_value(value: Any, *, year: int | None = None,
               reference_date: str | None = None) -> tuple[str | None, str | None, str]:
    if value is None or value == "":
        return None, None, "unknown"
    if isinstance(value, dt.datetime):
        value = value.date()
    if isinstance(value, dt.date):
        return value.isoformat(), None, "day"
    if not isinstance(value, str):
        raise ValueError("日期必须是文本")
    raw = value.strip()
    if raw.lower() in MISSING:
        return None, raw, "unknown"
    if raw in {"今天", "昨天", "前天", "明天"} and reference_date:
        ref = dt.date.fromisoformat(reference_date)
        offset = {"今天": 0, "昨天": -1, "前天": -2, "明天": 1}[raw]
        return (ref + dt.timedelta(days=offset)).isoformat(), raw, "relative"
    match = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})[日号]?", raw)
    if match:
        return dt.date(*map(int, match.groups())).isoformat(), raw, "day"
    partial = re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]?", raw)
    if partial and year:
        return dt.date(year, *map(int, partial.groups())).isoformat(), raw, "day"
    if partial:
        # 校验月日，但不用当前年填补未知年份。
        dt.date(2000, *map(int, partial.groups()))
        return None, raw, "partial"
    if re.search(r"农历|阴历|正月|腊月|冬月|初[一二三四五六七八九十\d]|廿", raw):
        lunar = re.sub(r"农历|阴历", "", raw)
        match = re.fullmatch(r"(?:(\d{4})年)?([正一二三四五六七八九十冬腊\d]{1,2})月([初廿一二三四五六七八九十\d]+)[日号]?", lunar)
        if match and (match[1] or year):
            def chinese_number(text):
                text = text.removeprefix("初")
                digits = {character: index for index, character in enumerate("一二三四五六七八九", 1)}
                if text.isdigit():
                    return int(text)
                if text in {"正", "冬", "腊"}:
                    return {"正": 1, "冬": 11, "腊": 12}[text]
                if text.startswith("廿"):
                    return 20 + digits.get(text[1:], 0)
                if "十" in text:
                    tens, ones = text.split("十", 1)
                    return digits.get(tens, 1) * 10 + digits.get(ones, 0)
                return digits.get(text)
            try:
                from zhdate import ZhDate
            except ImportError:
                return None, raw, "lunar"
            converted = ZhDate(int(match[1] or year), chinese_number(match[2]), chinese_number(match[3])).to_datetime().date()
            return converted.isoformat(), raw, "lunar"
        return None, raw, "lunar"
    # 精度不足或自然语言时间保留原述，提取层可显式提供核实后的日期。
    precision = "relative" if re.search(r"今天|昨天|前天|上周|本周|去年|今年|后", raw) else "range" if re.search(r"至|到|~|～|旬|月初|月底|左右|前后", raw) else "month"
    return None, raw, precision


def season_year(value: Any) -> int | None:
    text = str(value or "").strip()
    match = re.fullmatch(r"(\d{4})(?:年|年度)?", text)
    if match:
        return int(match[1])
    match = re.fullmatch(r"(\d{4})\s*[-/]\s*(\d{4})(?:年|年度)?", text)
    if match and int(match[2]) == int(match[1]) + 1:
        return int(match[2])
    return None


def normalize_length_to_cm(value: Any) -> float | None:
    if isinstance(value, (int, float)) or value is None:
        return nonnegative(value)
    match = re.fullmatch(rf"\s*({_NUMBER})\s*(厘米|公分|cm|毫米|mm|米|m|寸|尺)?\s*", str(value))
    if not match:
        raise ValueError("长度需要确定数值与可识别单位")
    return nonnegative(match[1]) * {None: 1, "厘米": 1, "公分": 1, "cm": 1, "毫米": .1,
                                  "mm": .1, "米": 100, "m": 100, "寸": 10 / 3, "尺": 100 / 3}[match[2]]


def crop_identity(value: Any) -> tuple[Any, str | None]:
    aliases = {"水稻": "rice", "大米": "rice", "小麦": "wheat", "冬小麦": "winter_wheat", "春小麦": "spring_wheat"}
    value = aliases.get(value, value)
    if value in {"winter_wheat", "spring_wheat"}:
        return "wheat", "winter" if value == "winter_wheat" else "spring"
    return value, None


NonNegative = Annotated[float, BeforeValidator(nonnegative)]
Length = Annotated[float, BeforeValidator(normalize_length_to_cm)]
Percentage = Annotated[NonNegative, Field(le=100)]
Basis = Literal["per_mu", "total", "unknown"]
PHENOLOGY_STAGES = {
    "rice": frozenset({"出苗", "三叶", "移栽返青", "分蘖", "拔节", "孕穗", "破口", "始穗", "齐穗", "扬花", "灌浆", "成熟"}),
    "wheat": frozenset({"出苗", "三叶", "分蘖", "越冬", "返青", "起身", "拔节", "孕穗", "抽穗", "扬花", "灌浆", "成熟"}),
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    @field_validator("*", mode="after")
    @classmethod
    def validate_dates(cls, value, info):
        if value is not None and (info.field_name.endswith("_date") or info.field_name == "date"):
            if not isinstance(value, str):
                raise ValueError("标准日期必须为 YYYY-MM-DD")
            parsed = dt.date.fromisoformat(value)
            if parsed.isoformat() != value:
                raise ValueError("标准日期必须为 YYYY-MM-DD")
        return value


class Measurement(StrictModel):
    raw: str | None = None
    value: NonNegative | None = None
    unit: str | None = None
    basis: Basis = "unknown"
    bounds: tuple[NonNegative, NonNegative] | None = Field(None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def check_bounds(self):
        if self.bounds is not None:
            low, high = self.bounds
            if low is None or high is None or low > high or self.value is not None:
                raise ValueError("区间需要有序的上下限，不能同时填单值")
        return self

    @model_validator(mode="before")
    @classmethod
    def parse_input(cls, value):
        if isinstance(value, dict) and set(value) - cls.model_fields.keys():
            raise InputShapeError("用量包含未知字段")
        return measurement(value)


class SourceReference(StrictModel):
    id: str | None = None
    kind: Literal[
        "text", "attachment", "transcript", "image", "manual",
        "structured", "prescription_file", "application_log",
    ]
    raw: str
    field: str | None = None
    attachment_id: str | None = None
    attachment_version: str | None = Field(None, pattern=r'^[a-f0-9]{64}$')
    page: int | None = Field(None, ge=1)
    sheet: str | None = None
    cell_range: str | None = None
    start_seconds: NonNegative | None = None
    end_seconds: NonNegative | None = None
    processor: str | None = None
    reviewed: bool = False

    @model_validator(mode="after")
    def check_range(self):
        if self.start_seconds is not None and self.end_seconds is not None and self.end_seconds < self.start_seconds:
            raise ValueError("来源结束时间不能早于开始时间")
        return self


class RateTierItem(StrictModel):
    label: str | None = None
    area_mu: NonNegative = Field(gt=0)
    product: str | None = None
    quantity: Measurement

    @model_validator(mode="before")
    @classmethod
    def normalize_flat_quantity(cls, value):
        if isinstance(value, dict) and "quantity" not in value and any(
            k in value for k in ("quantity_value", "quantity_unit", "quantity_basis", "quantity_raw")
        ):
            copied = dict(value)
            q_obj = {}
            if "quantity_value" in copied:
                q_obj["value"] = copied.pop("quantity_value")
            if "quantity_unit" in copied:
                q_obj["unit"] = copied.pop("quantity_unit")
            if "quantity_basis" in copied:
                q_obj["basis"] = copied.pop("quantity_basis")
            if "quantity_raw" in copied:
                q_obj["raw"] = copied.pop("quantity_raw")
            copied["quantity"] = q_obj
            return copied
        return value


class EventCommon(StrictModel):
    event_id: str | None = None
    date: str | None = None
    date_raw: str | None = None
    end_date: str | None = None
    growth_stage: str | None = None
    parcel_scope: Literal["whole_season", "selected_parcels", "partial_area", "unknown"] = "unknown"
    parcel_uids: list[str] = Field(default_factory=list)
    covered_area_mu: NonNegative | None = Field(None, gt=0)
    operation_group: str | None = None
    rate_tiers: list[RateTierItem] = Field(default_factory=list)
    notes: str | None = None
    source_ids: list[str] = Field(default_factory=list)

    @field_validator("event_id")
    @classmethod
    def nonempty_id(cls, value):
        if value is not None and not value.strip():
            raise ValueError("事件标识不能为空")
        return value

    @field_validator("parcel_uids")
    @classmethod
    def clean_parcel_uids(cls, value):
        cleaned = []
        for item in value or []:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("田块标识 parcel_uid 必须为非空字符串")
            uid = item.strip()
            if uid not in cleaned:
                cleaned.append(uid)
        return cleaned


class BasicInfo(StrictModel):
    plot_id: str | None = None
    plot_name: str | None = None
    field_location: str | None = None
    area_mu: NonNegative | None = Field(None, gt=0)


class SeasonInfo(StrictModel):
    season_id: str | None = None
    season_label: str | None = None
    crop_type: Literal["rice", "wheat"] | None = None
    wheat_type: Literal["winter", "spring"] | None = None
    crop_year: int | None = Field(None, ge=1, le=9999)
    season_role: str | None = None
    cropping_system: str | None = None
    variety_name: str | None = None
    parent_season_id: str | None = None
    start_date: str | None = None
    end_date: str | None = None

    @field_validator("crop_year", mode="before")
    @classmethod
    def check_year(cls, value):
        if isinstance(value, bool):
            raise ValueError("年份不能为布尔值")
        return value

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def check_iso_date(cls, value):
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise ValueError("作季起止日期必须是 YYYY-MM-DD 字符串")
        clean = value.strip()
        if not clean:
            return None
        if len(clean) != 10 or dt.date.fromisoformat(clean).isoformat() != clean:
            raise ValueError(f"作季起止日期格式必须为 YYYY-MM-DD：{value!r}")
        return clean

    @model_validator(mode="after")
    def applicable_subtype(self):
        if self.crop_type == "rice" and self.wheat_type is not None:
            raise ValueError("水稻不适用冬小麦/春小麦亚类")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("作季结束日期不能早于开始日期")
        return self


class TillageOperation(EventCommon):
    operation: str = Field(min_length=1)
    method: str | None = None
    depth_cm: Length | None = None


class TillageInfo(StrictModel):
    previous_crop: str | None = None
    straw_management: str | None = None
    straw_quantity: Measurement | None = None
    operations: list[TillageOperation] = Field(default_factory=list)


class SowingInfo(StrictModel):
    planting_method: str | None = None
    nursery_method: str | None = None
    nursery_sowing_date: str | None = None
    field_sowing_date: str | None = None
    transplanting_date: str | None = None
    seed_quantity: Measurement | None = None
    seed_quantity_scope: Literal["nursery", "main_field", "unknown"] | None = None
    sowing_depth_cm: Length | None = None
    transplanting_depth_cm: Length | None = None
    row_spacing_cm: Length | None = None
    plant_spacing_cm: Length | None = None
    hills_per_sqm: NonNegative | None = None
    plants_per_hill: int | None = Field(None, ge=0)
    base_seedlings_wan_per_mu: NonNegative | None = None

    @field_validator("plants_per_hill", mode="before")
    @classmethod
    def check_count(cls, value):
        if isinstance(value, bool):
            raise ValueError("每穴株数不能为布尔值")
        return value


class FertilizationItem(EventCommon):
    period: str | None = None
    fertilizer_name: str | None = None
    quantity: Measurement | None = None
    application_method: str | None = None
    npk_ratio: str | None = None

    @field_validator("npk_ratio")
    @classmethod
    def check_npk(cls, value):
        if value is None:
            return None
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[-:：]\s*(\d+(?:\.\d+)?)\s*[-:：]\s*(\d+(?:\.\d+)?)\s*", value)
        if not match or any(float(part) > 100 for part in match.groups()) or sum(map(float, match.groups())) > 100:
            raise ValueError("N-P₂O₅-K₂O配比须为非负百分数，合计不超过100")
        return "-".join(match.groups())


class WaterItem(EventCommon):
    operation: str = Field(min_length=1)
    method: str | None = None
    water_depth_description: str | None = None
    water_layer_after_cm: Length | None = None
    water_quantity: Measurement | None = None
    duration_days: NonNegative | None = None


class WaterManagement(StrictModel):
    irrigation_mode: str | None = None
    management_notes: str | None = None
    records: list[WaterItem] = Field(default_factory=list)


class ProtectionItem(EventCommon):
    purpose: str | None = None
    target: str | None = None
    pesticide_name: str | None = None
    dosage: Measurement | None = None
    application_method: str | None = None
    spray_water_quantity: Measurement | None = None


class ScoutingItem(EventCommon):
    leaf_age: str | None = None
    observation: str | None = None
    issue_type: str | None = None


class PhenologyItem(EventCommon):
    stage: str | None = Field(None, min_length=1)

    @field_validator("stage")
    @classmethod
    def standard_stage(cls, value, info):
        if value is None:
            return None
        crop = (info.context or {}).get("crop_type")
        allowed = PHENOLOGY_STAGES.get(crop, frozenset().union(*PHENOLOGY_STAGES.values()))
        if value not in allowed:
            raise ValueError("生育阶段不在当前作物的标准词表中；保留原述待核实")
        return value


class HarvestItem(EventCommon):
    harvest_method: str | None = None
    quantity: Measurement | None = None
    harvested_area_mu: NonNegative | None = Field(None, gt=0)
    moisture_content_pct: Percentage | None = None


class CostItem(EventCommon):
    category: str | None = None
    amount: Measurement | None = None
    unit_price: Measurement | None = None
    related_event_id: str | None = None

    @model_validator(mode="after")
    def amount_is_not_price(self):
        if self.amount and self.amount.unit and "/" in self.amount.unit:
            raise ValueError("费用金额不能填写元/斤等单价，请将采购或服务单价填入 unit_price")
        return self


class SalesItem(EventCommon):
    quantity: Measurement | None = None
    unit_price: Measurement | None = None
    reported_revenue: Measurement | None = None

    @model_validator(mode="after")
    def revenue_is_not_price(self):
        if self.reported_revenue and self.reported_revenue.unit and "/" in self.reported_revenue.unit:
            raise ValueError("销售收入不能填写元/斤等销售单价")
        return self


class EconomicsInfo(StrictModel):
    cost_records: list[CostItem] = Field(default_factory=list)
    sales_records: list[SalesItem] = Field(default_factory=list)


class SoilInfo(StrictModel):
    texture: str | None = None
    soil_test_available: bool | None = None
    organic_matter_g_per_kg: NonNegative | None = None
    available_n_mg_per_kg: NonNegative | None = None
    available_p_mg_per_kg: NonNegative | None = None
    available_k_mg_per_kg: NonNegative | None = None
    ph: NonNegative | None = Field(None, le=14)
    bulk_density_g_per_cm3: NonNegative | None = None
    data_source: str | None = None


class SamplingLocation(StrictModel):
    lon: float = Field(ge=-180.0, le=180.0)
    lat: float = Field(ge=-90.0, le=90.0)
    crs: Literal["EPSG:4326"] = "EPSG:4326"
    parcel_uid: str | None = None
    source: str | None = None


class Extensions(StrictModel):
    soil_info: SoilInfo | None = None
    sampling_location: SamplingLocation | None = None


class Metadata(StrictModel):
    record_id: str | None = None
    schema_version: int = RECORD_SCHEMA_VERSION
    created_at: str | None = None
    updated_at: str | None = None
    version: int = 0
    assignment_state: Literal["assigned", "unassigned"] = "unassigned"
    completeness: Literal["complete", "incomplete"] = "incomplete"
    field_meta: dict[str, dict[str, Any]] = Field(default_factory=dict)
    sources: list[SourceReference] = Field(default_factory=list)


class AgriRecord(StrictModel):
    basic_info: BasicInfo = Field(default_factory=BasicInfo)
    season_info: SeasonInfo = Field(default_factory=SeasonInfo)
    tillage_info: TillageInfo = Field(default_factory=TillageInfo)
    sowing_info: SowingInfo = Field(default_factory=SowingInfo)
    fertilization_records: list[FertilizationItem] = Field(default_factory=list)
    water_management: WaterManagement = Field(default_factory=WaterManagement)
    plant_protection_records: list[ProtectionItem] = Field(default_factory=list)
    scouting_records: list[ScoutingItem] = Field(default_factory=list)
    phenology_records: list[PhenologyItem] = Field(default_factory=list)
    harvest_records: list[HarvestItem] = Field(default_factory=list)
    economics_info: EconomicsInfo = Field(default_factory=EconomicsInfo)
    extensions: Extensions = Field(default_factory=Extensions)
    notes: list[str] = Field(default_factory=list)
    metadata: Metadata = Field(default_factory=Metadata)
