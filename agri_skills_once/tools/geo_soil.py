# -*- coding: utf-8 -*-
"""区域土壤属性查询（零第三方依赖；江浙沪皖地名内置离线坐标表，毫秒级解析）。
用法: python tools/geo_soil.py --lon 118.78 --lat 32.05 | --name 盐城大丰
"""
import argparse
import json
import os
import re
import time
import urllib.parse
import urllib.request

SG_URL = "https://rest.isric.org/soilgrids/v2.0/properties/query"
OM_URL = "https://api.open-meteo.com/v1/forecast"
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "cache_geo_soil.json")
LOCAL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "districts_local.json")
CACHE_TTL = 30 * 86400


def http_get(url, params, timeout=20):
    """通用 HTTP GET 请求，自动解析 JSON。"""
    query = urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(f"{url}?{query}" if query else url, headers={"User-Agent": "AgriSoilTool/2.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_soil_texture(sand_pct, clay_pct):
    """直接按粘粒/砂粒比例归入农业常用的 5 大类质地。"""
    if clay_pct >= 35:
        return "黏土"
    if clay_pct >= 20 or (sand_pct <= 45 and clay_pct >= 15):
        return "黏壤土"
    if sand_pct >= 70:
        return "砂土"
    if sand_pct >= 45 and clay_pct < 20:
        return "砂壤土"
    return "壤土"


def query_soilgrids(lon, lat):
    """查询 SoilGrids 属性：若遇到掩膜空数据自动探测邻近网格；遇到网络故障直接跳过不空耗。"""
    offsets = [(0.0, 0.0), (0.05, 0.05), (-0.05, -0.05)]
    for dlon, dlat in offsets:
        try:
            data = http_get(SG_URL, {
                "lon": lon + dlon, "lat": lat + dlat,
                "property": ["clay", "sand", "soc", "phh2o", "bdod"],
                "depth": ["0-5cm"], "value": ["mean"],
            }, timeout=20)
        except Exception:
            # 网络故障/超时：不再盲目发起后续偏移探测
            if (dlon, dlat) == (0.0, 0.0):
                return None
            continue

        # 扁平化提取 layers 数据
        vals = {
            l["name"]: l["depths"][0]["values"]["mean"]
            for l in data.get("properties", {}).get("layers", [])
            if l.get("depths") and l["depths"][0].get("values", {}).get("mean") is not None
        }
        if not vals:
            continue

        sand = vals.get("sand", 0) / 10.0
        clay = vals.get("clay", 0) / 10.0
        return {
            "soil_texture": get_soil_texture(sand, clay) if "sand" in vals and "clay" in vals else None,
            "soil_organic_matter": round(vals["soc"] / 10.0 * 1.724, 1) if "soc" in vals else None,
            "soil_ph": round(vals["phh2o"] / 10.0, 1) if "phh2o" in vals else None,
            "soil_bulk_density": round(vals["bdod"] / 100.0, 2) if "bdod" in vals else None,
            "offset": {"dlon": dlon, "dlat": dlat} if (dlon or dlat) else None
        }
    return None


def query_moisture(lon, lat):
    """查询当前 0-7cm 土壤墒情（体积百分比）。"""
    try:
        data = http_get(OM_URL, {"latitude": lat, "longitude": lon, "current": "soil_moisture_0_to_7cm"}, timeout=8)
        v = (data.get("current") or {}).get("soil_moisture_0_to_7cm")
        return round(v * 100, 1) if isinstance(v, (int, float)) else None
    except Exception:
        return None


# ---------------- 地名解析：内置江浙沪皖省/市/区县离线坐标表 ----------------
_SUFFIX_RE = re.compile(r"(自治县|新区|矿区|林区|省|市|区|县|镇|乡|街道)$")
_PREFIX_STRIP_RE = re.compile(r"^(江苏省|浙江省|上海市|安徽省|江苏|浙江|上海|安徽|jiangsu|zhejiang|shanghai|anhui)")
_CITY_STRIP_RE = re.compile(r"^(市|地区|自治州)")
_LOCAL = None


def _load_local():
    """加载内置坐标表，建索引（常驻内存）。"""
    global _LOCAL
    if _LOCAL is None:
        idx = {"by_name": {}, "by_short": {}, "cities": []}
        try:
            with open(LOCAL_PATH, encoding="utf-8") as f:
                entries = json.load(f).get("entries", [])
            for e in entries:
                idx["by_name"][e["name"]] = e
                for s in e.get("alts", []):
                    idx["by_short"].setdefault(s, []).append(e)
                if e.get("level") == "city":
                    idx["cities"].append(e)
        except Exception:
            pass
        _LOCAL = idx
    return _LOCAL


def _make_hit(e, query):
    return {
        "lon": round(float(e["lon"]), 5),
        "lat": round(float(e["lat"]), 5),
        "name": e["name"],
        "admin1": e.get("province", ""),
        "admin2": e.get("city", ""),
        "level": e.get("level", ""),
        "source": "local",
        "query": query,
    }


def _local_lookup(raw):
    """江浙沪皖本地表查找：全名 → 省份剥离 → 城市+区县组合 → 纯简称。"""
    raw = (raw or "").strip()
    if not raw or not os.path.exists(LOCAL_PATH):
        return None
    idx = _load_local()
    norm = re.sub(r"\s+", "", raw).lower()
    
    # 1. 基础候选：原词 & 剥离省份前缀词
    cands = [norm]
    stripped_prov = _PREFIX_STRIP_RE.sub("", norm)
    if stripped_prov and stripped_prov != norm:
        cands.append(stripped_prov)

    # 2. 全名精确匹配
    for c in cands:
        if c in idx["by_name"]:
            return _make_hit(idx["by_name"][c], raw)

    # 3. 城市前缀 + 区县组合（修复“盐城市大丰区”等中间带“市”的问题）
    for c in cands:
        for city in idx["cities"]:
            for pre in city.get("alts", []):
                if c.startswith(pre) and len(c) > len(pre):
                    rest = _CITY_STRIP_RE.sub("", c[len(pre):])  # 剥离中间的"市"
                    e = idx["by_name"].get(rest)
                    if e and (e.get("city") == city.get("name") or not e.get("city")):
                        return _make_hit(e, raw)
                    clean_rest = _SUFFIX_RE.sub("", rest)
                    for e in idx["by_short"].get(clean_rest, []):
                        if e.get("city") == city.get("name") or not e.get("city"):
                            return _make_hit(e, raw)

    # 4. 去除后缀后查表或唯一简称
    for c in cands:
        clean_c = _SUFFIX_RE.sub("", c)
        if clean_c in idx["by_name"]:
            return _make_hit(idx["by_name"][clean_c], raw)
        es = idx["by_short"].get(clean_c)
        if es and len(es) == 1:
            return _make_hit(es[0], raw)

    # 5. 最长后缀命中
    best = None
    for c in cands:
        clean_c = _SUFFIX_RE.sub("", c)
        for short, es in idx["by_short"].items():
            if len(short) >= 2 and clean_c.endswith(short) and len(es) == 1:
                if best is None or len(short) > best[1]:
                    best = (es[0], len(short))
    return _make_hit(best[0], raw) if best else None


def geocode(name):
    """地名转经纬度：内置表优先，未命中再走 Open-Meteo。"""
    name = (name or "").strip()
    if not name:
        return None
    local = _local_lookup(name)
    if local:
        return local
    
    clean_name = _SUFFIX_RE.sub("", name)
    queries = [name] if name == clean_name else [name, clean_name]
    for q in queries:
        try:
            data = http_get(GEO_URL, {"name": q, "count": 1, "language": "zh", "format": "json"}, timeout=10)
            res = data.get("results") or []
            if res:
                r = res[0]
                return {
                    "lon": r.get("longitude"), "lat": r.get("latitude"),
                    "name": r.get("name"), "admin1": r.get("admin1"), "admin2": r.get("admin2"),
                    "source": "openmeteo", "query": q,
                }
        except Exception:
            continue
    return None


def manage_cache(key, data=None):
    """极简读写缓存。"""
    try:
        c = {}
        if os.path.exists(CACHE_PATH):
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                c = json.load(f)
        if data is None:  # Read
            item = c.get(key)
            return item["data"] if item and time.time() - item.get("ts", 0) < CACHE_TTL else None
        # Write
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        c[key] = {"ts": time.time(), "data": data}
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False)
    except Exception:
        return None


def main():
    parser = argparse.ArgumentParser(description="区域土壤属性查询")
    parser.add_argument("--lon", type=float)
    parser.add_argument("--lat", type=float)
    parser.add_argument("--name", help="地名（如 盐城大丰）")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--clear-cache", action="store_true")
    parser.add_argument("--skip-moisture", action="store_true")
    args = parser.parse_args()

    if args.clear_cache:
        if os.path.exists(CACHE_PATH):
            os.remove(CACHE_PATH)
        print(json.dumps({"cleared": True}, ensure_ascii=False))
        return

    lon, lat = args.lon, args.lat
    out = {"found": False}

    if (lon is None or lat is None) and args.name:
        geo = geocode(args.name)
        if not geo:
            print(json.dumps({"found": False, "reason": f"地名 '{args.name}' 无法解析"}, ensure_ascii=False))
            return
        lon, lat = geo["lon"], geo["lat"]
        out["geocode"] = geo

    if lon is None or lat is None:
        print(json.dumps({"found": False, "reason": "缺少经纬度或有效地名"}, ensure_ascii=False))
        return

    cache_key = f"{round(lon, 3)},{round(lat, 3)}"
    if not args.no_cache:
        cached = manage_cache(cache_key)
        if cached:
            cached.update({"cache": True, "lon": round(lon, 5), "lat": round(lat, 5)})
            print(json.dumps(cached, ensure_ascii=False))
            return

    soil = query_soilgrids(lon, lat)
    moisture = None if args.skip_moisture else query_moisture(lon, lat)

    if soil:
        out.update({
            "found": True,
            "lon": round(lon, 5), "lat": round(lat, 5),
            "source": "soilgrids",
            "soil_texture": soil["soil_texture"],
            "soil_organic_matter": soil["soil_organic_matter"],
            "soil_ph": soil["soil_ph"],
            "soil_bulk_density": soil["soil_bulk_density"],
            "soil_moisture_pct": moisture,
            "cache": False
        })
        if soil.get("offset"):
            out["offset_probe"] = soil["offset"]
        manage_cache(cache_key, out)
    else:
        out.update({"found": False, "reason": "该区域土壤数据为空或接口无响应"})

    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()