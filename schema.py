"""Pydantic 校验模型 — 对齐《水稻小麦施肥及产量调查表》。

6 个模型:
  FieldBlock          — 地块引用（GIS GeoJSON 关联）
  FertilizationRecord — 单次追肥
  IrrigationRecord    — 单次灌溉
  CropRecord          — 单一作物完整记录
  FarmerSurveyRecord  — 顶层模型（wheat + rice）
  LLMResponse         — AI 提取结果的结构化 schema（升级支持网页端 Native 表单卡片交互）
"""
import re
import uuid
import datetime as dt
from typing import Optional, List, Literal, Any
from pydantic import BaseModel, Field, field_validator, model_validator, ValidationError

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

DEFAULT_VALUES = {
    "wheat": {
        "seeding_rate_jin_per_mu":      25.0,   # 江淮麦区常规播量中点
        "base_seedlings_wan_per_mu":    30.0,   # 江淮稻茬麦常规基本苗中点
        "moisture_content":             13.0,   # 小麦标准收购含水量
    },
    "rice": {
        "seeding_rate_jin_per_mu":       6.5,   # 江苏粳稻常规播量中点
        "base_seedlings_wan_per_mu":    20.0,   # 江苏粳稻常规基本苗中点
        "moisture_content":             14.5,   # 水稻标准收购含水量
    },
}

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
                    f"用量为 {self.amount_jin_per_mu} 斤，超出合理区间 {lo}-{hi} 斤/亩。"
                )
        return self


class IrrigationRecord(BaseModel):
    """单次灌溉记录。"""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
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

    # 地块关联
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
        if crop == "wheat" and self.planting_date:
            later_dates = [d for d in [
                self.tillering_stage, self.jointing_stage, self.flowering_stage,
                self.filling_stage, self.maturity_stage, self.harvest_date
            ] if d is not None]
            if later_dates:
                earliest_later = min(later_dates)
                if self.planting_date > earliest_later and self.planting_date.year == earliest_later.year:
                    try:
                        self.planting_date = self.planting_date.replace(
                            year=self.planting_date.year - 1
                        )
                    except ValueError:
                        pass

        # 2. 产量 & 播种量 & 基本苗 & 含水量区间校验
        if self.yield_jin_per_mu is not None:
            lo, hi = YIELD_RANGES.get(crop, (0, 9999))
            if not (lo <= self.yield_jin_per_mu <= hi):
                raise ValueError(f"产量 {self.yield_jin_per_mu} 斤，超出常规范围 {lo}-{hi} 斤/亩。")

        if self.seeding_rate_jin_per_mu is not None:
            lo, hi = SEEDING_RATES.get(crop, (0, 9999))
            if not (lo <= self.seeding_rate_jin_per_mu <= hi):
                raise ValueError(f"播种量 {self.seeding_rate_jin_per_mu} 斤，超出常规范围 {lo}-{hi} 斤/亩。")

        if self.base_seedlings_wan_per_mu is not None:
            lo, hi = (25, 35) if crop == "wheat" else (15, 25)
            if not (lo <= self.base_seedlings_wan_per_mu <= hi):
                raise ValueError(f"基本苗 {self.base_seedlings_wan_per_mu} 万株，超出常规范围 {lo}-{hi} 万株/亩。")

        if self.moisture_content is not None:
            lo, hi = (10, 16) if crop == "wheat" else (12, 18)
            if not (lo <= self.moisture_content <= hi):
                raise ValueError(f"含水量 {self.moisture_content}%，超出常规范围 {lo}-{hi}%。")

        # 3. 严格时序链条校验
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
                raise ValueError(f"{curr_name}({curr_date}) 不能晚于 {next_name}({next_date})。")

        # 4. 关键生育期间隔校验
        stage_dates = {
            "planting":   self.planting_date,
            "tillering":  self.tillering_stage,
            "jointing":   self.jointing_stage,
            "flowering":  self.flowering_stage,
            "filling":    self.filling_stage,
            "maturity":   self.maturity_stage,
            "harvest":    self.harvest_date,
        }
        MIN_STAGE_GAPS = {
            ("planting",  "tillering"): 5,
            ("tillering", "jointing"):  5,
            ("jointing",  "harvest"):  15,
            ("flowering", "maturity"): 10,
            ("filling",   "maturity"):  7,
        }
        for (a_key, b_key), min_days in MIN_STAGE_GAPS.items():
            date_a = stage_dates.get(a_key)
            date_b = stage_dates.get(b_key)
            if date_a is None or date_b is None:
                continue
            if (date_b - date_a).days < min_days:
                label_a = {
                    "planting": "播种日期", "tillering": "返青/育秧期",
                    "jointing": "拔节/移栽期", "flowering": "开花期",
                    "filling": "灌浆期", "maturity": "成熟期", "harvest": "收获日期"
                }
                raise ValueError(
                    f"{label_a.get(a_key, a_key)}({date_a})到{label_a.get(b_key, b_key)}({date_b})间隔不足 {min_days} 天。"
                )

        return self


# --- 顶层 & AI 响应 ---

class FarmerSurveyRecord(BaseModel):
    """顶层数据模型 — 一份调查表。"""
    farmer_name: Optional[str] = None
    phone: Optional[str] = None
    field_location: Optional[str] = None
    wheat: Optional[CropRecord] = None
    rice: Optional[CropRecord] = None


class LLMResponse(BaseModel):
    """AI 提取结果 — 映射至网页端 Native 交互式卡片。

    通过 json_path 映射将校验错误绑定至具体的输入框，前端通过 `ui_type` 实现渲染分支。
    """
    ui_type: Literal["agri_interactive_form_card"] = "agri_interactive_form_card"
    extracted: Optional[FarmerSurveyRecord] = None
    
    # 字段校验异常映射：
    # 例如：{"wheat.base_seedlings_wan_per_mu": "基本苗 40 万株，超出常规范围 25-35 万株/亩。"}
    validation_errors: dict[str, str] = Field(
        default_factory=dict, 
        description="各字段名或子属性路径到具体校验错误信息的映射字典"
    )
    
    erased: Optional[List[str]] = Field(default_factory=list)
    next_question: str = ""
    user_wants_to_stop: bool = False


# --- 校验错误展平辅助器 ---

def collect_validation_errors(record: FarmerSurveyRecord) -> dict[str, str]:
    """对 FarmerSurveyRecord 运行单步 Pydantic 校验并展平字段错误。
    
    常用于后端 API 在重校验用户修改时，向网页前端卡片返回精确的“红线”定位。
    """
    errors = {}
    try:
        FarmerSurveyRecord.model_validate(record.model_dump())
    except ValidationError as e:
        for err in e.errors():
            # 将 loc tuple 转换为扁平的 json_path 字符串。例如: ("wheat", "base_seedlings_wan_per_mu") -> "wheat.base_seedlings_wan_per_mu"
            path = ".".join([str(item) for item in err["loc"]])
            errors[path] = err["msg"]
    return errors