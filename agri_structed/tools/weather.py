# -*- coding: utf-8 -*-
"""天气实况档案：只保存历史实况，不把未来天气或损坏文件当作有效档案。"""
import argparse
import datetime as dt
import json
import math
import os
from pathlib import Path
import tempfile
import time
import urllib.parse
import urllib.request

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
TIMEOUT = 25
RETRIES = 1
USER_AGENT = "agri-structure-note-skill/1.0"


def _validate_coordinates(lon, lat):
    try:
        lon, lat = float(lon), float(lat)
    except (TypeError, ValueError) as exc:
        raise ValueError("经纬度必须是数值。") from exc
    if not math.isfinite(lon) or not math.isfinite(lat) or not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
        raise ValueError(f"经纬度超出有效范围: lon={lon}, lat={lat}。")
    return lon, lat


def http_get_json(url, params):
    query = urllib.parse.urlencode(params, doseq=True)
    full_url = f"{url}?{query}" if query else url
    last_error = None
    for attempt in range(RETRIES + 1):
        try:
            request = urllib.request.Request(full_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last_error = exc
            if attempt < RETRIES:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"请求失败 ({full_url[:80]}...): {last_error}")


def fetch_daily(lon, lat, start, end):
    lon, lat = _validate_coordinates(lon, lat)
    if start > end:
        raise ValueError(f"开始日期 {start} 不能晚于结束日期 {end}。")
    if end > dt.date.today():
        raise ValueError(f"实况档案不能包含未来日期 {end}。")
    data = http_get_json(ARCHIVE_URL, {
        "latitude": lat,
        "longitude": lon,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
        "timezone": "Asia/Shanghai",
    })
    daily = data.get("daily")
    if not isinstance(daily, dict):
        raise ValueError("天气接口响应缺少 daily 数据。")
    columns = {
        "time": daily.get("time") or [],
        "temperature_2m_max": daily.get("temperature_2m_max") or [],
        "temperature_2m_min": daily.get("temperature_2m_min") or [],
        "precipitation_sum": daily.get("precipitation_sum") or [],
    }
    lengths = {key: len(values) for key, values in columns.items()}
    if len(set(lengths.values())) != 1:
        raise ValueError(f"天气接口返回的逐日字段长度不一致: {lengths}。")
    returned_dates = []
    for value in columns["time"]:
        try:
            returned_date = dt.date.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"天气接口返回了无效日期: {value!r}。") from exc
        if not start <= returned_date <= end or returned_date in returned_dates:
            raise ValueError("天气接口返回了范围外或重复的日期。")
        returned_dates.append(returned_date)
    return [
        {"date": day, "tmax": tmax, "tmin": tmin, "precip": precip, "kind": "observed"}
        for day, tmax, tmin, precip in zip(
            columns["time"],
            columns["temperature_2m_max"],
            columns["temperature_2m_min"],
            columns["precipitation_sum"],
        )
    ]


def load_ref(path):
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"天气档案已损坏，已保留原文件: {path}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("daily"), list) or not isinstance(data.get("window"), dict):
        raise ValueError(f"天气档案结构已损坏，已保留原文件: {path}")
    try:
        _validate_coordinates(data.get("lon"), data.get("lat"))
        dt.date.fromisoformat(data["window"]["from"])
        if data["window"].get("to"):
            dt.date.fromisoformat(data["window"]["to"])
        if data.get("covered_until"):
            dt.date.fromisoformat(data["covered_until"])
        seen_dates = set()
        for row in data["daily"]:
            if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                raise ValueError("逐日记录缺少日期")
            row_date = dt.date.fromisoformat(row["date"])
            if row["date"] in seen_dates:
                raise ValueError("逐日记录存在重复日期")
            seen_dates.add(row["date"])
            if row.get("kind") not in (None, "observed"):
                raise ValueError("天气档案包含非实况记录")
            if row_date < dt.date.fromisoformat(data["window"]["from"]):
                raise ValueError("逐日记录早于档案起始日期")
        expected_covered = max(seen_dates) if seen_dates else None
        if data.get("covered_until") != expected_covered:
            raise ValueError("covered_until 与逐日记录不一致")
        if data.get("status") == "complete" and not data["window"].get("to"):
            raise ValueError("已封卷档案缺少结束日期")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"天气档案结构已损坏，已保留原文件: {path}") from exc
    return data


def save_ref(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(obj, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def do_update(ref, lon, lat, from_date, to_date, finalize):
    lon, lat = _validate_coordinates(lon, lat)
    today = dt.date.today()
    to = to_date or today
    if to > today or (from_date is not None and from_date > today):
        raise ValueError("天气实况档案不能查询或保存未来日期。")
    if from_date is not None and from_date > to:
        raise ValueError(f"--from（{from_date}）不能晚于 --to（{to}）。")

    obj = load_ref(ref)
    if finalize and obj is None:
        raise ValueError(f"天气档案不存在（{ref}）：请先运行 update --from <播种日> 建档。")

    if obj is None:
        if from_date is None:
            raise ValueError(f"首次建立天气档案（{ref}）必须提供 --from <播种日期>。")
        start = from_date
        obj = {
            "crop": None,
            "field": None,
            "lon": lon,
            "lat": lat,
            "window": {"from": start.isoformat(), "to": None},
            "source": "open_meteo_archive",
            "status": "ongoing",
            "covered_until": None,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "daily": [],
        }
    else:
        stored_lon, stored_lat = _validate_coordinates(obj.get("lon"), obj.get("lat"))
        if not math.isclose(lon, stored_lon, abs_tol=1e-6) or not math.isclose(lat, stored_lat, abs_tol=1e-6):
            raise ValueError("传入坐标与已有天气档案坐标不一致，拒绝混合不同地块数据。")
        window_from = obj["window"].get("from")
        if window_from and to < dt.date.fromisoformat(window_from):
            raise ValueError("--to 不能早于天气档案的起始日期。")
        if from_date is not None and window_from and from_date.isoformat() != window_from:
            raise ValueError("--from 与已有天气档案的播种日期不一致。")
        if obj.get("status") == "complete" and not finalize:
            raise ValueError("天气档案已经封卷，不能继续追加。")
        covered = obj.get("covered_until")
        if covered:
            start = dt.date.fromisoformat(covered) + dt.timedelta(days=1)
        elif window_from:
            start = dt.date.fromisoformat(window_from)
        else:
            raise ValueError("天气档案缺少 window.from，无法安全续写。")

    appended = 0
    if start <= to:
        rows = fetch_daily(lon, lat, start, to)
        daily_by_date = {
            row["date"]: row for row in obj["daily"]
            if isinstance(row, dict) and isinstance(row.get("date"), str)
        }
        for row in rows:
            daily_by_date[row["date"]] = row
        obj["daily"] = sorted(daily_by_date.values(), key=lambda row: row["date"])
        appended = len(rows)

    if finalize:
        obj["daily"] = [row for row in obj["daily"] if row["date"] <= to.isoformat()]
        obj["window"]["to"] = to.isoformat()
    obj["covered_until"] = obj["daily"][-1]["date"] if obj["daily"] else None
    obj["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    if finalize:
        covered = obj.get("covered_until")
        obj["status"] = "complete" if covered and covered >= to.isoformat() else "ongoing"

    save_ref(ref, obj)
    return {
        "found": True,
        "ref": str(ref),
        "status": obj["status"],
        "covered_until": obj.get("covered_until"),
        "appended": appended,
        "daily_total": len(obj["daily"]),
    }


def do_day(lon, lat, day):
    try:
        rows = fetch_daily(lon, lat, day, day)
        if not rows:
            raise ValueError("无该日实况记录")
        return {"found": True, **rows[0]}
    except Exception as exc:
        return {"found": False, "date": day.isoformat(), "reason": f"实况查询失败: {exc}"}


def main():
    parser = argparse.ArgumentParser(description="天气实况档案管理（只存实况）")
    commands = parser.add_subparsers(dest="cmd", required=True)

    update = commands.add_parser("update")
    update.add_argument("--ref", required=True)
    update.add_argument("--lon", type=float, required=True)
    update.add_argument("--lat", type=float, required=True)
    update.add_argument("--from", dest="from_date")
    update.add_argument("--to", dest="to_date")

    finalize = commands.add_parser("finalize")
    finalize.add_argument("--ref", required=True)
    finalize.add_argument("--lon", type=float, required=True)
    finalize.add_argument("--lat", type=float, required=True)
    finalize.add_argument("--to", dest="to_date", required=True)

    day = commands.add_parser("day")
    day.add_argument("--lon", type=float, required=True)
    day.add_argument("--lat", type=float, required=True)
    day.add_argument("--date", required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "update":
            result = do_update(
                args.ref, args.lon, args.lat,
                dt.date.fromisoformat(args.from_date) if args.from_date else None,
                dt.date.fromisoformat(args.to_date) if args.to_date else None,
                False,
            )
        elif args.cmd == "finalize":
            result = do_update(
                args.ref, args.lon, args.lat, None,
                dt.date.fromisoformat(args.to_date), True,
            )
        else:
            result = do_day(args.lon, args.lat, dt.date.fromisoformat(args.date))
        print(json.dumps(result, ensure_ascii=False))
        if not result.get("found"):
            raise SystemExit(1)
    except Exception as exc:
        print(json.dumps({"found": False, "reason": str(exc)}, ensure_ascii=False))
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
