"""保留原始单位和时间精度；只有依据明确时才计算标准值。"""
from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
MASS_UNITS = {"kg": 1, "公斤": 1, "千克": 1, "斤": .5, "市斤": .5,
              "两": .05, "g": .001, "克": .001, "mg": .000001, "毫克": .000001,
              "t": 1000, "吨": 1000}
VOLUME_UNITS = {"l": 1, "升": 1, "ml": .001, "毫升": .001}
WATER_UNITS = {"mm": 1, "毫米": 1, "cm": 10, "厘米": 10}
MONEY_UNITS = {"元": 1, "块": 1, "块钱": 1, "yuan": 1}
COUNT_UNITS = {"袋", "瓶", "包", "桶", "盒", "支", "粒", "片", "株", "穴", "次", "天"}
MISSING = {"", "未知", "不知道", "不记得", "未记录", "未实施", "none", "null"}


class InputShapeError(ValueError):
    """载荷结构错误，不作为待核实事实吞掉。"""


def number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (dict, list, tuple)):
        raise InputShapeError("数值不能是对象或数组")
    if isinstance(value, bool):
        raise ValueError("布尔值不能作为数值")
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"需要明确的数值：{value!r}") from exc
    if not math.isfinite(result):
        raise ValueError("数值必须有限，不能使用 NaN 或 Infinity")
    return result


def nonnegative(value: Any) -> float | None:
    result = number(value)
    if result is not None and result < 0:
        raise ValueError("数量不能为负数")
    return result


def measurement(value: Any) -> dict | None:
    """接受原述或明确的数值/单位；缺单位或基准时保留未知，不猜测。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise InputShapeError("布尔值不能作为用量")
    if isinstance(value, (int, float)):
        return {"raw": str(value), "value": nonnegative(value), "basis": "unknown"}
    if isinstance(value, str):
        result = {"raw": value}
    elif isinstance(value, dict):
        result = dict(value)
    else:
        raise InputShapeError("用量必须是原始文字或数值/单位对象")
    raw = result.get("raw")
    if raw is not None and not isinstance(raw, str):
        raise InputShapeError("用量原述必须是文本")
    basis = result.get("basis", "unknown")
    if not isinstance(basis, str) or basis not in {"per_mu", "total", "unknown"}:
        raise InputShapeError("数量基准仅支持 per_mu、total、unknown")
    supplied_unit = result.get("unit")
    if supplied_unit is not None and not isinstance(supplied_unit, str):
        raise InputShapeError("用量单位必须是文本")
    if supplied_unit and re.search(r"(?:/亩|每亩)$", supplied_unit):
        if basis == "total":
            raise ValueError("单位明确为每亩，与总量基准冲突")
        result["unit"] = re.sub(r"(?:/亩|每亩)$", "", supplied_unit)
        result["basis"] = basis = "per_mu"
    if result.get("value") is not None:
        result["value"] = nonnegative(result["value"])
    if raw and raw.strip().lower() not in MISSING:
        text = re.sub(r"\s+", "", raw).replace("每亩", "/亩")
        explicit = "/亩" in text or text.startswith("亩用")
        if explicit and basis == "total":
            raise ValueError("原述为每亩用量，与总量基准冲突")
        if explicit:
            result["basis"] = "per_mu"
        text = re.sub(r"^(?:总共|总计|一共|共计|合计|共|亩用)", "", text)
        if re.match(r"^(?:总共|总计|一共|共计|合计|共)", raw.strip()) and not explicit:
            if basis == "per_mu":
                raise ValueError("原述为总量，与每亩基准冲突")
            result["basis"] = "total"
        text = text.removesuffix("/亩")
        match = re.fullmatch(f"({_NUMBER})([^0-9]+)?", text)
        if match:
            unit = match[2]
            explicit_unit = (not unit or unit_factor(unit)[0] is not None or unit in COUNT_UNITS
                             or unit == result.get("unit") or any(unit.startswith(money + "/") for money in MONEY_UNITS))
            if not explicit_unit:
                match = None
        if match:
            amount, unit = nonnegative(match[1]), match[2]
            if result.get("value") is None:
                result["value"] = amount
                if unit and not result.get("unit"):
                    result["unit"] = unit
            elif unit:
                supplied_unit = result.get("unit") or unit
                dimension, factor = unit_factor(unit)
                other_dimension, other_factor = unit_factor(supplied_unit)
                if dimension == other_dimension and (dimension is not None or unit == supplied_unit):
                    if not math.isclose(amount * factor, result["value"] * other_factor, rel_tol=1e-9):
                        raise ValueError("原始用量与结构化数值不一致")
                elif unit != supplied_unit:
                    raise ValueError("原始用量与结构化单位不一致")
                result.setdefault("unit", unit)
    result.setdefault("basis", basis)
    return result


def unit_factor(unit: str | None) -> tuple[str | None, float]:
    text = (unit or "").lower().strip()
    for dimension, units in (("mass", MASS_UNITS), ("volume", VOLUME_UNITS),
                             ("water", WATER_UNITS), ("money", MONEY_UNITS)):
        if text in units:
            return dimension, units[text]
    if text in {"方", "立方", "立方米", "m3", "m³"}:
        return "water_volume", 1
    return None, 1


def standard_measurement(value: dict | None, *, area_mu: float | None = None) -> dict | None:
    """计算视图，不回写原量；未知面积仍能保留标准总量。"""
    if not value or value.get("value") is None or not value.get("unit"):
        return None
    dimension, factor = unit_factor(value["unit"])
    if dimension is None:
        return None
    amount = nonnegative(value["value"]) * factor
    unit = {"mass": "kg", "volume": "L", "water": "mm", "money": "元", "water_volume": "m³"}[dimension]
    basis = value.get("basis", "unknown")
    if basis == "total" and area_mu is not None and area_mu > 0:
        amount /= area_mu
        basis = "per_mu"
    if dimension == "water_volume" and basis == "per_mu":
        amount *= 1.5
        unit = "mm"
    return {"value": amount, "unit": unit, "basis": basis}


def date_value(value: Any, *, year: int | None = None,
               reference_date: str | None = None) -> tuple[str | None, str | None, str]:
    if value is None or value == "":
        return None, None, "unknown"
    if isinstance(value, dt.datetime):
        value = value.date()
    if isinstance(value, dt.date):
        return value.isoformat(), None, "day"
    if not isinstance(value, str):
        raise ValueError("日期必须是文本")
    raw = value.strip()
    if raw.lower() in MISSING:
        return None, raw, "unknown"
    if raw in {"今天", "昨天", "前天", "明天"} and reference_date:
        ref = dt.date.fromisoformat(reference_date)
        offset = {"今天": 0, "昨天": -1, "前天": -2, "明天": 1}[raw]
        return (ref + dt.timedelta(days=offset)).isoformat(), raw, "relative"
    match = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})[日号]?", raw)
    if match:
        return dt.date(*map(int, match.groups())).isoformat(), raw, "day"
    partial = re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]?", raw)
    if partial and year:
        return dt.date(year, *map(int, partial.groups())).isoformat(), raw, "day"
    if partial:
        # 校验月日，但不用当前年填补未知年份。
        dt.date(2000, *map(int, partial.groups()))
        return None, raw, "partial"
    if re.search(r"农历|阴历|正月|腊月|冬月|初|廿", raw):
        lunar = re.sub(r"农历|阴历", "", raw)
        match = re.fullmatch(r"(?:(\d{4})年)?([正一二三四五六七八九十冬腊\d]{1,2})月([初廿一二三四五六七八九十\d]+)[日号]?", lunar)
        if match and (match[1] or year):
            def chinese_number(text):
                text = text.removeprefix("初")
                digits = {character: index for index, character in enumerate("一二三四五六七八九", 1)}
                if text.isdigit():
                    return int(text)
                if text in {"正", "冬", "腊"}:
                    return {"正": 1, "冬": 11, "腊": 12}[text]
                if text.startswith("廿"):
                    return 20 + digits.get(text[1:], 0)
                if "十" in text:
                    tens, ones = text.split("十", 1)
                    return digits.get(tens, 1) * 10 + digits.get(ones, 0)
                return digits.get(text)
            try:
                from zhdate import ZhDate
            except ImportError:
                return None, raw, "lunar"
            converted = ZhDate(int(match[1] or year), chinese_number(match[2]), chinese_number(match[3])).to_datetime().date()
            return converted.isoformat(), raw, "lunar"
        return None, raw, "lunar"
    # 精度不足或自然语言时间保留原述，提取层可显式提供核实后的日期。
    precision = "relative" if re.search(r"今天|昨天|前天|上周|本周|去年|今年|后", raw) else "range" if re.search(r"至|到|~|～|旬", raw) else "month"
    return None, raw, precision



def season_year(value: Any) -> int | None:
    text = str(value or "").strip()
    match = re.fullmatch(r"(\d{4})(?:年|年度)?", text)
    if match:
        return int(match[1])
    match = re.fullmatch(r"(\d{4})\s*[-/]\s*(\d{4})(?:年|年度)?", text)
    if match and int(match[2]) == int(match[1]) + 1:
        return int(match[2])
    return None


def normalize_length_to_cm(value: Any) -> float | None:
    if isinstance(value, (int, float)) or value is None:
        return nonnegative(value)
    match = re.fullmatch(rf"\s*({_NUMBER})\s*(厘米|公分|cm|毫米|mm|米|m|寸|尺)?\s*", str(value))
    if not match:
        raise ValueError("长度需要确定数值与可识别单位")
    return nonnegative(match[1]) * {None: 1, "厘米": 1, "公分": 1, "cm": 1, "毫米": .1,
                                  "mm": .1, "米": 100, "m": 100, "寸": 10 / 3, "尺": 100 / 3}[match[2]]
