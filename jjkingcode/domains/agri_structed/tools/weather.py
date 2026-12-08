# -*- coding: utf-8 -*-
"""历史格点天气参考：验证覆盖后保存，保留来源，不冒充田间实测。"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys

if __package__:
    from ._common import atomic_json, finite_number, http_json, query_url, reference_data, validate_coordinates as _validate_coordinates
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _common import atomic_json, finite_number, http_json, query_url, reference_data, validate_coordinates as _validate_coordinates


ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
TIMEOUT = 25
RETRIES = 1
USER_AGENT = "agri-structure-note-skill/1.0"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def http_get_json(url, params):
    return http_json(url, params, timeout=TIMEOUT, retries=RETRIES, user_agent=USER_AGENT)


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
            raise ValueError("历史档案包含不支持的天气类型")
        tmax, tmin, precip = (finite_number(row.get(name)) for name in ("tmax", "tmin", "precip"))
        if tmax < tmin or precip < 0:
            raise ValueError("最高温低于最低温，或降水为负数")
        dates.append(row["date"])
    if dates != expected:
        raise ValueError("天气日期存在缺日、重复、乱序或范围不一致")


def fetch_daily(lon, lat, start, end):
    lon, lat = _validate_coordinates(lon, lat)
    if start > end or end > dt.date.today():
        raise ValueError("历史天气日期区间无效或包含未来日期")
    params = {"latitude": lat, "longitude": lon, "start_date": start.isoformat(), "end_date": end.isoformat(),
              "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum", "timezone": "Asia/Shanghai",
              "temperature_unit": "celsius", "precipitation_unit": "mm"}
    data = http_get_json(ARCHIVE_URL, params)
    daily = data.get("daily") if isinstance(data, dict) else None
    if not isinstance(daily, dict):
        raise ValueError("天气接口响应缺少daily数据")
    columns = [daily.get(name) for name in ("time", "temperature_2m_max", "temperature_2m_min", "precipitation_sum")]
    if any(not isinstance(column, list) for column in columns) or len({len(column) for column in columns}) != 1:
        raise ValueError("逐日天气字段缺失或长度不一致")
    units = data.get("daily_units") or {}
    for key, expected in (("temperature_2m_max", "°C"), ("temperature_2m_min", "°C"), ("precipitation_sum", "mm")):
        if key in units and units[key] != expected:
            raise ValueError(f"天气接口返回非预期单位：{key}={units[key]}")
    rows = [{"date": day, "tmax": tmax, "tmin": tmin, "precip": precip, "kind": "historical_reference"}
            for day, tmax, tmin, precip in zip(*columns)]
    _validate_daily(rows, start, end)
    return {"daily": rows, "reference": {"kind": "historical_grid_reference", "provider": "open_meteo_archive",
            "request_url": query_url(ARCHIVE_URL, params), "requested_coordinates": {"lon": lon, "lat": lat},
            "grid_coordinates": {"lon": data.get("longitude"), "lat": data.get("latitude")},
            "timezone": data.get("timezone", "Asia/Shanghai"), "units": units,
            "queried_at": dt.datetime.now(dt.timezone.utc).isoformat()}}


def load_ref(path):
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("window"), dict):
            raise ValueError("档案缺少日期窗口")
        _validate_coordinates(data.get("lon"), data.get("lat"))
        start = dt.date.fromisoformat(data["window"]["from"])
        covered = dt.date.fromisoformat(data["covered_until"])
        end = dt.date.fromisoformat(data["window"]["to"]) if data["window"].get("to") else None
        if data.get("status") not in ("ongoing", "complete"):
            raise ValueError("档案状态无效")
        if data["status"] == "complete" and (end is None or end != covered):
            raise ValueError("封卷结束日期与覆盖范围不一致")
        _validate_daily(data.get("daily"), start, covered)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"天气档案已损坏，已保留原文件：{path}（{exc}）") from exc
    return data


def save_ref(path, obj):
    atomic_json(path, obj)


def do_update(ref, lon, lat, from_date, to_date, finalize):
    lon, lat = _validate_coordinates(lon, lat)
    to = to_date or dt.date.today()
    if to > dt.date.today() or from_date is not None and from_date > to:
        raise ValueError("历史天气区间无效或包含未来日期")
    obj = load_ref(ref)
    if finalize and obj is None:
        raise ValueError("天气档案不存在，请先运行update建档")
    if obj is None:
        if from_date is None:
            raise ValueError("首次建立天气档案必须提供--from")
        start = from_date
        obj = {"crop": None, "field": None, "lon": lon, "lat": lat,
               "window": {"from": start.isoformat(), "to": None}, "source": "open_meteo_archive",
               "status": "ongoing", "covered_until": None, "daily": []}
    else:
        stored = _validate_coordinates(obj["lon"], obj["lat"])
        if not all(abs(given - previous) <= 1e-6 for given, previous in zip((lon, lat), stored)):
            raise ValueError("传入坐标与已有天气档案不一致")
        if from_date is not None and from_date.isoformat() != obj["window"]["from"]:
            raise ValueError("--from与已有档案起始日期不一致")
        if to < dt.date.fromisoformat(obj["window"]["from"]):
            raise ValueError("--to早于档案起始日期")
        if obj["status"] == "complete" and not finalize:
            raise ValueError("天气档案已经封卷，不能继续追加")
        start = dt.date.fromisoformat(obj["covered_until"]) + dt.timedelta(days=1)
    appended = 0
    if start <= to:
        series = fetch_daily(lon, lat, start, to)
        obj["daily"].extend(series["daily"])
        obj["reference"] = series["reference"]
        appended = len(series["daily"])
    if finalize:
        obj["daily"] = [row for row in obj["daily"] if row["date"] <= to.isoformat()]
        obj["window"]["to"] = to.isoformat()
    obj["covered_until"] = obj["daily"][-1]["date"] if obj["daily"] else None
    _validate_daily(obj["daily"], dt.date.fromisoformat(obj["window"]["from"]), dt.date.fromisoformat(obj["covered_until"]))
    obj["generated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    if finalize:
        obj["status"] = "complete"
    save_ref(ref, obj)
    result = {"found": True, "ref": str(ref), "status": obj["status"], "covered_until": obj["covered_until"],
              "appended": appended, "daily_total": len(obj["daily"]), "network_fetched": appended > 0,
              "archive_sha256": _sha256_file(Path(ref)),
              "window": obj["window"], "reference": obj.get("reference", {"kind": "legacy_archive_reference", "provider": obj.get("source")})}
    result["data"] = reference_data({"weather_ref": str(Path(ref).resolve())}, result, "weather")
    return result


def do_day(lon, lat, day):
    try:
        series = fetch_daily(lon, lat, day, day)
        result = {"found": True, **series["daily"][0], "reference": series["reference"], "network_fetched": True}
        result["data"] = reference_data({"weather_ref": series["reference"]["request_url"]}, result, "weather")
        return result
    except (RuntimeError, ValueError, TypeError, KeyError) as exc:
        return {"found": False, "date": day.isoformat(), "reason": f"历史天气查询失败：{exc}"}


def main():
    parser = argparse.ArgumentParser(description="历史格点天气参考与档案管理")
    commands = parser.add_subparsers(dest="cmd", required=True)
    for name in ("update", "finalize", "day"):
        command = commands.add_parser(name)
        command.add_argument("--lon", type=float, required=True)
        command.add_argument("--lat", type=float, required=True)
        if name == "day":
            command.add_argument("--date", required=True)
        else:
            command.add_argument("--ref", required=True)
            command.add_argument("--to", required=name == "finalize")
            if name == "update":
                command.add_argument("--from", dest="from_date")
    args = parser.parse_args()
    try:
        if args.cmd == "day":
            result = do_day(args.lon, args.lat, dt.date.fromisoformat(args.date))
        else:
            result = do_update(args.ref, args.lon, args.lat,
                               dt.date.fromisoformat(args.from_date) if args.cmd == "update" and args.from_date else None,
                               dt.date.fromisoformat(args.to) if args.to else None, args.cmd == "finalize")
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        if not result["found"]:
            raise SystemExit(1)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"found": False, "reason": str(exc)}, ensure_ascii=False))
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
