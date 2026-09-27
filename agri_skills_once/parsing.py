"""日期与公制数值解析；不将区间、未知单位或非有限值猜成确定值。"""
import datetime as dt
import math
import re
from typing import Any, Optional

try:
    from zhdate import ZhDate
except ImportError:
    ZhDate = None

_CHINESE_MONTH = {
    '正': 1, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6,
    '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12, '腊': 12, '冬': 11,
}
_NUMBER = r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?'
_MISSING = {'', 'none', 'null', '空', '无'}


def _chinese_day_to_int(text: str) -> Optional[int]:
    text = text.removeprefix('初')
    if text.isdigit():
        return int(text)
    digits = {c: i for i, c in enumerate('一二三四五六七八九', 1)}
    if text in digits:
        return digits[text]
    if text.startswith('廿'):
        return 20 + (digits.get(text[1:], 0) if len(text) <= 2 else 0)
    if '十' in text:
        tens, ones = text.split('十', 1)
        if tens not in ('', '一', '二', '三') or (ones and ones not in digits):
            return None
        return digits.get(tens, 1) * 10 + digits.get(ones, 0)
    return None


def clean_and_parse_date(v: Any, default_year: Optional[int] = None) -> Optional[dt.date]:
    if v is None or v == '':
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if not isinstance(v, str):
        raise ValueError(f'无法识别的日期: {v!r}')
    text = v.strip()
    if text.lower() in _MISSING:
        return None
    solar = bool(re.search(r'阳历|公历|新历', text))
    explicit_lunar = bool(re.search(r'农历|阴历', text))
    if solar and explicit_lunar:
        raise ValueError('日期同时标记公历与农历，请确认。')
    lunar = not solar and bool(re.search(r'农历|阴历|正月|腊月|冬月|初|廿', text))
    text = re.sub(r'阳历|公历|新历|农历|阴历', '', text).strip()
    match = re.fullmatch(
        r'(?:(\d{4})[-/.年])?(\d{1,2}|[正一二三四五六七八九十冬腊]{1,2})'
        r'(?:月|[-/.])(?:([初廿一二三四五六七八九十\d]+)[日号]?)?', text)
    if not match:
        raise ValueError(f'无法识别的日期 {v!r}，请指明月和日。')
    year_text, month_text, day_text = match.groups()
    year = int(year_text) if year_text else (default_year or dt.date.today().year)
    month = int(month_text) if month_text.isdigit() else _CHINESE_MONTH.get(month_text)
    if day_text is None:
        raise ValueError(f'日期 {v!r} 只有月份，不能猜成某个具体日期。')
    day = _chinese_day_to_int(day_text)
    if month is None or day is None:
        raise ValueError(f'无效的日历日期: {v!r}')
    if lunar:
        if ZhDate is None:
            raise ValueError('农历日期需要安装 zhdate，不能按公历替代。')
        try:
            return ZhDate(year, month, day).to_datetime().date()
        except (ValueError, TypeError) as exc:
            raise ValueError(f'无效的农历日期: {v!r}') from exc
    try:
        return dt.date(year, month, day)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f'无效的公历日期: {v!r}') from exc


def parse_date_str(v: Any, default_year: Optional[int] = None) -> Optional[str]:
    value = clean_and_parse_date(v, default_year)
    return value.isoformat() if value else None


def _number_and_unit(v: Any):
    if v is None or v == '':
        return None, ''
    if isinstance(v, bool):
        raise ValueError('布尔值不能作为数值。')
    if isinstance(v, (int, float)):
        value, unit = float(v), ''
    else:
        text = str(v).strip().replace(' ', '')
        if text.lower() in _MISSING:
            return None, ''
        match = re.fullmatch(f'({_NUMBER})([^0-9.+~～–—至到]*)', text)
        if not match:
            raise ValueError(f'需要确定的数值，不能解析 {v!r}；区间请保留在备注中。')
        value, unit = float(match[1]), match[2].lower()
        if '-' in unit:
            raise ValueError(f'不能将区间 {v!r} 转为单值。')
    if not math.isfinite(value):
        raise ValueError('数值必须有限，不能使用 NaN 或 Infinity。')
    return value, unit


def normalize_numeric(v: Any) -> Optional[float]:
    value, unit = _number_and_unit(v)
    if unit not in ('', '亩', '元', '元/亩', '元每亩', '万', '万株/亩', '株', '个', '年', 'g/kg', 'mg/kg', 'g/cm³', 'g/cm3'):
        raise ValueError(f'不支持的数值单位: {unit!r}')
    return value


def _convert(v: Any, factors: dict) -> Optional[float]:
    value, unit = _number_and_unit(v)
    if value is None:
        return None
    unit = re.sub(r'(?:/亩|每亩)$', '', unit)
    if unit not in factors:
        raise ValueError(f'无法换算单位 {unit!r}，请提供明确单位；体积转重量需要密度。')
    return value * factors[unit]


def normalize_weight_to_kg(v: Any) -> Optional[float]:
    return _convert(v, {'': 1, '公斤': 1, '千克': 1, 'kg': 1, '斤': .5, '市斤': .5,
                        '两': .05, '克': .001, 'g': .001, '毫克': .000001, 'mg': .000001,
                        '吨': 1000, 't': 1000})


def normalize_length_to_cm(v: Any) -> Optional[float]:
    return _convert(v, {'': 1, '厘米': 1, '公分': 1, 'cm': 1, '毫米': .1, 'mm': .1,
                        '米': 100, 'm': 100, '寸': 3.33, '尺': 33.33})


def normalize_water_to_mm(v: Any) -> Optional[float]:
    return _convert(v, {'': 1, '毫米': 1, 'mm': 1, '厘米': 10, 'cm': 10,
                        '方': 1.5, '立方': 1.5, '立方米': 1.5})


def normalize_pct(v: Any) -> Optional[float]:
    value, unit = _number_and_unit(v)
    if value is None:
        return None
    if unit not in ('', '%', '％', '个水', '点', '个点'):
        raise ValueError(f'不支持的含水量单位: {unit!r}')
    if isinstance(v, str) and 0 < value < 1 and not unit:
        return value * 100
    return value
