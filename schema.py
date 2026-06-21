# schema.py
"""Pydantic 校验模型 — 对齐《水稻小麦施肥及产量调查表》。

6 个模型:
  FieldBlock          — 地块引用（GIS GeoJSON 关联）
  FertilizationRecord — 单次追肥
  IrrigationRecord    — 单次灌溉
  CropRecord          — 单一作物完整记录
  FarmerSurveyRecord  — 顶层模型（wheat + rice）
  LLMResponse         — AI 提取结果的结构化 schema
"""
import re
import datetime as dt
from typing import Optional, List, Literal, Any
from pydantic import BaseModel, Field, field_validator, model_validator

# --- 常量定义 ---

AMOUNT_THRESHOLDS = {
    "尿素": (5, 50), "复合肥": (10, 100), "磷酸二铵": (10, 60), "default": (1, 200)
}
CROP_STAGES = {
    "wheat": {"返青期", "拔节期", "开花期", "灌浆期", "成熟期"},
    "rice":  {"育秧期", "移栽期", "拔节期", "开花期", "灌浆期", "成熟期"}
}
YIELD_RANGES   = {"wheat": (400, 1200), "rice": (800, 1500)}
SEEDING_RATES  = {"wheat": (15, 35),    "rice": (3, 10)}
COST_RANGE     = (0, 5000)

# --- 清洗函数 ---

def clean_and_parse_date(v: Any) -> Optional[dt.date]:
    """自愈日期解析: '6月20号' / '2025-06-20' / '2025/06/20' → date"""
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
    """清洗数值 — 非标单位（桶/袋/车）→ 抛出追问"""
    if v is None or v == "": return None
    if isinstance(v, (int, float)): return float(v)
    if isinstance(v, str):
        try: return float(v.strip())
        except ValueError:
            raise ValueError(
                f"包含非标单位 '{v}'，请提供具体斤数或数值。"
                f"如不确定，请告知1桶/1袋大约多少斤。"
            )
    return float(v)


# --- 地块引用 ---

class FieldBlock(BaseModel):
    """从 GIS GeoJSON 读取的地块，提供 name→面积/坐标 自动填充。"""
    name: str
    geojson_ref: str                                   # 源 GeoJSON 文件路径
    feature_index: int = 0                             # 在该 GeoJSON 中是第几个 feature
    area_mu: Optional[float] = None                    # 亩
    center_lon: Optional[float] = None
    center_lat: Optional[float] = None


# --- 子记录 ---

class FertilizationRecord(BaseModel):
    """单次追肥 / 底肥记录。"""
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
            lo, hi = AMOUNT_THRESHOLDS.get(name, AMOUNT_THRESHOLDS["default"])
            if not (lo <= self.amount_jin_per_mu <= hi):
                raise ValueError(
                    f"{name} 亩用量为 {self.amount_jin_per_mu} 斤，"
                    f"超出合理区间 {lo}-{hi} 斤。"
                )
        return self


class IrrigationRecord(BaseModel):
    """单次灌溉记录。"""
    date: Optional[dt.date] = None
    amount_per_mu: Optional[str] = None
    method: Optional[Literal[
        "小白龙", "软管灌溉", "喷灌", "微喷灌", "滴灌", "畦灌", "河灌", "地下水灌"
    ]] = None
    growth_stage: Optional[str] = None

    _val_date = field_validator("date", mode="before")(clean_and_parse_date)


# --- 作物记录 ---

class CropRecord(BaseModel):
    """单一作物完整记录 — 对齐调查表 20+ 字段。"""
    crop_type: Literal["wheat", "rice"]

    # 地块关联（步骤 1 自动填入）
    field_block: Optional[FieldBlock] = None

    # 基本信息
    area_mu: Optional[float] = None
    variety: Optional[str] = None
    planting_date: Optional[dt.date] = None
    seeding_rate_jin_per_mu: Optional[float] = None
    base_seedlings_wan_per_mu: Optional[float] = None    # 基本苗

    # 底肥
    base_fertilizer_amount_jin_per_mu: Optional[float] = None

    # 追肥 / 灌溉（可多条）
    topdressings: List[FertilizationRecord] = Field(default_factory=list)
    irrigations:   List[IrrigationRecord]    = Field(default_factory=list)

    # 收获
    harvest_date: Optional[dt.date] = None
    yield_jin_per_mu: Optional[float] = None
    moisture_content: Optional[float] = None

    # 成本
    seed_cost_per_mu: Optional[float] = None
    fertilizer_cost_per_mu: Optional[float] = None
    pesticide_cost_per_mu: Optional[float] = None
    irrigation_cost_per_mu: Optional[float] = None
    machinery_cost_per_mu: Optional[float] = None
    land_rent_per_mu: Optional[float] = None
    selling_price_per_mu: Optional[float] = None

    # 生育期
    tillering_stage: Optional[dt.date] = None   # 小麦=返青期 水稻=育秧期
    jointing_stage: Optional[dt.date] = None    # 小麦=拔节期 水稻=移栽期
    flowering_stage: Optional[dt.date] = None   # 开花期
    filling_stage: Optional[dt.date] = None     # 灌浆期
    maturity_stage: Optional[dt.date] = None    # 成熟期

    # 自动清洗
    _val_dates = field_validator(
        "planting_date", "harvest_date",
        "tillering_stage", "jointing_stage", "flowering_stage",
        "filling_stage", "maturity_stage",
        mode="before"
    )(clean_and_parse_date)
    _val_floats = field_validator(
        "area_mu", "seeding_rate_jin_per_mu", "base_seedlings_wan_per_mu",
        "yield_jin_per_mu", "moisture_content",
        mode="before"
    )(clean_and_parse_float)

    @model_validator(mode="after")
    def validate_crop_business_rules(self) -> "CropRecord":
        crop = self.crop_type

        # 1. 冬小麦跨年播种日期"自愈"修正
        # 冬小麦多在 10-11 月播种，次年 6 月收获。
        # 若解析出的年份一致且播种晚于收获，自动回退播种年份。
        if crop == "wheat" and self.planting_date and self.harvest_date:
            if self.planting_date > self.harvest_date and \
               self.planting_date.year == self.harvest_date.year:
                try:
                    self.planting_date = self.planting_date.replace(
                        year=self.planting_date.year - 1
                    )
                except ValueError:
                    pass  # 闰年 2/29 回退到非闰年时跳过

        # 2. 产量 & 播种量区间校验
        if self.yield_jin_per_mu is not None:
            lo, hi = YIELD_RANGES.get(crop, (0, 9999))
            if not (lo <= self.yield_jin_per_mu <= hi):
                raise ValueError(
                    f"【{crop}】亩产量 {self.yield_jin_per_mu} 斤"
                    f"超出常规范围 ({lo}-{hi} 斤/亩)。"
                )

        if self.seeding_rate_jin_per_mu is not None:
            lo, hi = SEEDING_RATES.get(crop, (0, 9999))
            if not (lo <= self.seeding_rate_jin_per_mu <= hi):
                raise ValueError(
                    f"【{crop}】播种量 {self.seeding_rate_jin_per_mu} 斤/亩"
                    f"超出常规范围 ({lo}-{hi} 斤/亩)。"
                )

        # 3. 严格时序链条校验（普适，无地域限制）
        # 无论哪个省份，作物生长阶段的先后顺序不变
        date_chain = [
            ("播种日期", self.planting_date),
            ("育秧期" if crop == "rice" else "返青期", self.tillering_stage),
            ("移栽期" if crop == "rice" else "拔节期", self.jointing_stage),
            ("开花期", self.flowering_stage),
            ("灌浆期", self.filling_stage),
            ("成熟期", self.maturity_stage),
            ("收获日期", self.harvest_date)
        ]
        active_nodes = [(name, d) for name, d in date_chain if d is not None]
        for i in range(len(active_nodes) - 1):
            curr_name, curr_date = active_nodes[i]
            next_name, next_date = active_nodes[i + 1]
            if curr_date > next_date:
                raise ValueError(
                    f"作物时间线逻辑错误：{curr_name}（{curr_date}）"
                    f"不能晚于 {next_name}（{next_date}）。"
                )

        return self


# --- 顶层 & AI 响应 ---

class FarmerSurveyRecord(BaseModel):
    """顶层模型 — 一份调查表。wheat 和 rice 均为可选。"""
    farmer_name: Optional[str] = None
    phone: Optional[str] = None
    field_location: Optional[str] = None
    wheat: Optional[CropRecord] = None
    rice: Optional[CropRecord] = None


class LLMResponse(BaseModel):
    """AI 提取结果 — 含提取内容、修正建议、擦除标记和下一轮追问。"""
    extracted: Optional[FarmerSurveyRecord] = None
    corrections: Optional[FarmerSurveyRecord] = None
    erased: Optional[List[str]] = Field(default_factory=list)
    next_question: str = ""
    user_wants_to_stop: bool = False
