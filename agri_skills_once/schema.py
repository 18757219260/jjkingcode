# -*- coding: utf-8 -*-
"""schema.py — 一次性口语农事结构化数据模型 。

架构与分类：
  1. 基本信息 (BasicInfo: 管理分区, 品种名称, 作物类型, 地块位置, 面积, 年份)
  2. 耕作与整地 (TillageInfo: 前茬作物, 秸秆处理, 泡田, 耕地, 耕深, 打浆, 平地方式)
  3. 播种与移栽 (SowingInfo: 种植方式, 播种日期, 播量, 播深, 移栽, 行株距, 穴苗数, 基本苗)
  4. 施肥管理 (FertilizationItem, 动态列表: 底肥与多次追肥)
  5. 灌溉与排水 (IrrigationItem, 动态列表: 灌水, 排水, 晒田, 深度, 水量, 方式)
  6. 植保防治 (PlantProtectionItem, 动态列表: 封闭除草, 杀虫, 杀菌, 药剂, 用量)
  7. 巡田与生育期 (ScoutingAndPhenology: 巡田见闻列表 + 关键生理发育期标记)
  8. 收获信息 (HarvestInfo: 收获日期, 亩产量, 含水量, 备注)
  9. 土壤与测土养分 (SoilAndNutrients: 质地, 测土, 有机质, NPK, pH, 容重; 受 enable_soil 控制)
  10. 成本与经济效益 (CostAndEconomics: 种子/肥料/农药/灌溉/机械/地租成本, 售粮收益; 受 enable_costs 控制)
  11. 杂项与上下文 (FieldBlock, weather_ref, notes, validation_warnings, raw_input; 受 enable_gis/weather 控制)

核心原则：
  - 公制统一: 斤->kg (1斤=0.5kg), 公分/寸->cm, 方->mm, 水分点->%
  - 硬校验严格拦截: 时序颠倒、负数、无效日历抛出 ValueError 拒绝落盘
  - 软校验友好警示: 农艺合理性范围生成 warnings
  - 增量智能合并: 支持多农时自动追加合并到同一管理分区档案，损坏文件自动 .bak 备份
"""
import os
import re
import json
import uuid
import shutil
import datetime as dt
from typing import Optional, List, Dict, Any, Union, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, ValidationError

try:
    from zhdate import ZhDate as _ZhDate
except ImportError:
    _ZhDate = None

# --- 正则与日历/单位预编译 ---

_LUNAR_EXPLICIT = re.compile(r'农历|阴历')
_SOLAR_EXPLICIT = re.compile(r'(阳历|公历|新历)')
_LUNAR_STRONG_SIGNAL = re.compile(r'农历|阴历|正月|腊月|冬月|初[一二三四五六七八九十]|廿[一二三四五六七八九]')

_CHINESE_MONTH = {
    '正': 1, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6,
    '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12, '腊': 12, '冬': 11,
}

_RE_ISO_DATE = re.compile(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})')
_RE_CN_DATE = re.compile(r'(?:(\d{4})[-/年])?(\d{1,2})[-/月](\d{1,2})[日号]?')
_RE_SHORT_DATE = re.compile(r'(?:(\d{4})[-/年])?(\d{1,2}|[正一二三四五六七八九十冬腊]{1,2})月')
_RE_NUMERIC = re.compile(r'[-+]?\d*\.?\d+')
_RE_UNIT_GRAM = re.compile(r'(?<![kKmMgG])g(?:[/每\u4e00-\u9fa5\s]|$)|克')
_RE_UNIT_METER = re.compile(r'(?<![a-zA-Z])m(?:[/每\u4e00-\u9fa5\s]|$)|(?<=\d)m(?:[/每\u4e00-\u9fa5\s]|$)|米')
_RE_UNIT_TON = re.compile(r'吨|t\b')

_RE_FILENAME_CTRL = re.compile(r'[\r\n\t]')
_RE_FILENAME_ILLEGAL = re.compile(r'[\\/*?:"<>|]')
_WINDOWS_RESERVED_NAMES = {
    'CON', 'PRN', 'AUX', 'NUL',
    'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
    'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9'
}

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


# --- 工具函数：配置加载与文件名清洗 ---

def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """加载配置开关，默认全部关闭以保持轻量纯粹。"""
    defaults = {
        "enable_gis": False,
        "enable_costs": False,
        "enable_soil": False,
        "enable_weather": False,
        "enable_variety": False
    }
    if not config_path:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        config_path = os.path.join(base_dir, "config.json")
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    # 兼容嵌套 modules 或扁平配置
                    mods = data.get("modules", data)
                    for k in defaults:
                        if k in mods:
                            defaults[k] = bool(mods[k])
        except Exception:
            pass
    return defaults


def sanitize_filename(name: Optional[str]) -> str:
    """清洗地块名称，防止路径穿透与系统非法字符。"""
    if not name:
        return "default_zone"
    s = str(name).strip()
    s = _RE_FILENAME_CTRL.sub('', s)
    s = s.replace("..", "_")
    s = _RE_FILENAME_ILLEGAL.sub('_', s)
    s = re.sub(r'\s+', '_', s).strip('._ ')
    if not s:
        return "default_zone"
    if s.upper() in _WINDOWS_RESERVED_NAMES:
        s = f"_{s}"
    return s[:64]


# --- 工具函数：中文数字与日期清洗 ---

def _chinese_day_to_int(s: str) -> Optional[int]:
    """中文数字日 -> int：支持 初X/廿X/十X/二十X/三十 及阿拉伯数字。"""
    if not s:
        return None
    if s.isdigit():
        return int(s)
    s = s.lstrip('初')
    if not s:
        return None
    if s == '三十':
        return 30
    tens = 0
    if s.startswith('廿'):
        tens, s = 2, s[1:]
    elif s.startswith('三'):
        tens, s = 3, s[1:]
    elif s.startswith('二'):
        tens, s = 2, s[1:]
    elif s.startswith('十'):
        tens, s = 1, s[1:]
    ones = {'一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
            '六': 6, '七': 7, '八': 8, '九': 9}
    if tens == 0:
        return ones.get(s)
    if not s:
        return tens * 10
    if s.startswith('十'):
        s = s[1:]
        if not s:
            return tens * 10
    return tens * 10 + ones[s] if s in ones else None


def clean_and_parse_date(v: Any, default_year: Optional[int] = None) -> Optional[dt.date]:
    """自愈日期解析：标准公历、中文月日、农历平滑转换。无效日历显式抛出 ValueError。"""
    if not v:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if not isinstance(v, str):
        v = str(v)
    s = v.strip()
    if not s or s.lower() in ('none', 'null', '空', '无'):
        return None

    # 标准 ISO 匹配
    m_iso = _RE_ISO_DATE.search(s)
    if m_iso:
        y, m, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            return dt.date(y, m, d)
        except (ValueError, OverflowError):
            raise ValueError(f"无效的公历日历日期: '{s}'")

    cur_year = default_year or dt.datetime.now().year

    # 农历解析
    if _LUNAR_STRONG_SIGNAL.search(s) and _ZhDate:
        m_year = re.search(r'(\d{4})年', s)
        year = int(m_year.group(1)) if m_year else cur_year
        s_clean = _LUNAR_EXPLICIT.sub('', s).strip()
        m_month = re.search(r'([正一二三四五六七八九十冬腊]{1,2}|\d{1,2})月', s_clean)
        if m_month:
            m_raw = m_month.group(1)
            month = int(m_raw) if m_raw.isdigit() else _CHINESE_MONTH.get(m_raw)
            if month:
                day_src = s_clean[m_month.end():].strip()
                m_day = re.match(r'初[一二三四五六七八九十]|廿[一二三四五六七八九]?|二十[一二三四五六七八九]?|十[一二三四五六七八九]?|三十|[一二三四五六七八九]', day_src)
                day = _chinese_day_to_int(m_day.group()) if m_day else None
                if day is None:
                    m_d = re.search(r'(\d{1,2})[日号]?', day_src)
                    if m_d:
                        day = int(m_d.group(1))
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
                    raise ValueError(f"无效的农历日期: '{s}'")

    # 中文公历匹配
    m_cn = _RE_CN_DATE.search(s)
    if m_cn:
        y_str, m_str, d_str = m_cn.groups()
        year = int(y_str) if y_str else cur_year
        month = int(m_str)
        day = int(d_str)
        try:
            return dt.date(year, month, day)
        except (ValueError, OverflowError):
            raise ValueError(f"无效的中文公历日期: '{s}'")

    # 仅提到月份（默认当月15日）
    m_short = _RE_SHORT_DATE.search(s)
    if m_short:
        y_str, m_raw = m_short.groups()
        year = int(y_str) if y_str else cur_year
        month = _CHINESE_MONTH.get(m_raw) if not m_raw.isdigit() else int(m_raw)
        if month and 1 <= month <= 12:
            return dt.date(year, month, 15)

    raise ValueError(f"无法识别的日期格式: '{s}'，请指明月和日（如：6月20日）。")


def parse_date_str(v: Any, default_year: Optional[int] = None) -> Optional[str]:
    """返回 ISO YYYY-MM-DD 字符串格式的日期。"""
    d = clean_and_parse_date(v, default_year=default_year)
    return d.isoformat() if d else None


# --- 工具函数：数值与单位公制归一化 ---

def normalize_numeric(v: Any) -> Optional[float]:
    """纯数值提取。"""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s or s.lower() in ('none', 'null', '空', '无'):
        return None
    m = _RE_NUMERIC.search(s)
    if m:
        try:
            return float(m.group(0))
        except ValueError:
            return None
    return None


def normalize_weight_to_kg(v: Any) -> Optional[float]:
    """重量统一折算为千克 (kg)：斤/市斤*0.5, 克/g*0.001, 毫克/mg*1e-6, 毫升/ml*0.001, 吨/t*1000, 公斤/kg*1.0。"""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    raw_num = normalize_numeric(s)
    if raw_num is None:
        return None
    s_lower = s.lower()
    if '毫克' in s or 'mg' in s_lower:
        return round(raw_num * 0.000001, 7)
    if '毫升' in s or 'ml' in s_lower:
        return round(raw_num * 0.001, 5)
    if ('克' in s or _RE_UNIT_GRAM.search(s_lower)) and '千克' not in s and 'kg' not in s_lower:
        return round(raw_num * 0.001, 5)
    if _RE_UNIT_TON.search(s_lower):
        return round(raw_num * 1000.0, 2)
    if '两' in s and '两优' not in s:
        return round(raw_num * 0.05, 4)
    if '斤' in s and '公斤' not in s and 'kg' not in s_lower:
        return round(raw_num * 0.5, 4)
    return round(raw_num, 4)


def normalize_length_to_cm(v: Any) -> Optional[float]:
    """长度/深度统一折算为厘米 (cm)：寸*3.33, 尺*33.3, 米/m*100, 公分/cm*1.0, 毫米/mm*0.1。"""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    raw_num = normalize_numeric(s)
    if raw_num is None:
        return None
    s_lower = s.lower()
    if '毫米' in s or 'mm' in s_lower:
        return round(raw_num * 0.1, 2)
    if ('米' in s or _RE_UNIT_METER.search(s_lower)) and '厘米' not in s and '毫米' not in s and 'cm' not in s_lower and 'mm' not in s_lower:
        return round(raw_num * 100.0, 2)
    if '寸' in s:
        return round(raw_num * 3.33, 2)
    if '尺' in s:
        return round(raw_num * 33.33, 2)
    return round(raw_num, 2)


def normalize_pct(v: Any) -> Optional[float]:
    """含水量百分比折算（“20个水/点” -> 20.0）。"""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    raw_num = normalize_numeric(s)
    if raw_num is not None:
        if raw_num > 0 and raw_num < 1.0 and '%' not in s:
            return round(raw_num * 100.0, 2)
        return round(raw_num, 2)
    return None


class BasicInfo(BaseModel):
    """1. 基本信息"""
    model_config = ConfigDict(extra='ignore')

    management_zone: Optional[str] = Field(None, description="管理分区/田块名称 (如 东区1号地, 高产田)")
    variety_name: Optional[str] = Field(None, description="作物品种名称 (如 南粳46, 扬麦23)")
    crop_type: Optional[str] = Field(None, description="作物类型 (rice / winter_wheat / spring_wheat)")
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
        return int(val) if val is not None else None


class TillageInfo(BaseModel):
    """2. 耕作与整地信息"""
    model_config = ConfigDict(extra='ignore')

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
    model_config = ConfigDict(extra='ignore')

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
    model_config = ConfigDict(extra='ignore')

    period: Optional[str] = Field(None, description="施肥类型 (底肥 / 追肥)")
    fertilizer_type: Optional[str] = Field(None, description="肥料类型 (尿素/15-15-15复合肥/磷酸二铵/有机肥/叶面肥等)")
    amount_kg_per_mu: Optional[float] = Field(None, description="施肥量 (单位: kg/亩，斤已换算)")
    application_method: Optional[str] = Field(None, description="施肥方式 (撒施/无人机飞施/水肥一体/开沟条施等)")
    date: Optional[str] = Field(None, description="施肥日期 (可选，YYYY-MM-DD)")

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
    model_config = ConfigDict(extra='ignore')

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
        if isinstance(v, str):
            s = v.strip()
            m_fang = re.search(r'([\d\.]+)\s*(?:方|立方米|立方)', s)
            if m_fang:
                return round(float(m_fang.group(1)) * 1.5, 2)
        val = normalize_numeric(v)
        if val is not None and val < 0:
            raise ValueError(f"灌水量不能为负数: {val} mm。")
        return val


class PlantProtectionItem(BaseModel):
    """6. 植保与防治操作记录"""
    model_config = ConfigDict(extra='ignore')

    date: Optional[str] = Field(None, description="喷药日期 (YYYY-MM-DD)")
    target: Optional[str] = Field(None, description="防治对象 (封闭除草/草害/二化螟/稻飞虱/纹枯病/稻瘟病/赤霉病)")
    pesticide_name: Optional[str] = Field(None, description="药剂名称 (丙草胺/吡虫啉/苯醚甲环唑/氯虫苯甲酰胺/戊唑醇)")
    dosage: Optional[str] = Field(None, description="用量原始描述 (如 50克/亩, 100ml/亩, 1.5两/亩)")
    dosage_kg_per_mu: Optional[float] = Field(None, description="折算千克/亩 (若适用)")
    application_method: Optional[str] = Field(None, description="施药方式 (无人机飞防/人工喷雾器/自走式喷雾机)")
    growth_stage: Optional[str] = Field(None, description="对应生育期")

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


class ScoutingItem(BaseModel):
    """7.1 巡田见闻记录项"""
    model_config = ConfigDict(extra='ignore')

    date: Optional[str] = Field(None, description="巡田日期 (YYYY-MM-DD)")
    growth_stage_or_leaf_age: Optional[str] = Field(None, description="叶龄或生育期 (如 4叶1心 / 分蘖盛期 / 拔节 / 齐穗 / 灌浆)")
    observation_notes: Optional[str] = Field(None, description="田间长势、苗情与病虫见闻记录")

    @field_validator('date', mode='before')
    @classmethod
    def clean_date(cls, v):
        return parse_date_str(v)


class ScoutingAndPhenology(BaseModel):
    """7. 巡田与生育期综合"""
    model_config = ConfigDict(extra='ignore')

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
    model_config = ConfigDict(extra='ignore')

    harvest_date: Optional[str] = Field(None, description="收获日期 (YYYY-MM-DD)")
    yield_kg_per_mu: Optional[float] = Field(None, description="实收亩产量 (单位: kg/亩，斤已换算)")
    moisture_content_pct: Optional[float] = Field(None, description="收获含水量百分比 (%)")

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
    model_config = ConfigDict(extra='ignore')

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
    model_config = ConfigDict(extra='ignore')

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
    model_config = ConfigDict(extra='ignore')

    name: Optional[str] = None
    geojson_ref: Optional[str] = None
    feature_index: int = 0
    area_mu: Optional[float] = None
    center_lon: Optional[float] = None
    center_lat: Optional[float] = None


class AgriculturalRecord(BaseModel):
    """农事结构化总档案 """
    model_config = ConfigDict(extra='ignore')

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


def merge_and_save_record(
    new_data: Union[dict, AgriculturalRecord],
    output_dir: str = "skill_outputs",
    config_path: Optional[str] = None
) -> Dict[str, Any]:
    """增量合并保存
    """
    cfg = load_config(config_path)

    if isinstance(new_data, dict):
        record = AgriculturalRecord.model_validate(new_data)
    else:
        record = new_data

    # 1. 运行软校验补充警示
    soft_warns = soft_validate(record)
    existing_warn_msgs = {w.get("message") for w in record.validation_warnings}
    for w in soft_warns:
        if w.get("message") not in existing_warn_msgs:
            record.validation_warnings.append(w)
            existing_warn_msgs.add(w.get("message"))

    os.makedirs(output_dir, exist_ok=True)
    zone = record.basic_info.management_zone or record.basic_info.field_location or "default_zone"
    safe_zone = sanitize_filename(zone)
    year = record.basic_info.crop_year or dt.date.today().year
    filename = f"{safe_zone}_{year}.json"
    file_path = os.path.join(output_dir, filename)

    if os.path.exists(file_path):
        old_record = None
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                old_json = json.load(f)
            old_record = AgriculturalRecord.model_validate(old_json)
        except Exception as e:
            # 旧档案破损保护: 备份原文件为 *.bak
            bak_path = f"{file_path}.bak"
            try:
                shutil.copy2(file_path, bak_path)
                record.notes.append(f"旧档案读取异常 ({e})，已自动备份原文件至 {os.path.basename(bak_path)}")
            except Exception:
                pass

        if old_record is not None:
            # 合并 basic_info
            for k, v in record.basic_info.model_dump().items():
                if v is not None:
                    setattr(old_record.basic_info, k, v)

            # 合并 tillage_info
            for k, v in record.tillage_info.model_dump().items():
                if v is not None:
                    if k == "tillage_methods":
                        merged_methods = list(dict.fromkeys(old_record.tillage_info.tillage_methods + v))
                        old_record.tillage_info.tillage_methods = merged_methods
                    else:
                        setattr(old_record.tillage_info, k, v)

            # 合并 sowing_info
            for k, v in record.sowing_info.model_dump().items():
                if v is not None:
                    setattr(old_record.sowing_info, k, v)

            # 追加合并 fertilization_records (复合去重: date + period + fertilizer_type + amount)
            existing_fert = {(x.date, x.period, x.fertilizer_type, x.amount_kg_per_mu) for x in old_record.fertilization_records}
            for f_item in record.fertilization_records:
                key = (f_item.date, f_item.period, f_item.fertilizer_type, f_item.amount_kg_per_mu)
                if key not in existing_fert:
                    old_record.fertilization_records.append(f_item)
                    existing_fert.add(key)

            # 追加合并 irrigation_records (复合去重: date + operation_type + amount_mm)
            existing_irr = {(x.date, x.operation_type, x.amount_mm) for x in old_record.irrigation_records}
            for i_item in record.irrigation_records:
                key = (i_item.date, i_item.operation_type, i_item.amount_mm)
                if key not in existing_irr:
                    old_record.irrigation_records.append(i_item)
                    existing_irr.add(key)

            # 追加合并 plant_protection_records (复合去重: date + target + pesticide_name)
            existing_pp = {(x.date, x.target, x.pesticide_name) for x in old_record.plant_protection_records}
            for p_item in record.plant_protection_records:
                key = (p_item.date, p_item.target, p_item.pesticide_name)
                if key not in existing_pp:
                    old_record.plant_protection_records.append(p_item)
                    existing_pp.add(key)

            # 追加合并 scouting_records (去重: date + growth_stage_or_leaf_age)
            existing_sc = {(x.date, x.growth_stage_or_leaf_age) for x in old_record.scouting_and_phenology.scouting_records}
            for s_item in record.scouting_and_phenology.scouting_records:
                key = (s_item.date, s_item.growth_stage_or_leaf_age)
                if key not in existing_sc:
                    old_record.scouting_and_phenology.scouting_records.append(s_item)
                    existing_sc.add(key)

            # 合并发育期标记
            for k, v in record.scouting_and_phenology.model_dump().items():
                if k != "scouting_records" and v is not None:
                    setattr(old_record.scouting_and_phenology, k, v)

            # 合并 harvest_info
            for k, v in record.harvest_info.model_dump().items():
                if v is not None:
                    setattr(old_record.harvest_info, k, v)

            # 合并土壤扩展 (若开启)
            if record.soil_and_nutrients:
                if old_record.soil_and_nutrients is None:
                    old_record.soil_and_nutrients = SoilAndNutrients()
                for k, v in record.soil_and_nutrients.model_dump().items():
                    if v is not None:
                        setattr(old_record.soil_and_nutrients, k, v)

            # 合并成本扩展 (若开启)
            if record.cost_and_economics:
                if old_record.cost_and_economics is None:
                    old_record.cost_and_economics = CostAndEconomics()
                for k, v in record.cost_and_economics.model_dump().items():
                    if v is not None:
                        setattr(old_record.cost_and_economics, k, v)

            # 合并 GIS
            if record.gis_info:
                old_record.gis_info = record.gis_info
            if record.weather_ref:
                old_record.weather_ref = record.weather_ref

            # 合并 notes 与 validation_warnings
            for n in record.notes:
                if n not in old_record.notes:
                    old_record.notes.append(n)
            for w in record.validation_warnings:
                if w not in old_record.validation_warnings:
                    old_record.validation_warnings.append(w)

            # 合并 raw_input 列表（按轮次追加去重）
            for inp in record.raw_input:
                if inp not in old_record.raw_input:
                    old_record.raw_input.append(inp)

            old_record.updated_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            record = old_record

    # 2. 校验时序完整性
    record = record.validate_chronology_and_rules()

    # 3. 依据 config.json 过滤未启用的扩展字段
    record_dict = record.model_dump()
    if not cfg.get("enable_soil", False):
        record_dict.pop("soil_and_nutrients", None)
    if not cfg.get("enable_costs", False):
        record_dict.pop("cost_and_economics", None)
    if not cfg.get("enable_gis", False):
        record_dict.pop("gis_info", None)
    if not cfg.get("enable_weather", False):
        record_dict.pop("weather_ref", None)

    # 4. 落盘持久化
    with open(file_path, 'w', encoding='utf-8') as f:
        json.dump(record_dict, f, ensure_ascii=False, indent=2)

    return {
        "status": "success",
        "file_path": file_path,
        "record": record_dict,
        "warnings": record.validation_warnings
    }
