"""分轮调查的日期、数值和单位解析；重量字段统一为斤。"""
import datetime as dt
import math
import re
from typing import Any, Optional

from zhdate import ZhDate

_CHINESE_MONTH = {
    "正": 1, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12,
    "冬": 11, "腊": 12,
}
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_MISSING = {"", "none", "null", "空", "无"}


def _chinese_day_to_int(text: str) -> Optional[int]:
    text = text.removeprefix("初")
    if text.isdigit():
        return int(text)
    digits = {char: index for index, char in enumerate("一二三四五六七八九", 1)}
    if text in digits:
        return digits[text]
    if text.startswith("廿"):
        return 20 + (digits.get(text[1:], 0) if len(text) <= 2 else 0)
    if "十" in text:
        tens, ones = text.split("十", 1)
        if tens not in ("", "一", "二", "三") or (ones and ones not in digits):
            return None
        return digits.get(tens, 1) * 10 + digits.get(ones, 0)
    return None


def clean_and_parse_date(value: Any) -> Optional[dt.date]:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str):
        raise ValueError(f"无法识别的日期: {value!r}")

    text = value.strip()
    if text.lower() in _MISSING:
        return None
    force_solar = bool(re.search(r"阳历|公历|新历", text))
    explicit_lunar = bool(re.search(r"农历|阴历", text))
    if force_solar and explicit_lunar:
        raise ValueError("日期不能同时标记为公历和农历。")
    is_lunar = not force_solar and bool(
        re.search(r"农历|阴历|正月|冬月|腊月|初|廿", text)
    )
    text = re.sub(r"阳历|公历|新历|农历|阴历", "", text).strip()
    match = re.fullmatch(
        r"(?:(\d{4})[-/.年])?(\d{1,2}|[正一二三四五六七八九十冬腊]{1,2})"
        r"(?:月|[-/.])(?:([初廿一二三四五六七八九十\d]+)[日号]?)?",
        text,
    )
    if not match:
        raise ValueError(f"无法识别的日期 {value!r}，请指明月和日。")
    year_text, month_text, day_text = match.groups()
    year = int(year_text) if year_text else dt.date.today().year
    month = int(month_text) if month_text.isdigit() else _CHINESE_MONTH.get(month_text)
    if day_text is None:
        raise ValueError(f"日期 {value!r} 只有月份，不能猜成某个具体日期。")
    day = _chinese_day_to_int(day_text)
    if month is None or day is None:
        raise ValueError(f"无效的日历日期: {value!r}")
    if is_lunar:
        try:
            return ZhDate(year, month, day).to_datetime().date()
        except (TypeError, ValueError) as exc:
            raise ValueError(f"无效的农历日期: {value!r}") from exc
    try:
        return dt.date(year, month, day)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"无效的公历日期: {value!r}") from exc


def _number_and_unit(value: Any) -> tuple[Optional[float], str]:
    if value is None or value == "":
        return None, ""
    if isinstance(value, bool):
        raise ValueError("布尔值不能作为数值。")
    if isinstance(value, (int, float)):
        number, unit = float(value), ""
    else:
        text = str(value).strip().replace(" ", "")
        if text.lower() in _MISSING:
            return None, ""
        match = re.fullmatch(f"({_NUMBER})([^0-9.+~～–—至到]*)", text)
        if not match:
            raise ValueError(f"需要确定的数值，不能解析 {value!r}。")
        number, unit = float(match[1]), match[2].lower()
    if not math.isfinite(number):
        raise ValueError("数值必须有限，不能使用 NaN 或 Infinity。")
    return number, unit


def clean_and_parse_number(value: Any) -> Optional[float]:
    number, unit = _number_and_unit(value)
    if unit:
        raise ValueError(f"该字段需要不带单位的数值，收到单位 {unit!r}。")
    return number


def _convert(value: Any, factors: dict[str, float], quantity: str) -> Optional[float]:
    number, unit = _number_and_unit(value)
    if number is None:
        return None
    unit = re.sub(r"(?:/亩|每亩)$", "", unit)
    if unit not in factors:
        raise ValueError(f"无法将单位 {unit!r} 换算为{quantity}。")
    return number * factors[unit]


def clean_and_parse_float(value: Any) -> Optional[float]:
    """将重量换算为斤/亩；保留旧函数名供 schema 导入。"""
    return _convert(
        value,
        {"": 1.0, "斤": 1.0, "市斤": 1.0, "公斤": 2.0, "千克": 2.0, "kg": 2.0},
        "斤/亩",
    )


def normalize_water_to_mm(value: Any) -> Optional[float]:
    return _convert(
        value,
        {"": 1.0, "mm": 1.0, "毫米": 1.0, "cm": 10.0, "厘米": 10.0,
         "方": 1.5, "立方": 1.5, "立方米": 1.5},
        "毫米水层",
    )
