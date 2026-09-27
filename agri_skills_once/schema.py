"""一次性农事记录模型与业务校验；解析和持久化通过兼容入口导出。"""
import uuid
import datetime as dt
from typing import Optional, List, Dict, Any, Literal
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

if __package__:
    from .parsing import (
        clean_and_parse_date, parse_date_str, normalize_numeric,
        normalize_weight_to_kg, normalize_length_to_cm, normalize_pct, normalize_water_to_mm,
    )
    from .storage import load_config, sanitize_filename, merge_and_save_record
else:
    from parsing import (
        clean_and_parse_date, parse_date_str, normalize_numeric,
        normalize_weight_to_kg, normalize_length_to_cm, normalize_pct, normalize_water_to_mm,
    )
    from storage import load_config, sanitize_filename, merge_and_save_record

# --- 农艺常规阈值 (kg/亩, cm, %) ---
AMOUNT_THRESHOLDS_KG = {
    "尿素": (2.5, 50.0), "复合肥": (5.0, 60.0), "磷酸二铵": (5.0, 50.0), "default": (0.5, 100.0)
}
YIELD_RANGES_KG = {
    "winter_wheat": (200.0, 700.0), "spring_wheat": (150.0, 650.0), "rice": (250.0, 850.0)
}
SEEDING_RATES_KG = {
    "winter_wheat": (7.5, 30.0), "spring_wheat": (10.0, 35.0), "rice": (1.5, 30)
}
COST_RANGE = (0, 5000)
SOIL_TEXTURES = {"砂土", "壤土", "黏土", "砂壤土", "黏壤土"}
SOIL_NUTRIENT_RANGES = {
    "soil_organic_matter": (5.0, 50.0),   # g/kg
    "soil_available_n":    (30.0, 200.0), # mg/kg
    "soil_available_p":    (3.0, 80.0),   # mg/kg
    "soil_available_k":    (50.0, 400.0), # mg/kg
    "soil_ph":             (4.5, 9.0),    # pH
}
PREVIOUS_CROPS = {"小麦", "水稻", "玉米", "大豆", "油菜", "休闲", "马铃薯", "甘薯", "棉花", "花生"}
TILLAGE_METHODS_SET = {"秸秆全量还田", "深耕翻", "深松", "旋耕", "免耕", "旋耕还田", "粉碎还田", "离田"}


class BasicInfo(BaseModel):
    """1. 基本信息"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    management_zone: Optional[str] = Field(None, description="管理分区/田块名称 (如 东区1号地, 高产田)")
    variety_name: Optional[str] = Field(None, description="作物品种名称 (如 南粳46, 扬麦23)")
    crop_type: Optional[Literal["rice", "winter_wheat", "spring_wheat"]] = Field(
        None, description="作物类型 (rice / winter_wheat / spring_wheat)"
    )
    field_location: Optional[str] = Field(None, description="地块位置 (口述地名或行政区)")
    area_mu: Optional[float] = Field(None, description="种植面积 (亩)")
    crop_year: Optional[int] = Field(None, description="生产年份 (如 2026)")

    @field_validator('area_mu', mode='before')
    @classmethod
    def clean_area(cls, v):
        val = normalize_numeric(v)
        if val is not None and val <= 0:
            raise ValueError(f"种植面积必须大于0，当前为 {val} 亩。")
        return val

    @field_validator('crop_year', mode='before')
    @classmethod
    def clean_year(cls, v):
        val = normalize_numeric(v)
        if val is None:
            return None
        if not val.is_integer():
            raise ValueError(f"生产年份必须是整数，当前为 {val}。")
        return int(val)


class TillageInfo(BaseModel):
    """2. 耕作与整地信息"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    previous_crop: Optional[str] = Field(None, description="前茬作物 (小麦/油菜/水稻/玉米/大豆/休闲等)")
    straw_management: Optional[str] = Field(None, description="秸秆处理 (全量还田/旋耕还田/离田/粉碎还田等)")
    field_soaking_date: Optional[str] = Field(None, description="泡田日期 (YYYY-MM-DD)")
    tillage_date: Optional[str] = Field(None, description="耕地日期 (YYYY-MM-DD)")
    tillage_method: Optional[str] = Field(None, description="耕地方式 (旋耕/犁耕/深耕翻/免耕)")
    tillage_depth_cm: Optional[float] = Field(None, description="耕地深度 (单位: cm)")
    puddling_date: Optional[str] = Field(None, description="打浆日期 (YYYY-MM-DD)")
    land_leveling_date: Optional[str] = Field(None, description="平地日期 (YYYY-MM-DD)")
    land_leveling_method: Optional[str] = Field(None, description="平地方式 (耙平/整平/激光平地/人工拉板)")
    tillage_methods: List[str] = Field(default_factory=list, description="耕作工序列表")

    @field_validator('field_soaking_date', 'tillage_date', 'puddling_date', 'land_leveling_date', mode='before')
    @classmethod
    def clean_dates(cls, v):
        return parse_date_str(v)

    @field_validator('tillage_depth_cm', mode='before')
    @classmethod
    def clean_depth(cls, v):
        val = normalize_length_to_cm(v)
        if val is not None and val < 0:
            raise ValueError(f"耕地深度不能为负数，当前为 {val} cm。")
        return val


class SowingInfo(BaseModel):
    """3. 播种与移栽信息"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    planting_method: Optional[str] = Field(None, description="种植方式 (旱直播/水直播/机插秧/人工移栽/抛秧)")
    sowing_date: Optional[str] = Field(None, description="播种/落谷日期 (YYYY-MM-DD)")
    seed_rate_kg_per_mu: Optional[float] = Field(None, description="播种量 (单位: kg/亩，斤已换算)")
    sowing_depth_cm: Optional[float] = Field(None, description="播种深度 (单位: cm)")
    seedling_date: Optional[str] = Field(None, description="育秧日期 (YYYY-MM-DD)")
    transplanting_date: Optional[str] = Field(None, description="移栽/插秧日期 (YYYY-MM-DD)")
    row_spacing_cm: Optional[float] = Field(None, description="行距 (单位: cm)")
    plant_spacing_cm: Optional[float] = Field(None, description="株距 (单位: cm)")
    plants_per_hill: Optional[int] = Field(None, description="每穴株数 (个/穴)")
    base_seedlings_wan_per_mu: Optional[float] = Field(None, description="基本苗 (万株/亩)")

    @field_validator('sowing_date', 'seedling_date', 'transplanting_date', mode='before')
    @classmethod
    def clean_dates(cls, v):
        return parse_date_str(v)

    @field_validator('seed_rate_kg_per_mu', mode='before')
    @classmethod
    def clean_seed_rate(cls, v):
        val = normalize_weight_to_kg(v)
        if val is not None and val < 0:
            raise ValueError(f"播种量不能为负数，当前为 {val} kg/亩。")
        return val

    @field_validator('sowing_depth_cm', 'row_spacing_cm', 'plant_spacing_cm', mode='before')
    @classmethod
    def clean_lengths(cls, v):
        val = normalize_length_to_cm(v)
        if val is not None and val < 0:
            raise ValueError(f"长度/深度不能为负数，当前为 {val} cm。")
        return val

    @field_validator('plants_per_hill', mode='before')
    @classmethod
    def clean_plants_hill(cls, v):
        val = normalize_numeric(v)
        if val is not None:
            if val < 0:
                raise ValueError(f"每穴株数不能为负数: {val}")
            if not val.is_integer():
                raise ValueError(f"每穴株数必须是整数: {val}")
            return int(val)
        return None

    @field_validator('base_seedlings_wan_per_mu', mode='before')
    @classmethod
    def clean_base_seedlings(cls, v):
        val = normalize_numeric(v)
        if val is not None and val < 0:
            raise ValueError(f"基本苗不能为负数: {val}")
        return val


class FertilizationItem(BaseModel):
    """4. 施肥管理操作记录 (施肥类型(底肥/追肥), 肥料类型, 施肥量, 施肥方式)"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    id: Optional[str] = None
    period: Optional[str] = Field(None, description="施肥类型 (底肥 / 追肥)")
    fertilizer_type: Optional[str] = Field(None, description="肥料类型 (尿素/15-15-15复合肥/磷酸二铵/有机肥/叶面肥等)")
    amount_kg_per_mu: Optional[float] = Field(None, description="施肥量 (单位: kg/亩，斤已换算)")
    application_method: Optional[str] = Field(None, description="施肥方式 (撒施/无人机飞施/水肥一体/开沟条施等)")
    date: Optional[str] = Field(None, description="施肥日期 (可选，YYYY-MM-DD)")
    growth_stage: Optional[str] = None
    notes: Optional[str] = None

    @field_validator('date', mode='before')
    @classmethod
    def clean_date(cls, v):
        return parse_date_str(v)

    @field_validator('amount_kg_per_mu', mode='before')
    @classmethod
    def clean_amount(cls, v):
        val = normalize_weight_to_kg(v)
        if val is not None and val < 0:
            raise ValueError(f"施肥量不能为负数，当前为 {val} kg/亩。")
        return val


class IrrigationItem(BaseModel):
    """5. 灌溉与排水操作记录"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    operation_type: Optional[str] = Field(None, description="操作类型 (灌水 / 排水 / 晒田 / 烤田 / 跑马水)")
    date: Optional[str] = Field(None, description="操作日期 (YYYY-MM-DD)")
    water_depth: Optional[str] = Field(None, description="灌水深度/水层描述 (如 3-5cm浅水层)")
    drainage_depth: Optional[str] = Field(None, description="排水深度/状态描述 (如 排干晒田 / 烤田开微裂)")
    amount_mm: Optional[float] = Field(None, description="灌溉水量 (单位: mm，方已折算)")
    method: Optional[str] = Field(None, description="灌水方式 (小白龙/软管/喷灌/滴灌/畦灌/漫灌/地下水灌)")
    growth_stage: Optional[str] = Field(None, description="对应生育期")

    @field_validator('date', mode='before')
    @classmethod
    def clean_date(cls, v):
        return parse_date_str(v)

    @field_validator('amount_mm', mode='before')
    @classmethod
    def clean_amount_mm(cls, v):
        val = normalize_water_to_mm(v)
        if val is not None and val < 0:
            raise ValueError(f"灌水量不能为负数: {val} mm。")
        return val


class PlantProtectionItem(BaseModel):
    """6. 植保与防治操作记录"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    id: Optional[str] = None
    date: Optional[str] = Field(None, description="喷药日期 (YYYY-MM-DD)")
    target: Optional[str] = Field(None, description="防治对象 (封闭除草/草害/二化螟/稻飞虱/纹枯病/稻瘟病/赤霉病)")
    pesticide_name: Optional[str] = Field(None, description="药剂名称 (丙草胺/吡虫啉/苯醚甲环唑/氯虫苯甲酰胺/戊唑醇)")
    dosage: Optional[str] = Field(None, description="用量原始描述 (如 50克/亩, 100ml/亩, 1.5两/亩)")
    dosage_kg_per_mu: Optional[float] = Field(None, description="折算千克/亩 (若适用)")
    application_method: Optional[str] = Field(None, description="施药方式 (无人机飞防/人工喷雾器/自走式喷雾机)")
    growth_stage: Optional[str] = Field(None, description="对应生育期")
    water_volume_L_per_mu: Optional[float] = None
    notes: Optional[str] = None

    @field_validator('date', mode='before')
    @classmethod
    def clean_date(cls, v):
        return parse_date_str(v)

    @field_validator('dosage_kg_per_mu', mode='before')
    @classmethod
    def clean_dosage(cls, v):
        val = normalize_weight_to_kg(v)
        if val is not None and val < 0:
            raise ValueError(f"药剂用量不能为负数: {val}")
        return val

    @field_validator('water_volume_L_per_mu', mode='before')
    @classmethod
    def clean_water_volume(cls, v):
        val = normalize_numeric(v)
        if val is not None and val < 0:
            raise ValueError(f"施药用水量不能为负数: {val}")
        return val


class ScoutingItem(BaseModel):
    """7.1 巡田见闻记录项"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    date: Optional[str] = Field(None, description="巡田日期 (YYYY-MM-DD)")
    growth_stage_or_leaf_age: Optional[str] = Field(None, description="叶龄或生育期 (如 4叶1心 / 分蘖盛期 / 拔节 / 齐穗 / 灌浆)")
    observation_notes: Optional[str] = Field(None, description="田间长势、苗情与病虫见闻记录")

    @field_validator('date', mode='before')
    @classmethod
    def clean_date(cls, v):
        return parse_date_str(v)


class ScoutingAndPhenology(BaseModel):
    """7. 巡田与生育期综合"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    scouting_records: List[ScoutingItem] = Field(default_factory=list, description="巡田记录列表")

    # 关键生理生育期独立标记 (继承自 progressive，用于时序轴与积温校验)
    emergence_date: Optional[str] = Field(None, description="出苗期 (YYYY-MM-DD)")
    overwintering_date: Optional[str] = Field(None, description="越冬期 (仅冬小麦)")
    greening_date: Optional[str] = Field(None, description="返青期 (仅冬小麦)")
    tillering_date: Optional[str] = Field(None, description="分蘖期 (YYYY-MM-DD)")
    jointing_date: Optional[str] = Field(None, description="拔节期 (YYYY-MM-DD)")
    booting_date: Optional[str] = Field(None, description="孕穗期 (YYYY-MM-DD)")
    heading_date: Optional[str] = Field(None, description="抽穗期 (YYYY-MM-DD)")
    flowering_date: Optional[str] = Field(None, description="开花期 (YYYY-MM-DD)")
    filling_date: Optional[str] = Field(None, description="灌浆期 (YYYY-MM-DD)")
    maturity_stage: Optional[str] = Field(None, description="成熟期 (YYYY-MM-DD)")

    @field_validator(
        'emergence_date', 'overwintering_date', 'greening_date', 'tillering_date',
        'jointing_date', 'booting_date', 'heading_date', 'flowering_date',
        'filling_date', 'maturity_stage',
        mode='before'
    )
    @classmethod
    def clean_phenology_dates(cls, v):
        return parse_date_str(v)


class HarvestInfo(BaseModel):
    """8. 收获信息"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    harvest_date: Optional[str] = Field(None, description="收获日期 (YYYY-MM-DD)")
    yield_kg_per_mu: Optional[float] = Field(None, description="实收亩产量 (单位: kg/亩，斤已换算)")
    moisture_content_pct: Optional[float] = Field(None, description="收获含水量百分比 (%)")
    notes: Optional[str] = None

    @field_validator('harvest_date', mode='before')
    @classmethod
    def clean_date(cls, v):
        return parse_date_str(v)

    @field_validator('yield_kg_per_mu', mode='before')
    @classmethod
    def clean_yield(cls, v):
        val = normalize_weight_to_kg(v)
        if val is not None and val < 0:
            raise ValueError(f"收获产量不能为负数: {val} kg/亩。")
        return val

    @field_validator('moisture_content_pct', mode='before')
    @classmethod
    def clean_moisture(cls, v):
        val = normalize_pct(v)
        if val is not None and not (0 <= val <= 100):
            raise ValueError(f"含水量必须在 0-100% 之间，当前为 {val}%。")
        return val



class SoilAndNutrients(BaseModel):
    """9. 土壤与测土养分扩展 (受 enable_soil 控制)"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    soil_texture: Optional[str] = Field(None, description="土壤质地 (砂土/壤土/黏土/砂壤土/黏壤土)")
    soil_test_available: Optional[bool] = Field(None, description="是否测过土")
    soil_organic_matter: Optional[float] = Field(None, description="有机质含量 (g/kg)")
    soil_available_n: Optional[float] = Field(None, description="碱解氮 (mg/kg)")
    soil_available_p: Optional[float] = Field(None, description="有效磷 (mg/kg)")
    soil_available_k: Optional[float] = Field(None, description="速效钾 (mg/kg)")
    soil_ph: Optional[float] = Field(None, description="土壤 pH")
    soil_bulk_density: Optional[float] = Field(None, description="土壤容重 (g/cm³)")
    soil_data_source: Optional[Literal["farmer", "soil_test", "soilgrids"]] = Field(None, description="数据来源标记")

    @field_validator('soil_organic_matter', 'soil_available_n', 'soil_available_p', 'soil_available_k', 'soil_bulk_density', mode='before')
    @classmethod
    def clean_soil_floats(cls, v):
        val = normalize_numeric(v)
        if val is not None and val < 0:
            raise ValueError(f"土壤养分指标不能为负数: {val}")
        return val

    @field_validator('soil_ph', mode='before')
    @classmethod
    def clean_ph(cls, v):
        val = normalize_numeric(v)
        if val is not None and not (0 <= val <= 14):
            raise ValueError(f"土壤 pH 必须在 0-14 之间: {val}")
        return val


class CostAndEconomics(BaseModel):
    """10. 成本与经济效益扩展 (受 enable_costs 控制)"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    seed_cost_per_mu: Optional[float] = Field(None, description="种子成本 (元/亩)")
    fertilizer_cost_per_mu: Optional[float] = Field(None, description="肥料成本 (元/亩)")
    pesticide_cost_per_mu: Optional[float] = Field(None, description="农药支出 (元/亩)")
    irrigation_cost_per_mu: Optional[float] = Field(None, description="灌溉支出 (元/亩)")
    machinery_cost_per_mu: Optional[float] = Field(None, description="机械作业成本 (元/亩)")
    land_rent_per_mu: Optional[float] = Field(None, description="土地租金 (元/亩)")
    selling_price_per_mu: Optional[float] = Field(None, description="粮食售卖价格/收益 (元/亩)")

    @field_validator(
        'seed_cost_per_mu', 'fertilizer_cost_per_mu', 'pesticide_cost_per_mu',
        'irrigation_cost_per_mu', 'machinery_cost_per_mu', 'land_rent_per_mu',
        'selling_price_per_mu',
        mode='before'
    )
    @classmethod
    def clean_costs(cls, v):
        val = normalize_numeric(v)
        if val is not None and val < 0:
            raise ValueError(f"成本费用不能为负数: {val}")
        return val


class FieldBlock(BaseModel):
    """11.1 GIS 地块结构 (受 enable_gis 控制)"""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    name: Optional[str] = Field(
        default=None, validation_alias=AliasChoices("name", "field_name")
    )
    geojson_ref: Optional[str] = None
    feature_index: int = Field(default=0, ge=0)
    area_mu: Optional[float] = Field(default=None, gt=0)
    center_lon: Optional[float] = Field(default=None, ge=-180, le=180)
    center_lat: Optional[float] = Field(default=None, ge=-90, le=90)


class AgriculturalRecord(BaseModel):
    """农事结构化总档案 """
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8], description="记录唯一ID")
    created_at: str = Field(default_factory=lambda: dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    updated_at: str = Field(default_factory=lambda: dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    basic_info: BasicInfo = Field(default_factory=BasicInfo)
    tillage_info: TillageInfo = Field(default_factory=TillageInfo)
    sowing_info: SowingInfo = Field(default_factory=SowingInfo)
    fertilization_records: List[FertilizationItem] = Field(default_factory=list)
    irrigation_records: List[IrrigationItem] = Field(default_factory=list)
    plant_protection_records: List[PlantProtectionItem] = Field(default_factory=list)
    scouting_and_phenology: ScoutingAndPhenology = Field(default_factory=ScoutingAndPhenology)
    harvest_info: HarvestInfo = Field(default_factory=HarvestInfo)

    soil_and_nutrients: Optional[SoilAndNutrients] = None
    cost_and_economics: Optional[CostAndEconomics] = None

    gis_info: Optional[FieldBlock] = None
    weather_ref: Optional[str] = None
    notes: List[str] = Field(default_factory=list, description="杂项自由见闻与事实备注列表")
    validation_warnings: List[Dict[str, Any]] = Field(default_factory=list, description="软校验警示")
    raw_input: List[str] = Field(default_factory=list, description="农户原始口语输入记录列表（按轮次追加）")

    @field_validator('notes', 'raw_input', mode='before')
    @classmethod
    def clean_string_lists(cls, v):
        """兼容传入单字符串与列表，统一归一化为非空字符串列表。"""
        if v is None:
            return []
        if isinstance(v, str):
            s = v.strip()
            return [s] if s else []
        if isinstance(v, (list, tuple, set)):
            return [str(x).strip() for x in v if str(x).strip()]
        return [str(v).strip()]

    @model_validator(mode='after')
    def validate_chronology_and_rules(self) -> 'AgriculturalRecord':
        """严格硬拦截校验：检查日期时序、物理倒挂与冬小麦自愈。"""
        def _to_d(s: Optional[str]) -> Optional[dt.date]:
            if not s:
                return None
            try:
                return dt.date.fromisoformat(s)
            except Exception:
                return None

        sow_d = _to_d(self.sowing_info.sowing_date)
        seed_d = _to_d(self.sowing_info.seedling_date)
        trans_d = _to_d(self.sowing_info.transplanting_date)
        harv_d = _to_d(self.harvest_info.harvest_date)
        soak_d = _to_d(self.tillage_info.field_soaking_date)
        till_d = _to_d(self.tillage_info.tillage_date)
        pudd_d = _to_d(self.tillage_info.puddling_date)
        level_d = _to_d(self.tillage_info.land_leveling_date)

        # 1. 播种/育秧与移栽
        if sow_d and trans_d and trans_d < sow_d:
            raise ValueError(f"时序冲突硬错误: 移栽日期 ({trans_d}) 不能早于播种日期 ({sow_d})")
        if seed_d and trans_d and trans_d < seed_d:
            raise ValueError(f"时序冲突硬错误: 移栽日期 ({trans_d}) 不能早于育秧日期 ({seed_d})")

        # 2. 播种/移栽与收获
        base_start = trans_d or sow_d or seed_d
        if base_start and harv_d and harv_d < base_start:
            # 冬小麦跨年生长季自愈（秋播 8~12 月，夏收 1~7 月，误填为同一年时自动前推播种年）
            crop = (self.basic_info.crop_type or "").lower()
            if ("wheat" in crop or "麦" in crop) and base_start.month >= 8 and harv_d.month <= 7 and base_start.year == harv_d.year:
                corrected_sow = base_start.replace(year=harv_d.year - 1)
                if sow_d: self.sowing_info.sowing_date = corrected_sow.isoformat()
                if seed_d: self.sowing_info.seedling_date = corrected_sow.isoformat()
                base_start = corrected_sow
            else:
                raise ValueError(f"时序冲突硬错误: 收获日期 ({harv_d}) 不能早于播种/移栽日期 ({base_start})")

        # 3. 泡田与打浆
        if soak_d and pudd_d and pudd_d < soak_d:
            raise ValueError(f"时序冲突硬错误: 打浆日期 ({pudd_d}) 不能早于泡田日期 ({soak_d})")

        # 4. 耕地与平地
        if till_d and level_d and level_d < till_d:
            raise ValueError(f"时序冲突硬错误: 平地日期 ({level_d}) 不能早于耕地日期 ({till_d})")

        # 5. 子农事活动时间锁 (不得晚于收获)
        for idx, f in enumerate(self.fertilization_records, 1):
            f_d = _to_d(f.date)
            if f_d and harv_d and f_d > harv_d:
                raise ValueError(f"施肥记录#{idx} 日期 ({f_d}) 不能晚于收获日期 ({harv_d})")

        for idx, i in enumerate(self.irrigation_records, 1):
            i_d = _to_d(i.date)
            if i_d and harv_d and i_d > harv_d:
                raise ValueError(f"灌溉记录#{idx} 日期 ({i_d}) 不能晚于收获日期 ({harv_d})")

        for idx, p in enumerate(self.plant_protection_records, 1):
            p_d = _to_d(p.date)
            if p_d and harv_d and p_d > harv_d:
                raise ValueError(f"植保记录#{idx} 日期 ({p_d}) 不能晚于收获日期 ({harv_d})")

        return self



def soft_validate(record: AgriculturalRecord) -> List[Dict[str, Any]]:
    """对农艺指标进行业务合理性软检查，超出常规经验阈值时生成警示说明。"""
    warnings: List[Dict[str, Any]] = []

    def _warn(path: str, msg: str, severity: str = "advisory"):
        warnings.append({"field_path": path, "message": msg, "severity": severity})

    crop = (record.basic_info.crop_type or "").lower()
    if "rice" in crop or "水稻" in crop or "稻" in crop:
        crop_key = "rice"
    elif "spring" in crop or "春" in crop or "夏" in crop:
        crop_key = "spring_wheat"
    else:
        crop_key = "winter_wheat"

    # 1. 播种量检查 (kg/亩)
    sow_rate = record.sowing_info.seed_rate_kg_per_mu
    if sow_rate is not None:
        lo, hi = SEEDING_RATES_KG.get(crop_key, (5.0, 30.0))
        if sow_rate > hi * 1.5:
            _warn("sowing_info.seed_rate_kg_per_mu",
                  f"播种量 {sow_rate} kg/亩 偏高 (常规为 {lo}-{hi} kg/亩)，请确认。")
        elif sow_rate < lo * 0.5:
            _warn("sowing_info.seed_rate_kg_per_mu",
                  f"播种量 {sow_rate} kg/亩 偏低 (常规为 {lo}-{hi} kg/亩)，请确认。")

    # 2. 播深与耕深
    depth = record.sowing_info.sowing_depth_cm
    if depth is not None and depth > 7.0:
        _warn("sowing_info.sowing_depth_cm", f"播种深度 {depth} cm 偏深 (常规 2-4 cm)，可能影响出苗率。")

    till_depth = record.tillage_info.tillage_depth_cm
    if till_depth is not None and till_depth > 40.0:
        _warn("tillage_info.tillage_depth_cm", f"耕地深度 {till_depth} cm 超出常规深耕范围 (常规 15-30 cm)。")

    # 3. 施肥单次用量检查 (kg/亩，兼顾偏高与偏低)
    for idx, f in enumerate(record.fertilization_records, 1):
        amt = f.amount_kg_per_mu
        ftype = f.fertilizer_type or f.period or ""
        if amt is not None:
            fert_name = "肥料"
            lo, hi = AMOUNT_THRESHOLDS_KG["default"]
            for k in ("尿素", "复合肥", "磷酸二铵"):
                if k in ftype:
                    fert_name = k
                    lo, hi = AMOUNT_THRESHOLDS_KG[k]
                    break

            if amt > hi:
                _warn(f"fertilization_records[{idx-1}].amount_kg_per_mu",
                      f"第{idx}次施肥: {fert_name}用量 {amt} kg/亩 偏高 (常规范围 {lo}-{hi} kg/亩)，请确认。")
            elif amt < lo:
                _warn(f"fertilization_records[{idx-1}].amount_kg_per_mu",
                      f"第{idx}次施肥: {fert_name}用量 {amt} kg/亩 偏低 (常规范围 {lo}-{hi} kg/亩)，请确认单位是否为斤或克。")

    # 4. 收获产量检查 (kg/亩)
    yld = record.harvest_info.yield_kg_per_mu
    if yld is not None:
        lo, hi = YIELD_RANGES_KG.get(crop_key, (200.0, 800.0))
        if yld > hi * 1.3:
            _warn("harvest_info.yield_kg_per_mu",
                  f"产量提示: 亩产 {yld} kg/亩 (即 {yld*2:.0f} 斤/亩) 超出常规高产区间 ({lo}-{hi} kg/亩)，请核对。")
        elif yld < lo * 0.5:
            _warn("harvest_info.yield_kg_per_mu",
                  f"产量偏低: 亩产 {yld} kg/亩 (即 {yld*2:.0f} 斤/亩)，请确认无误。")

    # 5. 未来日期检查
    today = dt.date.today()
    for d_field, d_val, label in [
        ("sowing_info.sowing_date", record.sowing_info.sowing_date, "播种日期"),
        ("sowing_info.transplanting_date", record.sowing_info.transplanting_date, "移栽日期"),
        ("harvest_info.harvest_date", record.harvest_info.harvest_date, "收获日期"),
    ]:
        if d_val:
            try:
                if dt.date.fromisoformat(d_val) > today:
                    _warn(d_field, f"{label} {d_val} 晚于当前日期 ({today})，请确认年份。")
            except Exception:
                pass

    return warnings

