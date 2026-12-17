# -*- coding: utf-8 -*-
"""区域土壤属性查询（零第三方依赖；江浙沪皖地名内置离线坐标表，毫秒级解析）。
用法: python tools/geo_soil.py --lon 118.78 --lat 32.05 | --name 盐城大丰
"""
import argparse
from contextlib import contextmanager
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
import threading
import time

try:
    import fcntl
except ImportError:
    fcntl = None

if __package__:
    from ._common import atomic_json, finite_number, http_json, query_url, reference_data, validate_coordinates as _validate_coordinates
else:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from _common import atomic_json, finite_number, http_json, query_url, reference_data, validate_coordinates as _validate_coordinates

SG_URL = "https://rest.isric.org/soilgrids/v2.0/properties/query"
OM_URL = "https://api.open-meteo.com/v1/forecast"
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
CACHE_PATH = os.fspath(Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
                       / "jjkingcode" / "agri_structed" / "cache_geo_soil.json")
LOCAL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "districts_local.json")
CACHE_TTL = 30 * 86400
_CACHE_THREAD_LOCK = threading.RLock()

SOIL_DEPTH_BOUNDS = (
    ("0-5cm", 0, 5),
    ("5-15cm", 5, 15),
    ("15-30cm", 15, 30),
    ("30-60cm", 30, 60),
    ("60-100cm", 60, 100),
)
SOIL_PROFILE_PROPS = (
    "clay", "sand", "silt", "soc", "phh2o", "bdod",
    "nitrogen", "cec", "wv0010", "wv0033", "wv1500",
)


def _soilgrids_url() -> str:
    return os.environ.get("JJKINGCODE_AGRI_SOILGRIDS_URL") or SG_URL


def http_get(url, params, timeout=20):
    """通用 HTTP GET 请求，自动解析 JSON。"""
    return http_json(url, params, timeout=timeout, retries=1, user_agent="AgriSoilTool/2.0")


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
    base_url = _soilgrids_url()
    for dlon, dlat in offsets:
        try:
            data = http_get(base_url, {
                "lon": lon + dlon, "lat": lat + dlat,
                "property": ["clay", "sand", "soc", "phh2o", "bdod"],
                "depth": ["0-5cm"], "value": ["mean"],
            }, timeout=20)
        except (RuntimeError, ValueError, OSError):
            if (dlon, dlat) == (0.0, 0.0):
                raise
            continue

        properties = data.get("properties") if isinstance(data, dict) else None
        layers = properties.get("layers") if isinstance(properties, dict) else None
        if not isinstance(layers, list):
            raise ValueError("SoilGrids响应缺少属性层")
        vals = {}
        for layer in layers:
            if not isinstance(layer, dict):
                raise ValueError("SoilGrids属性层格式无效")
            depths = layer.get("depths") or []
            if not depths:
                continue
            if not isinstance(depths, list) or not isinstance(depths[0], dict):
                raise ValueError("SoilGrids深度格式无效")
            if depths[0].get("label") != "0-5cm":
                continue
            values = depths[0].get("values") or {}
            if not isinstance(values, dict):
                raise ValueError("SoilGrids属性值格式无效")
            value = values.get("mean")
            if value is not None:
                value = finite_number(value)
                if value < 0:
                    raise ValueError("SoilGrids属性出现负值或无效掩膜值")
                vals[layer["name"]] = value
        if not vals:
            continue
        if any(name in vals and vals[name] > limit for name, limit in (("phh2o", 140), ("sand", 1000), ("clay", 1000))):
            raise ValueError("SoilGrids的pH或质地百分比超出有效范围")

        sand = vals.get("sand", 0) / 10.0
        clay = vals.get("clay", 0) / 10.0
        return {
            "soil_texture": get_soil_texture(sand, clay) if "sand" in vals and "clay" in vals else None,
            "soil_organic_matter": round(vals["soc"] / 10.0 * 1.724, 1) if "soc" in vals else None,
            "soil_ph": round(vals["phh2o"] / 10.0, 1) if "phh2o" in vals else None,
            "soil_bulk_density": round(vals["bdod"] / 100.0, 2) if "bdod" in vals else None,
            "raw_values": vals, "depth": "0-5cm",
            "sample_coordinates": {"lon": lon + dlon, "lat": lat + dlat},
            "offset": {"dlon": dlon, "dlat": dlat} if (dlon or dlat) else None
        }
    return None


def query_soil_profile(lon, lat):
    """查询 SoilGrids v2.0 多层（0–100cm 共 5 层）标准 SI 物理/水力/化学剖面。"""
    lon, lat = _validate_coordinates(lon, lat)
    base_url = _soilgrids_url()
    depth_labels = [label for label, _, _ in SOIL_DEPTH_BOUNDS]
    offsets = [(0.0, 0.0), (0.05, 0.05), (-0.05, -0.05)]

    for dlon, dlat in offsets:
        params = {
            "lon": round(lon + dlon, 6),
            "lat": round(lat + dlat, 6),
            "property": list(SOIL_PROFILE_PROPS),
            "depth": depth_labels,
            "value": ["mean"],
        }
        try:
            data = http_get(base_url, params, timeout=25)
        except (RuntimeError, ValueError, OSError):
            if (dlon, dlat) == (0.0, 0.0):
                raise
            continue

        properties = data.get("properties") if isinstance(data, dict) else None
        layers = properties.get("layers") if isinstance(properties, dict) else None
        if not isinstance(layers, list):
            raise ValueError("SoilGrids响应缺少属性层")

        by_depth: dict[str, dict[str, float]] = {label: {} for label in depth_labels}
        for layer in layers:
            if not isinstance(layer, dict) or not isinstance(layer.get("name"), str):
                raise ValueError("SoilGrids属性层格式无效")
            pname = layer["name"]
            depths = layer.get("depths") or []
            if not isinstance(depths, list):
                raise ValueError("SoilGrids深度格式无效")
            for dp in depths:
                if not isinstance(dp, dict):
                    raise ValueError("SoilGrids深度项格式无效")
                dlabel = dp.get("label")
                if dlabel not in by_depth:
                    continue
                values = dp.get("values") or {}
                if not isinstance(values, dict):
                    raise ValueError("SoilGrids属性值格式无效")
                val = values.get("mean")
                if val is not None:
                    num = finite_number(val)
                    if num < 0:
                        raise ValueError(f"SoilGrids属性出现负值：{pname}@{dlabel}={num}")
                    by_depth[dlabel][pname] = num

        if not any(by_depth.values()):
            continue

        converted_layers = []
        for label, top_cm, bottom_cm in SOIL_DEPTH_BOUNDS:
            vals = by_depth[label]
            if not vals:
                continue
            for pname, limit in (("phh2o", 140), ("sand", 1000), ("silt", 1000), ("clay", 1000),
                                 ("wv0010", 1000), ("wv0033", 1000), ("wv1500", 1000)):
                if pname in vals and vals[pname] > limit:
                    raise ValueError(f"SoilGrids数值越界：{pname}@{label}={vals[pname]}")

            sand_pct = round(vals["sand"] / 10.0, 1) if "sand" in vals else None
            silt_pct = round(vals["silt"] / 10.0, 1) if "silt" in vals else None
            clay_pct = round(vals["clay"] / 10.0, 1) if "clay" in vals else None
            soc_g_kg = round(vals["soc"] / 10.0, 2) if "soc" in vals else None
            om_g_kg = round(soc_g_kg * 1.724, 2) if soc_g_kg is not None else None
            converted_layers.append({
                "depth_top_cm": top_cm,
                "depth_bottom_cm": bottom_cm,
                "depth_label": label,
                "texture_cn": get_soil_texture(sand_pct, clay_pct) if (sand_pct is not None and clay_pct is not None) else None,
                "sand_pct": sand_pct,
                "silt_pct": silt_pct,
                "clay_pct": clay_pct,
                "bd_g_cm3": round(vals["bdod"] / 100.0, 3) if "bdod" in vals else None,
                "soc_g_kg": soc_g_kg,
                "om_g_kg": om_g_kg,
                "ph": round(vals["phh2o"] / 10.0, 2) if "phh2o" in vals else None,
                "total_n_g_kg": round(vals["nitrogen"] / 100.0, 3) if "nitrogen" in vals else None,
                "cec_cmol_kg": round(vals["cec"] / 10.0, 2) if "cec" in vals else None,
                "wv0010_m3_m3": round(vals["wv0010"] * 0.001, 4) if "wv0010" in vals else None,
                "wv0033_m3_m3": round(vals["wv0033"] * 0.001, 4) if "wv0033" in vals else None,
                "wv1500_m3_m3": round(vals["wv1500"] * 0.001, 4) if "wv1500" in vals else None,
                "raw_values": vals,
            })

        if converted_layers:
            return {
                "layers": converted_layers,
                "sample_coordinates": {"lon": round(lon + dlon, 6), "lat": round(lat + dlat, 6)},
                "offset": {"dlon": dlon, "dlat": dlat} if (dlon or dlat) else None,
                "request_url": query_url(base_url, params),
                "provider": "soilgrids_v2",
            }
    return None


def query_moisture(lon, lat):
    """当前0–7cm模型墒情参考，不是地块传感器实测。"""
    data = http_get(OM_URL, {"latitude": lat, "longitude": lon, "current": "soil_moisture_0_to_7cm", "timezone": "UTC"}, timeout=8)
    current = data.get("current") or {}
    value = finite_number(current.get("soil_moisture_0_to_7cm"))
    if not 0 <= value <= 1 or not isinstance(current.get("time"), str):
        raise ValueError("墒情缺少有效体积分数或提供方时间")
    dt.datetime.fromisoformat(current["time"])
    return {"value_pct": round(value * 100, 1), "time": current["time"], "timezone": data.get("timezone", "UTC"),
            "depth": "0-7cm", "source": "open_meteo", "url": OM_URL, "kind": "model_reference"}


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


@contextmanager
def _cache_lock(exclusive: bool = False):
    """Serialize cache reads/writes across threads and processes (POSIX flock)."""
    lock_path = f"{CACHE_PATH}.lock"
    with _CACHE_THREAD_LOCK:
        if fcntl is None:
            yield
            return
        if not exclusive and not os.path.exists(CACHE_PATH) and not os.path.exists(lock_path):
            yield
            return
        parent = os.path.dirname(os.path.abspath(CACHE_PATH))
        if exclusive:
            os.makedirs(parent, exist_ok=True)
            stream = open(lock_path, "a+b")
        else:
            try:
                stream = open(lock_path, "a+b")
            except OSError:
                try:
                    stream = open(lock_path, "rb")
                except OSError:
                    yield
                    return
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


def _read_cache():
    if os.path.exists(CACHE_PATH):
        try:
            with open(CACHE_PATH, encoding="utf-8") as stream:
                loaded = json.load(stream)
            if isinstance(loaded, dict):
                return loaded
        except (OSError, ValueError):
            return {}
    return {}


def manage_cache(key, data=None):
    """读取或原子更新可丢弃的土壤属性缓存。"""
    if data is None:
        with _cache_lock(exclusive=False):
            cache = _read_cache()
        item = cache.get(key)
        if not isinstance(item, dict):
            return None
        try:
            age = time.time() - finite_number(item.get("ts"))
            soil = item.get("data")
            if not 0 <= age < CACHE_TTL or not isinstance(soil, dict):
                return None
            json.dumps(soil, allow_nan=False)
            for name in ("soil_organic_matter", "soil_ph", "soil_bulk_density"):
                if soil.get(name) is not None and finite_number(soil[name]) < 0:
                    return None
            if soil.get("soil_ph") is not None and soil["soil_ph"] > 14:
                return None
            if soil.get("soil_texture") is not None and not isinstance(soil["soil_texture"], str):
                return None
            return soil
        except (TypeError, ValueError):
            return None

    with _cache_lock(exclusive=True):
        cache = _read_cache()
        cache[key] = {"ts": time.time(), "data": data}
        atomic_json(CACHE_PATH, cache)
    return data


def get_soil_snapshot(lon, lat, *, use_cache=True, include_moisture=True):
    """独立获取土壤属性与墒情，返回可核对的参考载荷。"""
    lon, lat = _validate_coordinates(lon, lat)
    cache_key = f"soil:v2:{round(lon, 3)},{round(lat, 3)}"
    soil = manage_cache(cache_key) if use_cache else None
    cache_hit = isinstance(soil, dict)
    warnings = []
    if not cache_hit:
        try:
            soil = query_soilgrids(lon, lat)
        except (RuntimeError, ValueError, TypeError, KeyError) as exc:
            soil = None
            warnings.append(f"SoilGrids查询失败：{exc}")
        if soil and use_cache:
            try:
                manage_cache(cache_key, soil)
            except OSError:
                warnings.append("土壤缓存不可写，本次使用真实查询结果")
    soil = soil or {}
    moisture = None
    if include_moisture:
        try:
            moisture = query_moisture(lon, lat)
        except (RuntimeError, ValueError, TypeError, KeyError) as exc:
            warnings.append(f"Open-Meteo墒情查询失败：{exc}")
    mapping = {"soil_texture": "texture", "soil_organic_matter": "organic_matter_g_per_kg",
               "soil_ph": "ph", "soil_bulk_density": "bulk_density_g_per_cm3"}
    soil_info = {target: soil[name] for name, target in mapping.items() if soil.get(name) is not None}
    if soil_info:
        soil_info["data_source"] = "SoilGrids区域格点参考（0-5cm，非地块实测）"
        if soil.get("offset"):
            soil_info["data_source"] += f"；邻格偏移{soil['offset']}"
    else:
        warnings.append("该采样区域没有可用的SoilGrids属性，未填充土质或理化数值")
    result = {
        "found": bool(soil_info or moisture), "soil_found": bool(soil_info), "moisture_found": moisture is not None,
        "partial": not soil_info or include_moisture and moisture is None,
        "lon": round(lon, 5), "lat": round(lat, 5), "source": "soilgrids" if soil_info else "open_meteo" if moisture else None,
        **{name: soil.get(name) for name in mapping},
        "soil_moisture_pct": moisture["value_pct"] if moisture else None,
        "moisture": moisture, "cache": cache_hit, "warnings": warnings,
        "queried_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "soil_reference": {"url": SG_URL, "depth": "0-5cm", "raw_values": soil.get("raw_values"),
                           "sample_coordinates": soil.get("sample_coordinates"),
                           "organic_matter_method": "SOC(g/kg) × 1.724，估算有机质"},
    }
    if soil.get("offset"):
        result["offset_probe"] = soil["offset"]
    if result["found"]:
        extensions = {
            "sampling_location": {
                "lon": round(lon, 6),
                "lat": round(lat, 6),
                "crs": "EPSG:4326",
                "source": "geo_soil",
            }
        }
        if soil_info:
            extensions["soil_info"] = soil_info
        result["data"] = reference_data(extensions, result, "geo_soil")
    else:
        result["reason"] = "土壤属性和墒情均不可用；" + "；".join(warnings)
    return result


def main():
    parser = argparse.ArgumentParser(description="区域土壤属性查询")
    parser.add_argument("--lon", type=float)
    parser.add_argument("--lat", type=float)
    parser.add_argument("--name", help="地名（如 盐城大丰）")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--clear-cache", action="store_true")
    parser.add_argument("--skip-moisture", action="store_true")
    args = parser.parse_args()
    try:
        if args.clear_cache:
            if os.path.exists(CACHE_PATH) or os.path.exists(f"{CACHE_PATH}.lock"):
                with _cache_lock(exclusive=True):
                    if os.path.exists(CACHE_PATH):
                        os.remove(CACHE_PATH)
            print(json.dumps({"cleared": True}, ensure_ascii=False))
            return
        lon, lat = args.lon, args.lat
        out = {}
        if (lon is None) != (lat is None):
            raise ValueError("经纬度必须成对提供")
        if lon is None:
            if not args.name:
                raise ValueError("缺少经纬度或可解析的行政地名")
            geo = geocode(args.name)
            if not geo:
                raise ValueError(f"地名“{args.name}”无法解析，请提供明确坐标")
            lon, lat = geo["lon"], geo["lat"]
            out["geocode"] = geo
        out.update(get_soil_snapshot(lon, lat, use_cache=not args.no_cache, include_moisture=not args.skip_moisture))
        if out.get("data") and "geocode" in out:
            extensions = out["data"]["record"]["extensions"]
            if extensions.get("soil_info"):
                extensions["soil_info"]["data_source"] += "；行政区域中心参考"
            out["data"] = reference_data(extensions, {key: value for key, value in out.items() if key != "data"}, "geo_soil")
        print(json.dumps(out, ensure_ascii=False, allow_nan=False))
        if not out["found"]:
            raise SystemExit(1)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"found": False, "reason": str(exc)}, ensure_ascii=False))
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
