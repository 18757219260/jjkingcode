"""分轮农事调查模型与业务校验；保持原有斤/亩字段和导入接口。"""
import re
import uuid
import datetime as dt
from typing import Optional, List, Literal, Any, Dict
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, ValidationError

if __package__:
    from .parsing import clean_and_parse_date, clean_and_parse_float, clean_and_parse_number
else:
    from parsing import clean_and_parse_date, clean_and_parse_float, clean_and_parse_number

# --- 常量定义 ---

AMOUNT_THRESHOLDS = {
    "尿素": (5, 50), "复合肥": (10, 100), "磷酸二铵": (10, 60), "default": (1, 200)
}

YIELD_RANGES   = {"winter_wheat": (400, 1300), "spring_wheat": (300, 1100), "rice": (700, 1700)}
SEEDING_RATES  = {"winter_wheat": (15, 35),    "spring_wheat": (25, 45),    "rice": (3, 10)}
COST_RANGE     = (0, 5000)

SOIL_TEXTURES = {"砂土", "壤土", "黏土", "砂壤土", "黏壤土"}
SOIL_NUTRIENT_RANGES = {
    "soil_organic_matter": (5, 50),    # 有机质 g/kg
    "soil_available_n":    (30, 200),  # 碱解氮 mg/kg
    "soil_available_p":    (3, 80),    # 有效磷 mg/kg
    "soil_available_k":    (50, 400),  # 速效钾 mg/kg
    "soil_ph":             (4.5, 9.0), # pH
}
PREVIOUS_CROPS = {"小麦", "水稻", "玉米", "大豆", "油菜", "休闲", "马铃薯", "甘薯", "棉花", "花生"}
TILLAGE_METHODS = {"秸秆全量还田", "深耕翻", "深松", "旋耕", "免耕"}

STAGE_LABELS = {
    "planting": "播种日期", "emergence": "出苗期", "overwintering": "越冬期", "greening": "返青期",
    "tillering": "分蘖期", "seedling": "育秧期", "transplanting": "移栽期", "jointing": "拔节期",
    "booting": "孕穗期", "heading": "抽穗期", "flowering": "开花期", "filling": "灌浆期",
    "maturity": "成熟期", "harvest": "收获日期",
}

COST_FIELDS = {
    "seed_cost_per_mu": "种子成本", "fertilizer_cost_per_mu": "肥料成本",
    "pesticide_cost_per_mu": "农药成本", "irrigation_cost_per_mu": "灌溉成本",
    "machinery_cost_per_mu": "机械成本", "land_rent_per_mu": "土地租金",
    "selling_price_per_mu": "售卖价格",
}

# 集中维护非负字段及报错标签
NON_NEGATIVE_CHECKS = {
    "yield_jin_per_mu": "亩产量", "seeding_rate_jin_per_mu": "播种量",
    "base_seedlings_wan_per_mu": "基本苗", "soil_bulk_density": "土壤容重",
    "soil_organic_matter": "土壤有机质", "soil_available_n": "碱解氮",
    "soil_available_p": "有效磷", "soil_available_k": "速效钾",
    "base_fertilizer_amount_jin_per_mu": "底肥用量",
    **COST_FIELDS
}


# --- 核心数据结构 ---

class FieldBlock(BaseModel):
    """地块引用结构。"""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: Optional[str] = None
    geojson_ref: Optional[str] = None
    feature_index: int = 0
    area_mu: Optional[float] = None
    center_lon: Optional[float] = None
    center_lat: Optional[float] = None


class FertilizationRecord(BaseModel):
    """单次施肥记录。"""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    date: Optional[dt.date] = None
    fertilizer_type: Optional[Literal["底肥", "追肥"]] = None
    fertilizer_name: Optional[str] = None
    npk_ratio: Optional[str] = None
    amount_jin_per_mu: Optional[float] = None
    method: Optional[Literal["撒施", "无人机", "水肥一体"]] = None
    growth_stage: Optional[str] = None

    _val_date   = field_validator("date", mode="before")(clean_and_parse_date)
    _val_amount = field_validator("amount_jin_per_mu", mode="before")(clean_and_parse_float)

    @model_validator(mode="after")
    def validate_limits(self) -> "FertilizationRecord":
        if self.amount_jin_per_mu is not None and self.amount_jin_per_mu < 0:
            raise ValueError(f"施肥用量不能为负值，当前为 {self.amount_jin_per_mu} 斤。")
        return self


class IrrigationRecord(BaseModel):
    """单次灌溉记录。"""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    date: Optional[dt.date] = None
    amount_mm: Optional[float] = None
    method: Optional[Literal[
        "小白龙", "软管灌溉", "喷灌", "微喷灌", "滴灌", "畦灌", "河灌", "地下水灌"
    ]] = None
    growth_stage: Optional[str] = None

    _val_date = field_validator("date", mode="before")(clean_and_parse_date)

    @field_validator("amount_mm", mode="before")
    @classmethod
    def parse_irrigation_amount(cls, v: Any) -> Any:
        if isinstance(v, str):
            val_str = v.strip().replace(" ", "")
            m_fang = re.match(r"^([\d\.]+)(?:方|立方米|立方)(?:/亩|每亩)?$", val_str)
            if m_fang:
                return float(m_fang.group(1)) * 1.5
            m_mm = re.match(r"^([\d\.]+)(?:mm|毫米)?(?:/亩|每亩)?$", val_str)
            if m_mm:
                return float(m_mm.group(1))
        return clean_and_parse_number(v)

    @model_validator(mode="after")
    def validate_amount(self) -> "IrrigationRecord":
        if self.amount_mm is not None and self.amount_mm <= 0:
            raise ValueError(f"灌水量不能为负数或零，当前为 {self.amount_mm} mm。")
        return self


class ProtectionRecord(BaseModel):
    """单次植保防治记录（打药防虫、治病、打草）。"""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    date: Optional[dt.date] = None
    target: Optional[str] = None
    chemical_name: Optional[str] = None
    amount_per_mu: Optional[str] = None
    method: Optional[Literal["撒施", "无人机", "喷雾器"]] = None
    growth_stage: Optional[str] = None

    _val_date = field_validator("date", mode="before")(clean_and_parse_date)


class CropRecord(BaseModel):
    """单一作物完整农事记录。"""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    crop_type: Literal["winter_wheat", "spring_wheat", "rice"]

    # 地块关联
    field_block: Optional[FieldBlock] = None

    # 基本信息
    area_mu: Optional[float] = None
    variety: Optional[str] = None
    planting_date: Optional[dt.date] = None                      # 播种期
    emergence_date: Optional[dt.date] = None                     # 出苗期 (通用)
    overwintering_date: Optional[dt.date] = None                 # 越冬期 (仅 winter_wheat)
    greening_date: Optional[dt.date] = None                      # 返青期 (仅 winter_wheat)
    tillering_date: Optional[dt.date] = None                     # 分蘖期 (通用)
    seedling_date: Optional[dt.date] = None                      # 育秧期 (仅 rice)
    transplanting_date: Optional[dt.date] = None                 # 移栽期 (仅 rice)
    jointing_date: Optional[dt.date] = None                      # 拔节期 (通用)
    booting_date: Optional[dt.date] = None                       # 孕穗期 (通用)
    heading_date: Optional[dt.date] = None                       # 抽穗期 (通用)
    flowering_date: Optional[dt.date] = None                     # 开花期 (通用)
    filling_date: Optional[dt.date] = None                       # 灌浆期 (通用)
    maturity_stage: Optional[dt.date] = None                     # 成熟期 (通用)
    harvest_date: Optional[dt.date] = None                       # 收获日期 (通用)

    seeding_rate_jin_per_mu: Optional[float] = None
    base_seedlings_wan_per_mu: Optional[float] = None
    base_fertilizer_amount_jin_per_mu: Optional[float] = None
    base_fertilizer_name: Optional[str] = None

    # 土壤与轮作
    soil_texture: Optional[str] = None
    soil_test_available: Optional[bool] = None
    soil_organic_matter: Optional[float] = None
    soil_available_n: Optional[float] = None
    soil_available_p: Optional[float] = None
    soil_available_k: Optional[float] = None
    soil_ph: Optional[float] = None
    soil_data_source: Optional[Literal["farmer", "soil_test", "soilgrids"]] = None
    soil_bulk_density: Optional[float] = None
    previous_crop: Optional[str] = None
    tillage_methods: List[str] = Field(default_factory=list)

    # 动态列表与备注
    topdressings: List[FertilizationRecord] = Field(default_factory=list)
    irrigations:   List[IrrigationRecord]    = Field(default_factory=list)
    protections:   List[ProtectionRecord]    = Field(default_factory=list)
    notes:         List[str]                 = Field(default_factory=list)

    yield_jin_per_mu: Optional[float] = None
    moisture_content: Optional[float] = None

    # 成本明细
    seed_cost_per_mu: Optional[float] = None
    fertilizer_cost_per_mu: Optional[float] = None
    pesticide_cost_per_mu: Optional[float] = None
    irrigation_cost_per_mu: Optional[float] = None
    machinery_cost_per_mu: Optional[float] = None
    land_rent_per_mu: Optional[float] = None
    selling_price_per_mu: Optional[float] = None

    weather_ref: Optional[str] = None

    # 清洗注册
    _val_dates = field_validator(
        "planting_date", "emergence_date", "overwintering_date", "greening_date",
        "tillering_date", "seedling_date", "transplanting_date", "jointing_date",
        "booting_date", "heading_date", "flowering_date", "filling_date",
        "maturity_stage", "harvest_date",
        mode="before"
    )(clean_and_parse_date)
    
    _val_floats = field_validator(
        "area_mu", "base_seedlings_wan_per_mu", "moisture_content",
        "soil_organic_matter", "soil_available_n", "soil_available_p",
        "soil_available_k", "soil_ph", "soil_bulk_density",
        "seed_cost_per_mu", "fertilizer_cost_per_mu", "pesticide_cost_per_mu",
        "irrigation_cost_per_mu", "machinery_cost_per_mu", "land_rent_per_mu", "selling_price_per_mu",
        mode="before"
    )(clean_and_parse_number)

    _val_weights = field_validator(
        "seeding_rate_jin_per_mu", "yield_jin_per_mu", "base_fertilizer_amount_jin_per_mu",
        mode="before"
    )(clean_and_parse_float)

    @model_validator(mode="after")
    def validate_crop_business_rules(self) -> "CropRecord":
        self._merge_base_fertilizer()
        self._self_heal_winter_wheat_years()
        self._check_date_chain()
        self._check_stage_gaps()
        self._check_activity_time_locks()
        self._check_enum_fields()
        self._check_impossible_values()
        return self

    def _merge_base_fertilizer(self) -> None:
        """topdressings 里的底肥记录自动并入 base_fertilizer_*，不在追肥列表保留。"""
        cleaned_topdressings = []
        for record in self.topdressings:
            is_base = (record.fertilizer_type == "底肥") or (
                record.fertilizer_type is None and record.fertilizer_name and
                any(k in record.fertilizer_name for k in ["底肥", "基肥", "打底"])
            )
            if is_base:
                if record.amount_jin_per_mu is not None:
                    self.base_fertilizer_amount_jin_per_mu = (
                        self.base_fertilizer_amount_jin_per_mu or 0.0
                    ) + record.amount_jin_per_mu
                if record.fertilizer_name:
                    self.base_fertilizer_name = (
                        record.fertilizer_name if self.base_fertilizer_name is None
                        else f"{self.base_fertilizer_name}、{record.fertilizer_name}"
                    )
            else:
                cleaned_topdressings.append(record)
        self.topdressings = cleaned_topdressings

    def _self_heal_winter_wheat_years(self) -> None:
        """冬小麦跨年秋播：秋播段年份未回退时，整组秋播日期退回前一年。"""
        if self.crop_type != "winter_wheat":
            return
        aw_fields = ("planting_date", "emergence_date", "tillering_date", "overwintering_date")
        ss_fields = ("greening_date", "jointing_date", "booting_date", "heading_date",
                     "flowering_date", "filling_date", "maturity_stage", "harvest_date")
        
        ss_dates = [getattr(self, f) for f in ss_fields if getattr(self, f) is not None]
        if not ss_dates:
            return
        max_ss_year = max(d.year for d in ss_dates)

        for field_name in aw_fields:
            d = getattr(self, field_name)
            if d and d.month >= 8 and d.year >= max_ss_year:
                setattr(self, field_name, d.replace(year=d.year - 1))

    def _check_date_chain(self) -> None:
        """严格时序校验：分作物建立独立完整的发育时序轴。"""
        crop = self.crop_type
        if crop == "winter_wheat":
            date_chain = [
                ("播种日期", self.planting_date), ("出苗期", self.emergence_date),
                ("越冬期", self.overwintering_date), ("返青期", self.greening_date),
                ("拔节期", self.jointing_date), ("孕穗期", self.booting_date),
                ("抽穗期", self.heading_date), ("开花期", self.flowering_date),
                ("灌浆期", self.filling_date), ("成熟期", self.maturity_stage),
                ("收获日期", self.harvest_date)
            ]
        elif crop == "spring_wheat":
            date_chain = [
                ("播种日期", self.planting_date), ("出苗期", self.emergence_date),
                ("分蘖期", self.tillering_date), ("拔节期", self.jointing_date),
                ("孕穗期", self.booting_date), ("抽穗期", self.heading_date),
                ("开花期", self.flowering_date), ("灌浆期", self.filling_date),
                ("成熟期", self.maturity_stage), ("收获日期", self.harvest_date)
            ]
        else:  # rice
            date_chain = [
                ("播种日期", self.planting_date), ("育秧期", self.seedling_date),
                ("出苗期", self.emergence_date), ("移栽期", self.transplanting_date),
                ("分蘖期", self.tillering_date), ("拔节期", self.jointing_date),
                ("孕穗期", self.booting_date), ("抽穗期", self.heading_date),
                ("开花期", self.flowering_date), ("灌浆期", self.filling_date),
                ("成熟期", self.maturity_stage), ("收获日期", self.harvest_date)
            ]

        if crop == "winter_wheat" and self.tillering_date is not None:
            t = self.tillering_date
            if self.overwintering_date and t <= self.overwintering_date:
                if self.emergence_date and t < self.emergence_date:
                    raise ValueError(f"作物时间线逻辑冲突：分蘖期（{t}）不能早于出苗期（{self.emergence_date}）。")
            else:
                if self.greening_date and t < self.greening_date:
                    raise ValueError(f"作物时间线逻辑冲突：分蘖期（{t}）不能早于返青期（{self.greening_date}）。")
                if self.jointing_date and t > self.jointing_date:
                    raise ValueError(f"作物时间线逻辑冲突：分蘖期（{t}）不能晚于拔节期（{self.jointing_date}）。")

        active_nodes = [(name, d) for name, d in date_chain if d is not None]
        for i in range(len(active_nodes) - 1):
            curr_name, curr_date = active_nodes[i]
            next_name, next_date = active_nodes[i + 1]
            if curr_date > next_date:
                raise ValueError(f"作物时间线逻辑冲突：{curr_name}（{curr_date}）不能晚于 {next_name}（{next_date}）。")

    def _check_stage_gaps(self) -> None:
        """关键生育期间隔校验（生理积温物理间隔下限限制）。"""
        crop = self.crop_type
        stage_dates = {
            k: getattr(self, f"{k}_stage" if k == "maturity" else f"{k}_date")
            for k in STAGE_LABELS
        }

        if crop == "winter_wheat":
            MIN_STAGE_GAPS = {
                ("planting", "emergence"): 3, ("emergence", "tillering"): 7,
                ("tillering", "overwintering"): 15, ("overwintering", "greening"): 30,
                ("greening", "jointing"): 15, ("jointing", "booting"): 10,
                ("booting", "heading"): 5, ("heading", "flowering"): 3,
                ("flowering", "filling"): 3, ("filling", "maturity"): 15,
                ("maturity", "harvest"): 1,
            }
            if (self.tillering_date and self.overwintering_date
                    and self.tillering_date >= self.overwintering_date):
                MIN_STAGE_GAPS = {k: v for k, v in MIN_STAGE_GAPS.items()
                                  if k != ("tillering", "overwintering")}
                if self.tillering_date > self.overwintering_date:
                    MIN_STAGE_GAPS[("greening", "tillering")] = 5
        elif crop == "spring_wheat":
            MIN_STAGE_GAPS = {
                ("planting", "emergence"): 3, ("emergence", "tillering"): 7,
                ("tillering", "jointing"): 10, ("jointing", "booting"): 10,
                ("booting", "heading"): 5, ("heading", "flowering"): 3,
                ("flowering", "filling"): 3, ("filling", "maturity"): 15,
                ("maturity", "harvest"): 1,
            }
        else:  # rice
            MIN_STAGE_GAPS = {
                ("planting", "emergence"): 3, ("seedling", "emergence"): 3,
                ("seedling", "transplanting"): 15, ("transplanting", "tillering"): 5,
                ("tillering", "jointing"): 15, ("jointing", "booting"): 10,
                ("booting", "heading"): 7, ("heading", "flowering"): 3,
                ("flowering", "filling"): 3, ("filling", "maturity"): 15,
                ("maturity", "harvest"): 1,
            }

        for (a_key, b_key), min_days in MIN_STAGE_GAPS.items():
            date_a = stage_dates.get(a_key)
            date_b = stage_dates.get(b_key)
            if date_a is None or date_b is None:
                continue
            if (date_b - date_a).days < min_days:
                raise ValueError(
                    f"{STAGE_LABELS.get(a_key, a_key)}（{date_a}）到"
                    f"{STAGE_LABELS.get(b_key, b_key)}（{date_b}）间隔不足 {min_days} 天。"
                )

    def _check_activity_time_locks(self) -> None:
        """动态农事时间锁：子记录日期必须落在播种与收获区间内。"""
        lower_bound = self.planting_date
        upper_bound = self.harvest_date
        lock_groups = [
            ("topdressings", "追肥记录", "施肥"),
            ("irrigations", "灌溉记录", "浇水"),
            ("protections", "植保记录", "防治"),
        ]
        for attr_name, record_label, action in lock_groups:
            for idx, item in enumerate(getattr(self, attr_name)):
                if not item.date:
                    continue
                if lower_bound and item.date < lower_bound:
                    raise ValueError(f"{record_label} #{idx+1} {action}时间不能早于播种时间（{lower_bound}）。")
                if upper_bound and item.date > upper_bound:
                    raise ValueError(f"{record_label} #{idx+1} {action}时间不能晚于收获时间（{upper_bound}）。")

    def _check_enum_fields(self) -> None:
        """土壤质地、前茬作物、耕作方式枚举校验。"""
        if self.soil_texture is not None and self.soil_texture not in SOIL_TEXTURES:
            raise ValueError(f"土壤质地 '{self.soil_texture}' 不在支持列表中。可选：{'/'.join(sorted(SOIL_TEXTURES))}。")
        if self.previous_crop is not None and self.previous_crop not in PREVIOUS_CROPS:
            raise ValueError(f"前茬作物 '{self.previous_crop}' 不在支持列表中。可选：{'/'.join(sorted(PREVIOUS_CROPS))}。")
        for method in self.tillage_methods:
            if method not in TILLAGE_METHODS:
                raise ValueError(f"耕作方式 '{method}' 不在支持列表中。可选：{'/'.join(sorted(TILLAGE_METHODS))}。")

    def _check_impossible_values(self) -> None:
        """不可能值的硬校验：集中校验非负、范围越界与字段兼容性。"""
        # 1. 集中非负检查
        for field_name, label in NON_NEGATIVE_CHECKS.items():
            val = getattr(self, field_name)
            if val is not None and val < 0:
                raise ValueError(f"{label}不能为负值，当前为 {val}。")

        # 2. 严格范围与特殊约束
        if self.area_mu is not None and self.area_mu <= 0:
            raise ValueError(f"地块面积必须大于0，当前为 {self.area_mu} 亩。")
        if self.moisture_content is not None and not (0 <= self.moisture_content <= 100):
            raise ValueError(f"含水量必须在 0-100% 之间，当前为 {self.moisture_content} %。")
        if self.soil_ph is not None and not (0 <= self.soil_ph <= 14):
            raise ValueError(f"土壤pH必须在 0-14 之间，当前为 {self.soil_ph}。")

        # 3. 不兼容生育期字段
        crop = self.crop_type
        if crop != "winter_wheat":
            if self.overwintering_date is not None:
                raise ValueError(f"{crop} 不适用越冬期 (overwintering_date)，仅冬小麦适用。")
            if self.greening_date is not None:
                raise ValueError(f"{crop} 不适用返青期 (greening_date)，仅冬小麦适用。")
        if crop != "rice":
            if self.seedling_date is not None:
                raise ValueError(f"{crop} 不适用育秧期 (seedling_date)，仅水稻适用。")
            if self.transplanting_date is not None:
                raise ValueError(f"{crop} 不适用移栽期 (transplanting_date)，仅水稻适用。")


# --- 顶层容器 ---

class FarmerSurveyRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    field_location: Optional[str] = None
    winter_wheat: Optional[CropRecord] = None
    spring_wheat: Optional[CropRecord] = None
    rice: Optional[CropRecord] = None
    validation_warnings: List[Dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_single_crop(self) -> "FarmerSurveyRecord":
        """调查记录必须且只能包含一种作物。"""
        filled = [name for name, c in (("winter_wheat", self.winter_wheat),
                                       ("spring_wheat", self.spring_wheat),
                                       ("rice", self.rice)) if c is not None]
        if len(filled) != 1:
            if not filled:
                raise ValueError("调查记录至少需要一种作物（winter_wheat/spring_wheat/rice 至少填一个）。")
            raise ValueError(f"调查记录只能包含一种作物，当前同时包含：{'、'.join(filled)}。")
        crop = getattr(self, filled[0])
        if crop.crop_type != filled[0]:
            raise ValueError(f"作物键 {filled[0]} 与 crop_type={crop.crop_type} 不一致。")
        return self


# --- 错误提取扁平化工具辅助 ---

def collect_validation_errors(e: ValidationError) -> Dict[str, str]:
    """将 Pydantic 嵌套报错转换为扁平化 JSON 路径 (JSON Path)。"""
    flat_errors = {}
    for error in e.errors():
        path_segments = [str(segment) if isinstance(segment, int) else segment for segment in error['loc']]
        flat_path = ".".join(path_segments) or "(root)"
        if flat_path in flat_errors:
            flat_errors[flat_path] += "；" + error['msg']
        else:
            flat_errors[flat_path] = error['msg']
    return flat_errors


# --- 软校验：范围检查（提示农户确认） ---

def soft_validate(record: "CropRecord") -> List[Dict[str, Any]]:
    """对已通过硬校验的记录做范围软检查，返回警告列表。"""
    warnings: List[Dict[str, Any]] = []
    crop = record.crop_type

    def _check(field_path: str, value: Any, label: str, lo: float, hi: float,
               unit: str = "", over_pct_threshold: float = 20.0) -> None:
        if value is None or (lo <= value <= hi):
            return
        over_pct = (value - hi) / hi * 100 if value > hi else (lo - value) / lo * 100
        severity = "advisory" if over_pct <= over_pct_threshold else "suspicious"
        direction = "偏高" if value > hi else "偏低"
        warnings.append({
            "field_path": field_path,
            "message": f"{label} {value}{unit} {direction}于常规范围 ({lo}-{hi}{unit})，请确认无误。",
            "severity": severity,
        })

    # 1. 产量 / 播种量 / 基本苗 / 含水量
    if crop in YIELD_RANGES:
        lo, hi = YIELD_RANGES[crop]
        _check("yield_jin_per_mu", record.yield_jin_per_mu, "亩产量", lo, hi, "斤/亩")
    if crop in SEEDING_RATES:
        lo, hi = SEEDING_RATES[crop]
        _check("seeding_rate_jin_per_mu", record.seeding_rate_jin_per_mu, "播种量", lo, hi, "斤/亩")
    base_seedlings_range = (12, 35) if crop == "winter_wheat" else (15, 35) if crop == "spring_wheat" else (4, 25)
    _check("base_seedlings_wan_per_mu", record.base_seedlings_wan_per_mu,
           "基本苗", base_seedlings_range[0], base_seedlings_range[1], "万株/亩")
    moisture_range = (10, 16) if crop in ("winter_wheat", "spring_wheat") else (12, 18)
    _check("moisture_content", record.moisture_content, "含水量", moisture_range[0], moisture_range[1], "%")

    # 2. 底肥与追肥用量
    _check("base_fertilizer_amount_jin_per_mu", record.base_fertilizer_amount_jin_per_mu, "底肥亩用量", 1, 200, "斤/亩")
    for idx, top in enumerate(record.topdressings):
        if top.amount_jin_per_mu is None or not top.fertilizer_name:
            continue
        name = top.fertilizer_name
        lo, hi = AMOUNT_THRESHOLDS["default"]
        for k in sorted([k for k in AMOUNT_THRESHOLDS if k != "default"], key=len, reverse=True):
            if k in name:
                lo, hi = AMOUNT_THRESHOLDS[k]
                break
        _check(f"topdressings[{idx}].amount_jin_per_mu", top.amount_jin_per_mu,
               f"追肥#{idx+1}（{name}）亩用量", lo, hi, "斤/亩")

    # 3. 灌溉量区间
    for idx, irr in enumerate(record.irrigations):
        if irr.amount_mm is not None:
            _check(f"irrigations[{idx}].amount_mm", irr.amount_mm, f"灌溉#{idx+1}灌水量", 0, 200, "mm", over_pct_threshold=50.0)

    # 4. 土壤养分区间
    soil_measured = record.soil_test_available is not False
    inferred_soil = record.soil_data_source == "soilgrids"
    nutrient_fields = {
        "soil_organic_matter": ("有机质", record.soil_organic_matter),
        "soil_available_n":    ("碱解氮", record.soil_available_n),
        "soil_available_p":    ("有效磷", record.soil_available_p),
        "soil_available_k":    ("速效钾", record.soil_available_k),
        "soil_ph":             ("pH", record.soil_ph),
    }
    if not soil_measured:
        if record.soil_data_source == "soil_test":
            warnings.append({"field_path": "soil_data_source", "message": "来源标记为测土，但农户表示没测过土，请核实。", "severity": "suspicious"})
        elif inferred_soil and any(v is not None for _, v in nutrient_fields.values()):
            warnings.append({"field_path": "soil_data_source", "message": "土壤养分为系统区域推断参考值，建议实测校准。", "severity": "advisory"})
        elif not inferred_soil and any(v is not None for _, v in nutrient_fields.values()):
            warnings.append({"field_path": "soil_test_available", "message": "农户表示没测过土，但仍提供了土壤养分数据，请确认数据来源。", "severity": "suspicious"})
    else:
        for key, (label, value) in nutrient_fields.items():
            if value is not None:
                lo, hi = SOIL_NUTRIENT_RANGES[key]
                unit = "" if key == "soil_ph" else (" g/kg" if key == "soil_organic_matter" else " mg/kg")
                _check(key, value, f"土壤{label}", lo, hi, unit)
    _check("soil_bulk_density", record.soil_bulk_density, "土壤容重", 0.8, 1.8, " g/cm³")

    # 5. 各项成本区间
    cost_lo, cost_hi = COST_RANGE
    for cost_field, cost_label in COST_FIELDS.items():
        cost_value = getattr(record, cost_field)
        if cost_value is not None:
            _check(cost_field, cost_value, cost_label, cost_lo, cost_hi, "元/亩")

    # 6. 未来日期提示（动态复用 STAGE_LABELS）
    today = dt.date.today()
    for stage, label in STAGE_LABELS.items():
        field_name = f"{stage}_stage" if stage == "maturity" else f"{stage}_date"
        d = getattr(record, field_name, None)
        if d and d > today:
            warnings.append({
                "field_path": field_name,
                "message": f"{label} {d} 晚于今天（{today}），请确认年份或日期。",
                "severity": "advisory",
            })

    activity_groups = [
        ("topdressings", record.topdressings, "追肥"),
        ("irrigations", record.irrigations, "灌溉"),
        ("protections", record.protections, "植保"),
    ]
    for attr, items, label in activity_groups:
        for idx, item in enumerate(items):
            if item.date is not None and item.date > today:
                warnings.append({
                    "field_path": f"{attr}[{idx}].date",
                    "message": f"{label}#{idx+1} 日期 {item.date} 晚于今天（{today}），请确认年份或日期。",
                    "severity": "advisory",
                })

    return warnings