"""agri structed 的唯一业务结构；选填字段不等于必须追问的问卷。"""
from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from .parsing import InputShapeError, measurement, nonnegative, normalize_length_to_cm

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

    @model_validator(mode="before")
    @classmethod
    def parse_input(cls, value):
        if isinstance(value, dict) and set(value) - cls.model_fields.keys():
            raise InputShapeError("用量包含未知字段")
        return measurement(value)


class SourceReference(StrictModel):
    id: str | None = None
    kind: Literal["text", "attachment", "transcript", "manual", "structured"]
    raw: str
    field: str | None = None
    attachment_id: str | None = None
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


class EventCommon(StrictModel):
    event_id: str | None = None
    date: str | None = None
    date_raw: str | None = None
    end_date: str | None = None
    growth_stage: str | None = None
    notes: str | None = None
    source_ids: list[str] = Field(default_factory=list)

    @field_validator("event_id")
    @classmethod
    def nonempty_id(cls, value):
        if value is not None and not value.strip():
            raise ValueError("事件标识不能为空")
        return value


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

    @field_validator("crop_year", mode="before")
    @classmethod
    def check_year(cls, value):
        if isinstance(value, bool):
            raise ValueError("年份不能为布尔值")
        return value

    @model_validator(mode="after")
    def applicable_subtype(self):
        if self.crop_type == "rice" and self.wheat_type is not None:
            raise ValueError("水稻不适用冬小麦/春小麦亚类")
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
        import re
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
    related_event_id: str | None = None

    @model_validator(mode="after")
    def amount_is_not_price(self):
        if self.amount and self.amount.unit and "/" in self.amount.unit:
            raise ValueError("费用金额不能填写元/斤等销售单价")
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


class Extensions(StrictModel):
    soil_info: SoilInfo | None = None
    gis_ref: str | None = None
    weather_ref: str | None = None


class Metadata(StrictModel):
    record_id: str | None = None
    schema_version: int = 3
    user_id: str | None = None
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
