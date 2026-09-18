"""分轮调查日期与数值解析，重量字段统一为斤。"""
import re
import math
import datetime as dt
from typing import Any, Optional
from zhdate import ZhDate as _ZhDate

# --- 正则与农历映射 ---

_LUNAR_EXPLICIT = re.compile(r'农历|阴历')
_SOLAR_EXPLICIT = re.compile(r'(阳历|公历|新历)')
_LUNAR_STRONG_SIGNAL = re.compile(r'农历|阴历|正月|腊月|冬月|初[一二三四五六七八九十]|廿[一二三四五六七八九]')

_CHINESE_MONTH = {
    '正': 1, '一': 1, '二': 2, '三': 3, '四': 4, '五': 5, '六': 6,
    '七': 7, '八': 8, '九': 9, '十': 10, '十一': 11, '十二': 12, '腊': 12, '冬': 11,
}


def _chinese_day_to_int(s: str) -> Optional[int]:
    """中文数字日 → int：支持 初X/廿X/十X/二十X/三十 及阿拉伯数字。失败返回 None。"""
    if not s:
        return None
    if s.isdigit():
        return int(s)
    s = s.lstrip('初')
    if not s:
        return None
    if len(s) == 1 and s in '一二三四五六七八九':
        return '一二三四五六七八九'.index(s) + 1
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


def _try_parse_lunar(raw: str) -> Optional[dt.date]:
    """将农历字符串换算为公历 date。失败返回 None。"""
    s = raw
    year = dt.datetime.now().year
    m_year = re.search(r'(\d{4})(?:[-/年]|(?=农历|阴历|正月|腊月|冬月|[一二三四五六七八九十正冬腊初廿]))', s)
    if m_year:
        year = int(m_year.group(1))
    m_marker = _LUNAR_EXPLICIT.search(s)
    if m_marker:
        s = s[m_marker.start():]
    s = _LUNAR_EXPLICIT.sub('', s).strip()
    m_month = re.search(r'([正一二三四五六七八九十冬腊]{1,2}|\d{1,2})月', s)
    if not m_month:
        return None
    month_raw = m_month.group(1)
    month = int(month_raw) if month_raw.isdigit() else _CHINESE_MONTH.get(month_raw)
    if not month:
        return None
    day = None
    day_src = s[m_month.end():].strip()
    if re.search(r'三十[一二三四五六七八九]', day_src):
        return None
    m_day = re.match(r'初[一二三四五六七八九十]|廿[一二三四五六七八九]?|二十[一二三四五六七八九]?|十[一二三四五六七八九]?|三十|[一二三四五六七八九]', day_src)
    if m_day:
        day = _chinese_day_to_int(m_day.group())
    if day is None:
        m_day = re.search(r'(\d{1,2})[日号]?', s[m_month.end():])
        if m_day:
            day = int(m_day.group(1))
    if day is None:
        day = 15
    try:
        return _ZhDate(year, month, day).to_datetime().date()
    except Exception:
        return None


def clean_and_parse_date(v: Any) -> Optional[dt.date]:
    """自愈日期解析"""
    if not v:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, str):
        v = v.strip()
        force_solar = bool(_SOLAR_EXPLICIT.search(v))
        if force_solar:
            v = _SOLAR_EXPLICIT.sub('', v).strip()
        if not force_solar and _LUNAR_STRONG_SIGNAL.search(v):
            solar = _try_parse_lunar(v)
            if solar:
                return solar
            if re.search(r'农历|阴历|正月|腊月|冬月', v) and re.search(r'[初廿十][一二三四五六七八九]|三十', v):
                raise ValueError(f"日期 '{v}' 不是合法的农历日期，请修正（如：农历二月三十；农历月份没有三十一）。")
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try: return dt.datetime.strptime(v, fmt).date()
            except ValueError: continue
        m = re.search(r"(?:(\d{4})[-/年])?(\d{1,2})[-/月](\d{1,2})[日号]?", v)
        if m:
            y, mon, d = m.groups()
            year = int(y) if y else dt.datetime.now().year
            try: return dt.date(year, int(mon), int(d))
            except ValueError: pass
        m = re.search(r"(?:(\d{4})[-/年])?([正一二三四五六七八九十冬腊]{1,2})月([初廿0-9一二三四五六七八九十]{1,4})[日号]?", v)
        if m:
            y, mon_ch, d_raw = m.groups()
            year = int(y) if y else dt.datetime.now().year
            mon = _CHINESE_MONTH.get(mon_ch)
            d = _chinese_day_to_int(d_raw)
            if mon and d:
                try: return dt.date(year, mon, d)
                except ValueError: pass
        m_month = re.search(r"(?:(\d{4})[-/年])?(\d{1,2}|[正一二三四五六七八九十冬腊]{1,2})月", v)
        if m_month:
            y, mon_raw = m_month.groups()
            year = int(y) if y else dt.datetime.now().year
            mon = _CHINESE_MONTH.get(mon_raw) if not mon_raw.isdigit() else int(mon_raw)
            if re.search(r'(\d{1,2})[日号]|[初廿][一二三四五六七八九十]|十[一二三四五六七八九]|二十|三十', v[m_month.end():]):
                raise ValueError(f"日期 '{v}' 中的日不合法，请修正（如：6月30日）。")
            try: return dt.date(year, mon, 15)
            except ValueError: pass
    raise ValueError(f"无法识别的日期 '{v}'，请指明月和日（如：6月20日）。")


def clean_and_parse_number(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError("布尔值不能作为数值。")
    try:
        number = float(v)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"需要不带单位的数值，收到 {v!r}。") from exc
    if not math.isfinite(number):
        raise ValueError("数值必须有限，不能使用 NaN 或 Infinity。")
    return number


def clean_and_parse_float(v: Any) -> Optional[float]:
    """重量字段以斤为标准；不能用于面积、成本、养分或灌水量。"""
    if isinstance(v, str):
        text = v.strip().replace(" ", "")
        match = re.fullmatch(r"([-+]?(?:\d+(?:\.\d*)?|\.\d+))(公斤|千克|kg|斤)?(?:/亩|每亩)?", text, re.IGNORECASE)
        if match:
            number = clean_and_parse_number(match[1])
            return number * 2 if (match[2] or '').lower() in ('公斤', '千克', 'kg') else number
    return clean_and_parse_number(v)
