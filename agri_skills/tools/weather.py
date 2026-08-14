# -*- coding: utf-8 -*-
"""天气实况档案（只存 observed，不存预报）。
用法:
  python tools/weather.py update --ref .. --lon .. --lat .. --from 2026-05-20 [--to 2026-08-14]
  python tools/weather.py finalize --ref .. --lon .. --lat .. --to 2026-10-28
  python tools/weather.py day --lon .. --lat .. --date 2026-06-15
"""
import argparse
import datetime as dt
import json
import os
import time
import urllib.parse
import urllib.request

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
TIMEOUT = 25
RETRIES = 1
USER_AGENT = "agri-structure-note-skill/1.0"


def http_get_json(url, params):
    query = urllib.parse.urlencode(params, doseq=True)
    full_url = f"{url}?{query}" if query else url
    last_err = None
    for attempt in range(RETRIES + 1):
        try:
            req = urllib.request.Request(full_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"请求失败 ({full_url[:80]}...): {last_err}")


def fetch_daily(lon, lat, start, end):
    """拉取指定日期区间的实况天气，用 zip 优雅解析等长列表。"""
    data = http_get_json(ARCHIVE_URL, {
        "latitude": lat, "longitude": lon,
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
        "timezone": "Asia/Shanghai",
    })
    daily = data.get("daily", {})
    times = daily.get("time") or []
    tmaxs = daily.get("temperature_2m_max") or [None] * len(times)
    tmins = daily.get("temperature_2m_min") or [None] * len(times)
    precips = daily.get("precipitation_sum") or [None] * len(times)

    return [
        {"date": d, "tmax": mx, "tmin": mn, "precip": pr, "kind": "observed"}
        for d, mx, mn, pr in zip(times, tmaxs, tmins, precips)
    ]


def load_ref(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_ref(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def do_update(ref, lon, lat, from_date, to_date, finalize):
    obj = load_ref(ref)
    today = dt.date.today()
    to = to_date or today

    if from_date and from_date > to:
        raise ValueError(f"--from（{from_date}）不能晚于 --to（{to}）。")

    if finalize and obj is None:
        raise ValueError(f"天气档案不存在（{ref}）：请先运行 update --from <播种日> 建档。")

    if obj is None:
        if not from_date:
            raise ValueError(f"首次建立天气档案（{ref}）必须提供 --from <播种日期>。")
        start = from_date
        obj = {
            "crop": None, "field": None, "lon": lon, "lat": lat,
            "window": {"from": start.isoformat(), "to": None},
            "source": "open_meteo_archive", "status": "ongoing",
            "covered_until": None,
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "daily": [],
        }
    else:
        # 已有档案：优先从 covered_until 之后续补，否则从 window.from 开始
        cov = obj.get("covered_until")
        win_from = (obj.get("window") or {}).get("from")
        if cov:
            start = dt.date.fromisoformat(cov) + dt.timedelta(days=1)
        elif win_from:
            start = dt.date.fromisoformat(win_from)
        else:
            start = from_date or today

    appended = 0
    if start <= to:
        rows = fetch_daily(lon, lat, start, to)
        if rows:
            # 建立日期索引字典，支持脏数据/None 值的覆盖修正
            daily_dict = {r["date"]: r for r in obj["daily"]}
            for r in rows:
                daily_dict[r["date"]] = r
            obj["daily"] = sorted(daily_dict.values(), key=lambda x: x["date"])
            appended = len(rows)
            obj["covered_until"] = rows[-1]["date"]

    obj["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    if finalize:
        obj["window"]["to"] = to.isoformat()
        cov = obj.get("covered_until")
        obj["status"] = "complete" if (cov and dt.date.fromisoformat(cov) >= to) else "ongoing"

    save_ref(ref, obj)
    print(json.dumps({
        "found": True,
        "ref": ref,
        "status": obj["status"],
        "covered_until": obj.get("covered_until"),
        "appended": appended,
        "daily_total": len(obj["daily"]),
    }, ensure_ascii=False))


def do_day(lon, lat, d):
    try:
        rows = fetch_daily(lon, lat, d, d)
        if not rows:
            raise ValueError("无该日实况记录")
        print(json.dumps({"found": True, **rows[0]}, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"found": False, "date": d.isoformat(), "reason": f"实况查询失败: {e}"}, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser(description="天气实况档案管理（只存实况）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_up = sub.add_parser("update")
    p_up.add_argument("--ref", required=True)
    p_up.add_argument("--lon", type=float, required=True)
    p_up.add_argument("--lat", type=float, required=True)
    p_up.add_argument("--from", dest="from_date")
    p_up.add_argument("--to", dest="to_date")

    p_fin = sub.add_parser("finalize")
    p_fin.add_argument("--ref", required=True)
    p_fin.add_argument("--lon", type=float, required=True)
    p_fin.add_argument("--lat", type=float, required=True)
    p_fin.add_argument("--to", dest="to_date", required=True)

    p_day = sub.add_parser("day")
    p_day.add_argument("--lon", type=float, required=True)
    p_day.add_argument("--lat", type=float, required=True)
    p_day.add_argument("--date", required=True)

    args = ap.parse_args()

    try:
        if args.cmd == "update":
            do_update(args.ref, args.lon, args.lat,
                      dt.date.fromisoformat(args.from_date) if args.from_date else None,
                      dt.date.fromisoformat(args.to_date) if args.to_date else None,
                      finalize=False)
        elif args.cmd == "finalize":
            do_update(args.ref, args.lon, args.lat, None,
                      dt.date.fromisoformat(args.to_date), finalize=True)
        elif args.cmd == "day":
            do_day(args.lon, args.lat, dt.date.fromisoformat(args.date))
    except Exception as e:
        print(json.dumps({"found": False, "reason": str(e)}, ensure_ascii=False))


if __name__ == "__main__":
    main()