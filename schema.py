# schema.py
"""Pydantic 校验模型 — 网页端 Agent 数据格式对齐与校验标准。

支持三种作物模式：
  winter_wheat  — 冬小麦（含出苗、分蘖、越冬、返青、拔节、孕穗、抽穗、开花、灌浆、成熟）
  spring_wheat  — 春小麦/夏小麦（含出苗、分蘖、拔节、孕穗、抽穗、开花、灌浆、成熟）
  rice          — 水稻（含育秧、移栽、分蘖、拔节、孕穗、抽穗、开花、灌浆、成熟）
"""
import re
import uuid
import datetime as dt
from typing import Optional, List, Literal, Any, Dict
from pydantic import BaseModel, Field, field_validator, model_validator, ValidationError

# --- 常量定义 ---

AMOUNT_THRESHOLDS = {
    "尿素": (5, 50), "复合肥": (10, 100), "磷酸二铵": (10, 60), "default": (1, 200)
}

CROP_STAGES = {
    "winter_wheat": {"出苗期", "分蘖期", "越冬期", "返青期", "拔节期", "孕穗期", "抽穗期", "开花期", "灌浆期", "成熟期"},
    "spring_wheat": {"出苗期", "分蘖期", "拔节期", "孕穗期", "抽穗期", "开花期", "灌浆期", "成熟期"},
    "rice":         {"育秧期", "移栽期", "分蘖期", "拔节期", "孕穗期", "抽穗期", "开花期", "灌浆期", "成熟期"}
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

DEFAULT_VALUES = {
    "winter_wheat": {
        "seeding_rate_jin_per_mu":      25.0,
        "base_seedlings_wan_per_mu":    30.0,
        "moisture_content":             13.0,
    },
    "spring_wheat": {
        "seeding_rate_jin_per_mu":      35.0,
        "base_seedlings_wan_per_mu":    35.0,
        "moisture_content":             13.0,
    },
    "rice": {
        "seeding_rate_jin_per_mu":       6.5,
        "base_seedlings_wan_per_mu":    20.0,
        "moisture_content":             14.5,
    },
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
    name: str
    geojson_ref: str
    feature_index: int = 0
    area_mu: Optional[float] = None
    center_lon: Optional[float] = None
    center_lat: Optional[float] = None


class FertilizationRecord(BaseModel):
    """单次施肥记录。"""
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
        if self.amount_jin_per_mu is not None and self.fertilizer_name:
            name = self.fertilizer_name
            lo, hi = AMOUNT_THRESHOLDS["default"]
            for k in sorted(
                [k for k in AMOUNT_THRESHOLDS if k != "default"],
                key=len, reverse=True
            ):
                if k in name:
                    lo, hi = AMOUNT_THRESHOLDS[k]
                    break
            if not (lo <= self.amount_jin_per_mu <= hi):
                raise ValueError(
                    f"{name} 亩用量为 {self.amount_jin_per_mu} 斤，"
                    f"超出合理区间 {lo}-{hi} 斤。"
                )
        return self


class IrrigationRecord(BaseModel):
    """单次灌溉记录。"""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    date: Optional[dt.date] = None
    amount_mm: Optional[float] = None          # 灌水量(mm)，模型计算用。1方/亩 ≈ 1.5mm
    amount_per_mu: Optional[str] = None        # @deprecated 保留向后兼容，新代码请用 amount_mm
    method: Optional[Literal[
        "小白龙", "软管灌溉", "喷灌", "微喷灌", "滴灌", "畦灌", "河灌", "地下水灌"
    ]] = None
    growth_stage: Optional[str] = None

    _val_date = field_validator("date", mode="before")(clean_and_parse_date)

    @field_validator("amount_mm", mode="before")
    @classmethod
    def parse_irrigation_amount(cls, v: Any) -> Any:
        """解析灌溉量，支持'方'到'mm'的自动折算"""
        if isinstance(v, str):
            val_str = v.strip().replace(" ", "")
            m_fang = re.match(r"^([\d\.]+)(?:方|立方米|立方)?(?:/亩|每亩)?$", val_str)
            if m_fang:
                # 1方/亩 ≈ 1.5mm 自动转换
                return float(m_fang.group(1)) * 1.5
        return clean_and_parse_float(v)

    @model_validator(mode="after")
    def validate_amount(self) -> "IrrigationRecord":
        if self.amount_mm is not None:
            if not (0 < self.amount_mm <= 200):
                raise ValueError(
                    f"灌水量 {self.amount_mm} mm 超出合理范围（0-200 mm），"
                    f"请确认。1方/亩 ≈ 1.5mm。"
                )
        return self


class ProtectionRecord(BaseModel):
    """单次植保防治记录（打药防虫、治病、打草）。"""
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
    crop_type: Literal["winter_wheat", "spring_wheat", "rice"]

    # 地块关联
    field_block: Optional[FieldBlock] = None

    # 基本信息
    area_mu: Optional[float] = None
    variety: Optional[str] = None
    planting_date: Optional[dt.date] = None                      # 播种期
    emergence_date: Optional[dt.date] = None                     # 出苗期 (小麦适用)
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

    # 土壤与轮作
    soil_texture: Optional[str] = None                  # 砂土/壤土/黏土/砂壤土/黏壤土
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
        crop = self.crop_type

        # 1. 自动校准：如果 topdressings 中包含了"底肥"或"基肥"记录，自动合并到 base_fertilizer_amount_jin_per_mu 并清除该记录
        cleaned_topdressings = []
        for record in self.topdressings:
            is_base = False
            if record.fertilizer_type == "底肥":
                is_base = True
            elif record.fertilizer_name and any(k in record.fertilizer_name for k in ["底肥", "基肥", "打底"]):
                is_base = True

            if is_base and record.amount_jin_per_mu is not None:
                current_base = self.base_fertilizer_amount_jin_per_mu or 0.0
                self.base_fertilizer_amount_jin_per_mu = current_base + record.amount_jin_per_mu
            else:
                cleaned_topdressings.append(record)
        self.topdressings = cleaned_topdressings

        # 2. 冬小麦跨年秋播阶段全局联动自愈
        if crop == "winter_wheat":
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
            
            if aw_active and ss_active:
                ss_years = [d.year for d in ss_active.values()]
                max_ss_year = max(ss_years)
                # 若秋播阶段有任何一笔日期的录入年份 >= 春收期年份且其月份为秋播月(8月及以后)
                # 证明未回退年份，触发整组秋播数据年份一键退回前一年
                need_shift = False
                for d in aw_active.values():
                    if d.year >= max_ss_year and d.month >= 8:
                        need_shift = True
                        break
                
                if need_shift:
                    if self.planting_date and self.planting_date.month >= 8:
                        self.planting_date = self.planting_date.replace(year=self.planting_date.year - 1)
                    if self.emergence_date and self.emergence_date.month >= 8:
                        self.emergence_date = self.emergence_date.replace(year=self.emergence_date.year - 1)
                    if self.tillering_date and self.tillering_date.month >= 8:
                        self.tillering_date = self.tillering_date.replace(year=self.tillering_date.year - 1)
                    if self.overwintering_date and self.overwintering_date.month >= 8:
                        self.overwintering_date = self.overwintering_date.replace(year=self.overwintering_date.year - 1)

        # 3. 基本区间检查
        if self.yield_jin_per_mu is not None:
            lo, hi = YIELD_RANGES.get(crop, (0, 9999))
            if not (lo <= self.yield_jin_per_mu <= hi):
                raise ValueError(f"【{crop}】亩产量 {self.yield_jin_per_mu} 斤超出合理范围 ({lo}-{hi} 斤/亩)。")

        if self.seeding_rate_jin_per_mu is not None:
            lo, hi = SEEDING_RATES.get(crop, (0, 9999))
            if not (lo <= self.seeding_rate_jin_per_mu <= hi):
                raise ValueError(f"【{crop}】播种量 {self.seeding_rate_jin_per_mu} 斤/亩超出常规范围 ({lo}-{hi} 斤/亩)。")

        if self.base_seedlings_wan_per_mu is not None:
            lo, hi = (25, 35) if crop == "winter_wheat" else (30, 40) if crop == "spring_wheat" else (15, 25)
            if not (lo <= self.base_seedlings_wan_per_mu <= hi):
                raise ValueError(f"【{crop}】基本苗 {self.base_seedlings_wan_per_mu} 万株/亩超出常规范围 ({lo}-{hi} 万株/亩)。")

        if self.moisture_content is not None:
            lo, hi = (10, 16) if crop in ("winter_wheat", "spring_wheat") else (12, 18)
            if not (lo <= self.moisture_content <= hi):
                raise ValueError(f"【{crop}】含水量 {self.moisture_content}%超出常规范围 ({lo}-{hi}%)。")

        # 4. 严格时序校验 (分作物建立独立完整的物理发育时序轴，绝无字段混用)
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
        else: # rice
            date_chain = [
                ("播种日期", self.planting_date),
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

        # 5. 关键生育期间隔校验 (生理积温物理间隔下限限制)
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
        else: # rice
            MIN_STAGE_GAPS = {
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
                label_map = {
                    "planting": "播种日期", "emergence": "出苗期", "overwintering": "越冬期", "greening": "返青期",
                    "tillering": "分蘖期", "seedling": "育秧期", "transplanting": "移栽期", "jointing": "拔节期",
                    "booting": "孕穗期", "heading": "抽穗期", "flowering": "开花期", "filling": "灌浆期",
                    "maturity": "成熟期", "harvest": "收获日期"
                }
                raise ValueError(
                    f"{label_map.get(a_key, a_key)}（{date_a}）到"
                    f"{label_map.get(b_key, b_key)}（{date_b}）间隔不足 {min_days} 天。"
                )

        # 6. 动态农事时间锁 (必须在播种与收获区间内)
        if self.planting_date:
            for idx, item in enumerate(self.topdressings):
                if item.date and item.date < self.planting_date:
                    raise ValueError(f"追肥记录 #{idx+1} 施肥时间不能早于播种时间（{self.planting_date}）。")
                if item.date and self.harvest_date and item.date > self.harvest_date:
                    raise ValueError(f"追肥记录 #{idx+1} 施肥时间不能晚于收获时间（{self.harvest_date}）。")

            for idx, item in enumerate(self.irrigations):
                if item.date and item.date < self.planting_date:
                    raise ValueError(f"灌溉记录 #{idx+1} 浇水时间不能早于播种时间（{self.planting_date}）。")
                if item.date and self.harvest_date and item.date > self.harvest_date:
                    raise ValueError(f"灌溉记录 #{idx+1} 浇水时间不能晚于收获时间（{self.harvest_date}）。")

            for idx, item in enumerate(self.protections):
                if item.date and item.date < self.planting_date:
                    raise ValueError(f"植保记录 #{idx+1} 防治时间不能早于播种时间（{self.planting_date}）。")
                if item.date and self.harvest_date and item.date > self.harvest_date:
                    raise ValueError(f"植保记录 #{idx+1} 防治时间不能晚于收获时间（{self.harvest_date}）。")

        # 7. 土壤质地校验
        if self.soil_texture is not None and self.soil_texture not in SOIL_TEXTURES:
            raise ValueError(
                f"土壤质地 '{self.soil_texture}' 不在支持列表中。"
                f"可选：{'/'.join(sorted(SOIL_TEXTURES))}。"
            )

        # 8. 前茬作物校验
        if self.previous_crop is not None and self.previous_crop not in PREVIOUS_CROPS:
            raise ValueError(
                f"前茬作物 '{self.previous_crop}' 不在支持列表中。"
                f"可选：{'/'.join(sorted(PREVIOUS_CROPS))}。"
            )

        # 9. 耕作方式校验
        for method in self.tillage_methods:
            if method not in TILLAGE_METHODS:
                raise ValueError(
                    f"耕作方式 '{method}' 不在支持列表中。"
                    f"可选：{'/'.join(sorted(TILLAGE_METHODS))}。"
                )

        # 10. 土壤养分区间校验
        nutrient_fields = {
            "soil_organic_matter": ("有机质(g/kg)", self.soil_organic_matter),
            "soil_available_n":    ("碱解氮(mg/kg)", self.soil_available_n),
            "soil_available_p":    ("有效磷(mg/kg)", self.soil_available_p),
            "soil_available_k":    ("速效钾(mg/kg)", self.soil_available_k),
            "soil_ph":             ("pH", self.soil_ph),
        }
        for key, (label, value) in nutrient_fields.items():
            if value is not None:
                lo, hi = SOIL_NUTRIENT_RANGES[key]
                if not (lo <= value <= hi):
                    raise ValueError(
                        f"土壤{label} {value} 超出合理范围 ({lo}-{hi})。"
                    )

        return self


# --- 顶层容器 ---

class FarmerSurveyRecord(BaseModel):
    field_location: Optional[str] = None
    winter_wheat: Optional[CropRecord] = None
    spring_wheat: Optional[CropRecord] = None
    rice: Optional[CropRecord] = None


class LLMResponse(BaseModel):
    """前端直接消费与渲染的核心 JSON 数据载体。"""
    ui_type: Literal["agri_interactive_form_card"] = "agri_interactive_form_card"
    extracted: Optional[FarmerSurveyRecord] = None
    validation_errors: Dict[str, str] = Field(default_factory=dict)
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