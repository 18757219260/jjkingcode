# schema.py
"""Pydantic 校验模型 — 网页端 Agent 数据格式对齐与校验标准。

支持三种作物模式：
  winter_wheat  — 冬小麦（含出苗、分蘖、越冬、返青、拔节、孕穗、抽穗、开花、灌浆、成熟）
  spring_wheat  — 春小麦/夏小麦（含出苗、分蘖、拔节、孕穗、抽穗、开花、灌浆、成熟）
  rice          — 水稻（含出苗、育秧、移栽、分蘖、拔节、孕穗、抽穗、开花、灌浆、成熟）
"""
import re
import uuid
import datetime as dt
from typing import Optional, List, Literal, Any, Dict
from zhdate import ZhDate as _ZhDate
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, ValidationError

_LUNAR_EXPLICIT = re.compile(r'^(农历|阴历)')

_LUNAR_IMPLICIT = re.compile(r'初[一二三四五六七八九十]|廿[一二三四五六七八九]|十[一二三四五六七八九]|二十|三十(?![日号])|正月|腊月')

_CHINESE_DAY = {
    '初一': 1, '初二': 2, '初三': 3, '初四': 4, '初五': 5,
    '初六': 6, '初七': 7, '初八': 8, '初九': 9, '初十': 10,
    '十一': 11, '十二': 12, '十三': 13, '十四': 14, '十五': 15,
    '十六': 16, '十七': 17, '十八': 18, '十九': 19, '二十': 20,
    '廿一': 21, '廿二': 22, '廿三': 23, '廿四': 24, '廿五': 25,
    '廿六': 26, '廿七': 27, '廿八': 28, '廿九': 29, '三十': 30,
}
_CHINESE_MONTH = {
    '正': 1, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6,
    '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12, '腊': 12,
}


def _try_parse_lunar(raw: str) -> 'Optional[dt.date]':
    """将农历字符串换算为公历 date。失败返回 None。"""
    s = _LUNAR_EXPLICIT.sub('', raw).strip()
    year = dt.datetime.now().year
    m_year = re.search(r'(\d{4})[-/年]', s)
    if m_year:
        year = int(m_year.group(1))
        s = s[m_year.end():]
    m_month = re.search(r'([正一二三四五六七八九十腊]{1,2})月', s)
    if not m_month:
        return None
    month_ch = m_month.group(1)
    month = _CHINESE_MONTH.get(month_ch)
    if not month:
        return None
    day = None
    for ch_day, num in sorted(_CHINESE_DAY.items(), key=lambda x: -len(x[0])):
        if ch_day in s:
            day = num
            break
    if day is None:
        m_day = re.search(r'(\d{1,2})[日号]?', s[m_month.end():])
        if m_day:
            day = int(m_day.group(1))
    if day is None:
        day = 15
    try:
        return _ZhDate(year, month, day).to_datetime().date()
    except Exception:
        if day == 30:
            try:
                return _ZhDate(year, month, 29).to_datetime().date()
            except Exception:
                pass
        return None

# --- 常量定义 ---

AMOUNT_THRESHOLDS = {
    "尿素": (5, 50), "复合肥": (10, 100), "磷酸二铵": (10, 60), "default": (1, 200)
}

YIELD_RANGES   = {"winter_wheat": (400, 1200), "spring_wheat": (300, 1000), "rice": (800, 1500)}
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

# --- 清洗与安全解析器 ---

def clean_and_parse_date(v: Any) -> Optional[dt.date]:
    """自愈日期解析"""
    if not v:
        return None
    if isinstance(v, (dt.date, dt.datetime)):
        return v if isinstance(v, dt.date) else v.date()
    if isinstance(v, str):
        v = v.strip()
        # 农历检测：明确标注"农历/阴历" 或 含初X/廿X/正月/腊月 → 自动换算为公历
        if _LUNAR_EXPLICIT.match(v) or _LUNAR_IMPLICIT.search(v):
            solar = _try_parse_lunar(v)
            if solar:
                return solar
            # 换算失败（无法解析该农历表达式）→ 继续走普通解析
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try: return dt.datetime.strptime(v, fmt).date()
            except ValueError: continue
        m = re.search(r"(?:(\d{4})[-/年])?(\d{1,2})[-/月](\d{1,2})[日号]?", v)
        if m:
            y, mon, d = m.groups()
            year = int(y) if y else dt.datetime.now().year
            try: return dt.date(year, int(mon), int(d))
            except ValueError: pass
        m_month = re.search(r"(?:(\d{4})[-/年])?(\d{1,2})月", v)
        if m_month:
            y, mon = m_month.groups()
            year = int(y) if y else dt.datetime.now().year
            try: return dt.date(year, int(mon), 15)
            except ValueError: pass
    raise ValueError(f"无法识别的日期 '{v}'，请指明月和日（如：6月20日）。")


def clean_and_parse_float(v: Any) -> Optional[float]:
    """清洗数值，支持常见农事单位自动换算"""
    if v is None or v == "": return None
    if isinstance(v, (int, float)): return float(v)
    if isinstance(v, str):
        val_str = v.strip().replace(" ", "")
        # 自动转换 公斤/kg 为 斤
        m_kg = re.match(r"^([\d\.]+)(?:公斤|kg|KG)$", val_str)
        if m_kg:
            return float(m_kg.group(1)) * 2.0
        # 去除"斤"或"/亩"等常规后缀
        m_jin = re.match(r"^([\d\.]+)(?:斤)?(?:/亩|每亩)?$", val_str)
        if m_jin:
            return float(m_jin.group(1))
        try: return float(val_str)
        except ValueError:
            raise ValueError(
                f"包含非标单位 '{v}'，请提供具体数字。"
                f"如不确定，请告知1桶/1袋大约多少斤。"
            )
    return float(v)


# --- 核心数据结构 ---

class FieldBlock(BaseModel):
    """地块引用结构。"""
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    geojson_ref: Optional[str] = None
    feature_index: int = 0
    area_mu: Optional[float] = None
    center_lon: Optional[float] = None
    center_lat: Optional[float] = None


class FertilizationRecord(BaseModel):
    """单次施肥记录。"""
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    date: Optional[dt.date] = None
    fertilizer_type: Optional[Literal["底肥", "追肥"]] = None
    fertilizer_name: Optional[str] = None
    npk_ratio: Optional[str] = None
    amount_jin_per_mu: Optional[float] = None
    method: Optional[Literal["撒施", "无人机", "水肥一体"]] = None
    growth_stage: Optional[str] = None

    _val_date   = field_validator("date",             mode="before")(clean_and_parse_date)
    _val_amount = field_validator("amount_jin_per_mu", mode="before")(clean_and_parse_float)

    @model_validator(mode="after")
    def validate_limits(self) -> "FertilizationRecord":
        # 仅保留负值硬错误；区间偏高/偏低改由 soft_validate() 给出软警告
        if self.amount_jin_per_mu is not None and self.amount_jin_per_mu < 0:
            raise ValueError(f"施肥用量不能为负值，当前为 {self.amount_jin_per_mu} 斤。")
        return self


class IrrigationRecord(BaseModel):
    """单次灌溉记录。"""
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    date: Optional[dt.date] = None
    amount_mm: Optional[float] = None          # 灌水量(mm)，模型计算用。1方/亩 ≈ 1.5mm

    method: Optional[Literal[
        "小白龙", "软管灌溉", "喷灌", "微喷灌", "滴灌", "畦灌", "河灌", "地下水灌"
    ]] = None
    growth_stage: Optional[str] = None

    _val_date = field_validator("date", mode="before")(clean_and_parse_date)

    @field_validator("amount_mm", mode="before")
    @classmethod
    def parse_irrigation_amount(cls, v: Any) -> Any:
        """解析灌溉量：仅显式带'方/立方'才×1.5折算为mm；数字与'30mm'原样作为mm。

        避免同值不同类型结果不同：纯数字字符串不再被误当"30方"放大1.5倍。
        """
        if isinstance(v, str):
            val_str = v.strip().replace(" ", "")
            # 1方/亩 ≈ 1.5mm：仅显式带体积单位才折算
            m_fang = re.match(r"^([\d\.]+)(?:方|立方米|立方)(?:/亩|每亩)?$", val_str)
            if m_fang:
                return float(m_fang.group(1)) * 1.5
            # 显式 mm/毫米 或纯数字 → 直接作为 mm，不做体积折算
            m_mm = re.match(r"^([\d\.]+)(?:mm|毫米)?(?:/亩|每亩)?$", val_str)
            if m_mm:
                return float(m_mm.group(1))
        return clean_and_parse_float(v)

    @model_validator(mode="after")
    def validate_amount(self) -> "IrrigationRecord":
        # 仅保留非正数硬错误；灌水量偏高改由 soft_validate() 给出软警告
        if self.amount_mm is not None and self.amount_mm <= 0:
            raise ValueError(f"灌水量不能为负数或零，当前为 {self.amount_mm} mm。")
        return self


class ProtectionRecord(BaseModel):
    """单次植保防治记录（打药防虫、治病、打草）。"""
    model_config = ConfigDict(extra="forbid")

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
    model_config = ConfigDict(extra="forbid")

    crop_type: Literal["winter_wheat", "spring_wheat", "rice"]

    # 地块关联
    field_block: Optional[FieldBlock] = None

    # 基本信息
    area_mu: Optional[float] = None
    variety: Optional[str] = None
    planting_date: Optional[dt.date] = None                      # 播种期
    emergence_date: Optional[dt.date] = None                     # 出苗期 (通用)
    overwintering_date: Optional[dt.date] = None                 # 越冬期 (仅 winter_wheat 适用)
    greening_date: Optional[dt.date] = None                      # 返青期 (仅 winter_wheat 适用)
    tillering_date: Optional[dt.date] = None                     # 分蘖期 (冬麦/春麦/水稻通用)
    seedling_date: Optional[dt.date] = None                      # 育秧期 (仅 rice 适用)
    transplanting_date: Optional[dt.date] = None                 # 移栽期 (仅 rice 适用)
    jointing_date: Optional[dt.date] = None                      # 拔节期 (冬麦/春麦/水稻通用)
    booting_date: Optional[dt.date] = None                       # 孕穗期 (冬麦/春麦/水稻通用)
    heading_date: Optional[dt.date] = None                       # 抽穗期 (冬麦/春麦/水稻通用)
    flowering_date: Optional[dt.date] = None                     # 开花期 (冬麦/春麦/水稻通用)
    filling_date: Optional[dt.date] = None                       # 灌浆期 (冬麦/春麦/水稻通用)
    maturity_stage: Optional[dt.date] = None                     # 成熟期 (冬麦/春麦/水稻通用)
    harvest_date: Optional[dt.date] = None                       # 收获日期 (冬麦/春麦/水稻通用)

    seeding_rate_jin_per_mu: Optional[float] = None
    base_seedlings_wan_per_mu: Optional[float] = None
    base_fertilizer_amount_jin_per_mu: Optional[float] = None
    base_fertilizer_name: Optional[str] = None                # 底肥种类（如"复合肥"），与底肥用量配套

    # 土壤与轮作
    soil_texture: Optional[str] = None                  # 砂土/壤土/黏土/砂壤土/黏壤土
    soil_test_available: Optional[bool] = None          # None=未问 / True=有测土数据 / False=没测过土
    soil_organic_matter: Optional[float] = None         # 有机质 g/kg
    soil_available_n: Optional[float] = None            # 碱解氮 mg/kg
    soil_available_p: Optional[float] = None            # 有效磷 mg/kg
    soil_available_k: Optional[float] = None            # 速效钾 mg/kg
    soil_ph: Optional[float] = None                     # 土壤 pH
    previous_crop: Optional[str] = None                 # 前茬作物
    tillage_methods: List[str] = Field(default_factory=list)  # 耕作方式

    # 多路动态列表
    topdressings: List[FertilizationRecord] = Field(default_factory=list)
    irrigations:   List[IrrigationRecord]    = Field(default_factory=list)
    protections:   List[ProtectionRecord]    = Field(default_factory=list)

    # 农户补充的自由文本备注（晒田/苗情/注意点等结构化覆盖不到的内容），不入硬/软校验
    notes: List[str] = Field(default_factory=list)

    yield_jin_per_mu: Optional[float] = None
    moisture_content: Optional[float] = None

    # 各项投入成本
    seed_cost_per_mu: Optional[float] = None
    fertilizer_cost_per_mu: Optional[float] = None
    pesticide_cost_per_mu: Optional[float] = None
    irrigation_cost_per_mu: Optional[float] = None
    machinery_cost_per_mu: Optional[float] = None
    land_rent_per_mu: Optional[float] = None
    selling_price_per_mu: Optional[float] = None

    # 清洗注册
    _val_dates = field_validator(
        "planting_date", "emergence_date", "overwintering_date", "greening_date",
        "tillering_date", "seedling_date", "transplanting_date", "jointing_date",
        "booting_date", "heading_date", "flowering_date", "filling_date",
        "maturity_stage", "harvest_date",
        mode="before"
    )(clean_and_parse_date)
    
    _val_floats = field_validator(
        "area_mu", "seeding_rate_jin_per_mu", "base_seedlings_wan_per_mu",
        "yield_jin_per_mu", "moisture_content",
        "soil_organic_matter", "soil_available_n", "soil_available_p",
        "soil_available_k", "soil_ph", "base_fertilizer_amount_jin_per_mu",
        mode="before"
    )(clean_and_parse_float)

    @model_validator(mode="after")
    def validate_crop_business_rules(self) -> "CropRecord":
        # 区间检查（产量/播种量/底肥用量/土壤养分/成本等）由 soft_validate() 出软警告，此处仅结构性硬校验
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
            # 底肥判定：fertilizer_type 明确为"底肥"时以 type 为准；未填类型时靠肥料名含底肥字样兜底。
            # type 明确为"追肥"的记录即使名字含"基肥"字样也按追肥保留（type 优先，不误并入底肥）。
            is_base = (record.fertilizer_type == "底肥") or (
                record.fertilizer_type is None and record.fertilizer_name and
                any(k in record.fertilizer_name for k in ["底肥", "基肥", "打底"])
            )
            if is_base:
                # 用量并入 base_fertilizer_amount，种类并入 base_fertilizer_name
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
        # 建立秋播段与春收段的对照矩阵，规避跨年日期解析倒挂
        autumn_winter_dates = [
            ("planting_date", self.planting_date),
            ("emergence_date", self.emergence_date),
            ("tillering_date", self.tillering_date),
            ("overwintering_date", self.overwintering_date)
        ]
        spring_summer_dates = [
            ("greening_date", self.greening_date),
            ("jointing_date", self.jointing_date),
            ("booting_date", self.booting_date),
            ("heading_date", self.heading_date),
            ("flowering_date", self.flowering_date),
            ("filling_date", self.filling_date),
            ("maturity_stage", self.maturity_stage),
            ("harvest_date", self.harvest_date)
        ]
        aw_active = {name: d for name, d in autumn_winter_dates if d is not None}
        ss_active = {name: d for name, d in spring_summer_dates if d is not None}
        if not (aw_active and ss_active):
            return
        max_ss_year = max(d.year for d in ss_active.values())
        # 秋播段有日期年份 >= 春收段年份且月份为秋播月(8月及以后) → 未回退年份，整组退回前一年
        need_shift = any(d.year >= max_ss_year and d.month >= 8 for d in aw_active.values())
        if not need_shift:
            return
        for field_name in ("planting_date", "emergence_date", "tillering_date", "overwintering_date"):
            d = getattr(self, field_name)
            if d and d.month >= 8:
                setattr(self, field_name, d.replace(year=d.year - 1))

    def _check_date_chain(self) -> None:
        """严格时序校验：分作物建立独立完整的发育时序轴，绝无字段混用。"""
        crop = self.crop_type
        if crop == "winter_wheat":
            date_chain = [
                ("播种日期", self.planting_date),
                ("出苗期", self.emergence_date),
                ("分蘖期", self.tillering_date),
                ("越冬期", self.overwintering_date),
                ("返青期", self.greening_date),
                ("拔节期", self.jointing_date),
                ("孕穗期", self.booting_date),
                ("抽穗期", self.heading_date),
                ("开花期", self.flowering_date),
                ("灌浆期", self.filling_date),
                ("成熟期", self.maturity_stage),
                ("收获日期", self.harvest_date)
            ]
        elif crop == "spring_wheat":
            date_chain = [
                ("播种日期", self.planting_date),
                ("出苗期", self.emergence_date),
                ("分蘖期", self.tillering_date),
                ("拔节期", self.jointing_date),
                ("孕穗期", self.booting_date),
                ("抽穗期", self.heading_date),
                ("开花期", self.flowering_date),
                ("灌浆期", self.filling_date),
                ("成熟期", self.maturity_stage),
                ("收获日期", self.harvest_date)
            ]
        else:  # rice（含秧田出苗）
            date_chain = [
                ("播种日期", self.planting_date),
                ("出苗期", self.emergence_date),
                ("育秧期", self.seedling_date),
                ("移栽期", self.transplanting_date),
                ("分蘖期", self.tillering_date),
                ("拔节期", self.jointing_date),
                ("孕穗期", self.booting_date),
                ("抽穗期", self.heading_date),
                ("开花期", self.flowering_date),
                ("灌浆期", self.filling_date),
                ("成熟期", self.maturity_stage),
                ("收获日期", self.harvest_date)
            ]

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
            "planting":       self.planting_date,
            "emergence":      self.emergence_date,
            "overwintering":  self.overwintering_date,
            "greening":       self.greening_date,
            "tillering":      self.tillering_date,
            "seedling":       self.seedling_date,
            "transplanting":  self.transplanting_date,
            "jointing":       self.jointing_date,
            "booting":        self.booting_date,
            "heading":        self.heading_date,
            "flowering":      self.flowering_date,
            "filling":        self.filling_date,
            "maturity":       self.maturity_stage,
            "harvest":        self.harvest_date,
        }

        if crop == "winter_wheat":
            MIN_STAGE_GAPS = {
                ("planting", "emergence"): 3,
                ("emergence", "tillering"): 7,
                ("tillering", "overwintering"): 15,
                ("overwintering", "greening"): 30,
                ("greening", "jointing"): 15,
                ("jointing", "booting"): 10,
                ("booting", "heading"): 5,
                ("heading", "flowering"): 3,
                ("flowering", "filling"): 3,
                ("filling", "maturity"): 15,
                ("maturity", "harvest"): 1,
            }
        elif crop == "spring_wheat":
            MIN_STAGE_GAPS = {
                ("planting", "emergence"): 3,
                ("emergence", "tillering"): 7,
                ("tillering", "jointing"): 10,
                ("jointing", "booting"): 10,
                ("booting", "heading"): 5,
                ("heading", "flowering"): 3,
                ("flowering", "filling"): 3,
                ("filling", "maturity"): 15,
                ("maturity", "harvest"): 1,
            }
        else:  # rice（出苗进入时间链）
            MIN_STAGE_GAPS = {
                ("planting", "emergence"): 3,
                ("planting", "seedling"): 3,
                ("seedling", "transplanting"): 15,
                ("transplanting", "tillering"): 5,
                ("tillering", "jointing"): 15,
                ("jointing", "booting"): 10,
                ("booting", "heading"): 7,
                ("heading", "flowering"): 3,
                ("flowering", "filling"): 3,
                ("filling", "maturity"): 15,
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
        """动态农事时间锁：子记录日期必须落在播种与收获区间内（缺失一方时另一方独立生效）。"""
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
            raise ValueError(
                f"土壤质地 '{self.soil_texture}' 不在支持列表中。"
                f"可选：{'/'.join(sorted(SOIL_TEXTURES))}。"
            )
        if self.previous_crop is not None and self.previous_crop not in PREVIOUS_CROPS:
            raise ValueError(
                f"前茬作物 '{self.previous_crop}' 不在支持列表中。"
                f"可选：{'/'.join(sorted(PREVIOUS_CROPS))}。"
            )
        for method in self.tillage_methods:
            if method not in TILLAGE_METHODS:
                raise ValueError(
                    f"耕作方式 '{method}' 不在支持列表中。"
                    f"可选：{'/'.join(sorted(TILLAGE_METHODS))}。"
                )

    def _check_impossible_values(self) -> None:
        """不可能值的硬校验：成本负值、产量/播种量/基本苗负值、含水量越界、面积非正、不兼容生育期字段。"""
        # 成本负值（区间软警告见 soft_validate）
        for cost_field, cost_label in COST_FIELDS.items():
            cost_value = getattr(self, cost_field)
            if cost_value is not None and cost_value < 0:
                raise ValueError(f"{cost_label}不能为负值，当前为 {cost_value} 元/亩。")

        # 产量、播种量、基本苗、含水量、面积
        if self.yield_jin_per_mu is not None and self.yield_jin_per_mu < 0:
            raise ValueError(f"亩产量不能为负值，当前为 {self.yield_jin_per_mu} 斤/亩。")
        if self.seeding_rate_jin_per_mu is not None and self.seeding_rate_jin_per_mu < 0:
            raise ValueError(f"播种量不能为负值，当前为 {self.seeding_rate_jin_per_mu} 斤/亩。")
        if self.base_seedlings_wan_per_mu is not None and self.base_seedlings_wan_per_mu < 0:
            raise ValueError(f"基本苗不能为负值，当前为 {self.base_seedlings_wan_per_mu} 万株/亩。")
        if self.moisture_content is not None and not 0 <= self.moisture_content <= 100:
            raise ValueError(f"含水量必须在 0-100% 之间，当前为 {self.moisture_content} %。")
        if self.area_mu is not None and self.area_mu <= 0:
            raise ValueError(f"地块面积必须大于0，当前为 {self.area_mu} 亩。")

        # 不兼容的生育期字段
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
    model_config = ConfigDict(extra="forbid")
    field_location: Optional[str] = None
    winter_wheat: Optional[CropRecord] = None
    spring_wheat: Optional[CropRecord] = None
    rice: Optional[CropRecord] = None
    validation_warnings: List[Dict[str, Any]] = Field(default_factory=list)  # [持久化] Phase 4 保存时写入 JSON，事后可追溯哪些软警告被农户确认保留

    @model_validator(mode="after")
    def validate_at_least_one_crop(self) -> "FarmerSurveyRecord":
        if not any((self.winter_wheat, self.spring_wheat, self.rice)):
            raise ValueError("调查记录至少需要一种作物（winter_wheat/spring_wheat/rice 至少填一个）。")
        return self


class LLMResponse(BaseModel):
    """前端直接消费与渲染的核心 JSON 数据载体。"""
    ui_type: Literal["agri_interactive_form_card"] = "agri_interactive_form_card"
    extracted: Optional[FarmerSurveyRecord] = None
    validation_errors: Dict[str, str] = Field(default_factory=dict)
    validation_warnings: List[Dict[str, Any]] = Field(default_factory=list)  # [当次响应] 本轮返回给前端展示；Phase 4 保存时由 Agent 复制到 FarmerSurveyRecord.validation_warnings 持久化
    next_question: str = ""
    user_wants_to_stop: bool = False


# --- 错误提取扁平化工具辅助 ---

def collect_validation_errors(e: ValidationError) -> Dict[str, str]:
    """将 Pydantic 复杂的嵌套报错转换为前端可定位的扁平化 JSON 路径 (JSON Path)。"""
    flat_errors = {}
    for error in e.errors():
        path_segments = []
        for segment in error['loc']:
            if isinstance(segment, int):
                path_segments.append(str(segment))
            else:
                path_segments.append(segment)
        flat_path = ".".join(path_segments)
        flat_errors[flat_path] = error['msg']
    return flat_errors


# --- 软校验：范围检查（不影响入库，仅提示农户确认） ---

def soft_validate(record: "CropRecord") -> List[Dict[str, Any]]:
    """对已通过硬校验的记录做范围软检查，返回警告列表。

    每个警告结构:
      {
        "field_path": 字段 JSON 路径,
        "message":     面向农户的中文提示,
        "severity":    "advisory" (略偏高/偏低，正常波动) | "suspicious" (明显异常)
      }

    硬校验(model_validator)负责不可能的值（负值、时序颠倒、时间锁、非法枚举），
    软校验负责"超出常规范围但可能真实存在"的值（高产田、大用量等）。
    """
    warnings: List[Dict[str, Any]] = []
    crop = record.crop_type

    def _check(field_path: str, value: Any, label: str, lo: float, hi: float,
               unit: str = "", over_pct_threshold: float = 20.0) -> None:
        """通用范围检查。超出范围时不报错，仅追加警告。
        over_pct_threshold: 超出多少百分比内算 advisory，超出更多算 suspicious。
        """
        if value is None:
            return
        if lo <= value <= hi:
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
    base_seedlings_range = (25, 35) if crop == "winter_wheat" else (30, 40) if crop == "spring_wheat" else (15, 25)
    _check("base_seedlings_wan_per_mu", record.base_seedlings_wan_per_mu,
           "基本苗", base_seedlings_range[0], base_seedlings_range[1], "万株/亩")
    moisture_range = (10, 16) if crop in ("winter_wheat", "spring_wheat") else (12, 18)
    _check("moisture_content", record.moisture_content, "含水量", moisture_range[0], moisture_range[1], "%")

    # 2. 底肥用量（base 字段无肥料种类信息，用通用区间兜底）
    _check("base_fertilizer_amount_jin_per_mu", record.base_fertilizer_amount_jin_per_mu,
           "底肥亩用量", 1, 200, "斤/亩")

    # 3. 追肥用量区间（复用 AMOUNT_THRESHOLDS，但只给警告）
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

    # 4. 灌溉量区间（每方/亩≈1.5mm 已折算）
    for idx, irr in enumerate(record.irrigations):
        if irr.amount_mm is not None:
            _check(f"irrigations[{idx}].amount_mm", irr.amount_mm,
                   f"灌溉#{idx+1}灌水量", 0, 200, "mm", over_pct_threshold=50.0)

    # 5. 土壤养分区间（若农户明确没测过土，则跳过，不警告）
    soil_measured = record.soil_test_available is not False
    nutrient_fields = {
        "soil_organic_matter": ("有机质", record.soil_organic_matter),
        "soil_available_n":    ("碱解氮", record.soil_available_n),
        "soil_available_p":    ("有效磷", record.soil_available_p),
        "soil_available_k":    ("速效钾", record.soil_available_k),
        "soil_ph":             ("pH", record.soil_ph),
    }
    if not soil_measured:
        # 农户说没测过土，但仍填了养分值 → 数据来源可疑
        if any(v is not None for _, v in nutrient_fields.values()):
            warnings.append({
                "field_path": "soil_test_available",
                "message": "农户表示没测过土，但仍提供了土壤养分数据，请确认数据来源。",
                "severity": "suspicious",
            })
    else:
        for key, (label, value) in nutrient_fields.items():
            if value is not None:
                lo, hi = SOIL_NUTRIENT_RANGES[key]
                unit = "" if key == "soil_ph" else (" g/kg" if key == "soil_organic_matter" else " mg/kg")
                _check(key, value, f"土壤{label}", lo, hi, unit)

    # 6. 各项成本区间（复用 COST_RANGE；负值已在硬校验拦截）
    cost_lo, cost_hi = COST_RANGE
    for cost_field, cost_label in COST_FIELDS.items():
        cost_value = getattr(record, cost_field)
        if cost_value is not None:
            _check(cost_field, cost_value, cost_label, cost_lo, cost_hi, "元/亩")

    return warnings