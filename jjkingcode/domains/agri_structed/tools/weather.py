# -*- coding: utf-8 -*-
"""历史格点天气纯查询参考（模型无关 SI 物理量，无本地档案写操作）。"""
import argparse
import datetime as dt
import json
import math
import os
from pathlib import Path
import sys

if __package__:
    from ._common import finite_number, http_json, query_url, validate_coordinates as _validate_coordinates
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _common import finite_number, http_json, query_url, validate_coordinates as _validate_coordinates


ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
TIMEOUT = 25
RETRIES = 1
USER_AGENT = "agri-structure-note-skill/2.0"

_DAILY_PARAMS = (
    "temperature_2m_max",
    "temperature_2m_min",
    "temperature_2m_mean",
    "precipitation_sum",
    "shortwave_radiation_sum",
    "sunshine_duration",
    "wind_speed_10m_max",
    "wind_speed_10m_mean",
    "relative_humidity_2m_mean",
    "dew_point_2m_mean",
    "et0_fao_evapotranspiration",
)


def _archive_url() -> str:
    return os.environ.get("JJKINGCODE_AGRI_WEATHER_URL") or ARCHIVE_URL


def http_get_json(url, params):
    return http_json(url, params, timeout=TIMEOUT, retries=RETRIES, user_agent=USER_AGENT)


def _opt_finite(value):
    if value is None:
        return None
    return finite_number(value)


def _opt_nonneg(value, name: str):
    if value is None:
        return None
    num = finite_number(value)
    if num < 0:
        raise ValueError(f"{name}不能为负数")
    return num


def _compute_vap_hpa(dew_point_c, rh_mean_pct, tmean_c):
    if dew_point_c is not None:
        return round(6.1078 * math.exp(17.27 * dew_point_c / (dew_point_c + 237.3)), 2)
    if rh_mean_pct is not None and tmean_c is not None:
        es = 6.1078 * math.exp(17.27 * tmean_c / (tmean_c + 237.3))
        return round(es * (rh_mean_pct / 100.0), 2)
    return None


def _validate_daily(rows, start, end):
    if not isinstance(rows, list) or not rows or start > end:
        raise ValueError("历史天气为空或日期区间无效")
    expected = [(start + dt.timedelta(days=index)).isoformat() for index in range((end - start).days + 1)]
    dates = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("date"), str):
            raise ValueError("逐日天气缺少日期")
        day = dt.date.fromisoformat(row["date"])
        if day.isoformat() != row["date"] or day > dt.date.today():
            raise ValueError("逐日天气日期格式无效或位于未来")
        if row.get("kind") not in (None, "observed", "historical_reference"):
            raise ValueError("历史气象包含不支持的类型")
        tmax = finite_number(row.get("tmax_c"))
        tmin = finite_number(row.get("tmin_c"))
        precip = finite_number(row.get("precip_mm"))
        if tmax < tmin or precip < 0:
            raise ValueError("最高温低于最低温，或降水为负数")
        dates.append(row["date"])
    if dates != expected:
        raise ValueError("天气日期存在缺日、重复、乱序或范围不一致")


def fetch_daily(lon, lat, start, end, *, allow_trailing_nulls: bool = False):
    lon, lat = _validate_coordinates(lon, lat)
    if start > end or end > dt.date.today():
        raise ValueError("历史天气日期区间无效或包含未来日期")
    base_url = _archive_url()
    params = {
        "latitude": lat,
        "longitude": lon,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": ",".join(_DAILY_PARAMS),
        "timezone": "Asia/Shanghai",
        "temperature_unit": "celsius",
        "precipitation_unit": "mm",
        "wind_speed_unit": "ms",
    }
    data = http_get_json(base_url, params)
    daily = data.get("daily") if isinstance(data, dict) else None
    if not isinstance(daily, dict):
        raise ValueError("天气接口响应缺少daily数据")
    times = daily.get("time")
    if not isinstance(times, list) or not times:
        raise ValueError("逐日天气时间序列为空")
    n = len(times)
    for req_col in ("temperature_2m_max", "temperature_2m_min", "precipitation_sum"):
        if not isinstance(daily.get(req_col), list) or len(daily[req_col]) != n:
            raise ValueError(f"逐日天气字段缺失或长度不一致：{req_col}")

    units = data.get("daily_units") or {}
    for key, expected in (("temperature_2m_max", "°C"), ("temperature_2m_min", "°C"), ("precipitation_sum", "mm")):
        if key in units and units[key] != expected:
            raise ValueError(f"天气接口返回非预期单位：{key}={units[key]}")

    def col(name):
        arr = daily.get(name)
        if arr is None:
            return [None] * n
        if not isinstance(arr, list) or len(arr) != n:
            raise ValueError(f"逐日天气扩展字段长度不一致：{name}")
        return arr

    tmax_arr = col("temperature_2m_max")
    tmin_arr = col("temperature_2m_min")
    tmean_arr = col("temperature_2m_mean")
    precip_arr = col("precipitation_sum")
    srad_arr = col("shortwave_radiation_sum")
    sun_arr = col("sunshine_duration")
    wmax_arr = col("wind_speed_10m_max")
    wmean_arr = col("wind_speed_10m_mean")
    rh_arr = col("relative_humidity_2m_mean")
    td_arr = col("dew_point_2m_mean")
    et0_arr = col("et0_fao_evapotranspiration")

    effective_len = n
    if allow_trailing_nulls:
        while effective_len > 0 and (
            tmax_arr[effective_len - 1] is None or tmin_arr[effective_len - 1] is None or precip_arr[effective_len - 1] is None
        ):
            effective_len -= 1

    elev_raw = data.get("elevation")
    elevation_m = _opt_finite(elev_raw) if elev_raw is not None else None

    reference = {
        "kind": "historical_grid_reference",
        "provider": "open_meteo_archive",
        "request_url": query_url(base_url, params),
        "requested_coordinates": {"lon": lon, "lat": lat},
        "grid_coordinates": {"lon": data.get("longitude"), "lat": data.get("latitude")},
        "elevation_m": elevation_m,
        "timezone": data.get("timezone", "Asia/Shanghai"),
        "units": units,
        "queried_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }

    if effective_len == 0:
        return {"daily": [], "covered_until": None, "reference": reference}

    rows = []
    for idx in range(effective_len):
        tmax = finite_number(tmax_arr[idx])
        tmin = finite_number(tmin_arr[idx])
        tmean = _opt_finite(tmean_arr[idx])
        if tmean is None:
            tmean = round((tmax + tmin) / 2.0, 2)
        precip = _opt_nonneg(precip_arr[idx], "降水")
        srad = _opt_nonneg(srad_arr[idx], "太阳辐射")
        sun_s = _opt_nonneg(sun_arr[idx], "日照时数")
        sunshine_hours = round(sun_s / 3600.0, 2) if sun_s is not None else None
        if sunshine_hours is not None and sunshine_hours > 24.5:
            raise ValueError("日照时数超出单日上限")
        wmean = _opt_nonneg(wmean_arr[idx], "平均风速")
        wmax = _opt_nonneg(wmax_arr[idx], "最大风速")
        rh = _opt_finite(rh_arr[idx])
        if rh is not None and not 0 <= rh <= 100:
            raise ValueError("相对湿度超出[0,100]")
        td = _opt_finite(td_arr[idx])
        vap = _compute_vap_hpa(td, rh, tmean)
        et0 = _opt_nonneg(et0_arr[idx], "参考蒸散量")
        rows.append({
            "date": times[idx],
            "tmax_c": tmax,
            "tmin_c": tmin,
            "tmean_c": tmean,
            "precip_mm": precip,
            "srad_mj": srad,
            "sunshine_hours": sunshine_hours,
            "wind_10m_ms": wmean,
            "wind_10m_max_ms": wmax,
            "rh_mean_pct": rh,
            "dew_point_c": td,
            "vap_hpa": vap,
            "et0_mm": et0,
            "kind": "historical_reference",
        })

    actual_end = dt.date.fromisoformat(rows[-1]["date"])
    _validate_daily(rows, start, actual_end)
    return {"daily": rows, "covered_until": rows[-1]["date"], "reference": reference}


def do_day(lon, lat, day):
    try:
        series = fetch_daily(lon, lat, day, day)
        return {"found": True, **series["daily"][0], "reference": series["reference"], "network_fetched": True}
    except (RuntimeError, ValueError, TypeError, KeyError) as exc:
        return {"found": False, "date": day.isoformat(), "reason": f"历史天气查询失败：{exc}"}


def do_range(lon, lat, from_date, to_date):
    try:
        series = fetch_daily(lon, lat, from_date, to_date, allow_trailing_nulls=True)
        return {
            "found": bool(series["daily"]),
            "daily": series["daily"],
            "covered_until": series["covered_until"],
            "reference": series["reference"],
            "network_fetched": True,
        }
    except (RuntimeError, ValueError, TypeError, KeyError) as exc:
        return {"found": False, "reason": f"历史天气查询失败：{exc}"}


def main():
    parser = argparse.ArgumentParser(description="历史格点天气纯查询参考（不写本地档案）")
    commands = parser.add_subparsers(dest="cmd", required=True)

    day_cmd = commands.add_parser("day")
    day_cmd.add_argument("--lon", type=float, required=True)
    day_cmd.add_argument("--lat", type=float, required=True)
    day_cmd.add_argument("--date", required=True)

    range_cmd = commands.add_parser("range")
    range_cmd.add_argument("--lon", type=float, required=True)
    range_cmd.add_argument("--lat", type=float, required=True)
    range_cmd.add_argument("--from", dest="from_date", required=True)
    range_cmd.add_argument("--to", dest="to_date", required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "day":
            result = do_day(args.lon, args.lat, dt.date.fromisoformat(args.date))
        else:
            result = do_range(
                args.lon, args.lat,
                dt.date.fromisoformat(args.from_date),
                dt.date.fromisoformat(args.to_date),
            )
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        if not result["found"]:
            raise SystemExit(1)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"found": False, "reason": str(exc)}, ensure_ascii=False))
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
