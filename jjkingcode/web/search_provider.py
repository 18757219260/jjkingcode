"""Nominatim-compatible target registered by the administrator, never by a client."""
import json
import math
import re
import unicodedata
from urllib.parse import urlencode

from jjkingcode.common.media import MediaError
from .gis_providers import validate_contact

SEARCH_MAX_BYTES = 64 * 1024
DEFAULT_SEARCH_HOST = "nominatim.openstreetmap.org"


def search_host(value):
    if not isinstance(value, str) or len(value) > 253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", value) \
            or "." not in value or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in value.split(".")):
        raise MediaError("地名服务管理员配置无效，未发出请求", code="gis_search_config", status=503)
    return value


def search_target(job):
    if set(job) != {"kind", "host", "query", "contact"} or job["kind"] != "search":
        raise MediaError("地名搜索请求目标无效", code="gis_search_invalid", status=400)
    host = search_host(job["host"])
    query = job["query"]
    if not isinstance(query, str) or not 2 <= len(query) <= 200 or any(unicodedata.category(char).startswith("C") for char in query):
        raise MediaError("地名查询长度或字符无效", code="gis_search_invalid", status=400)
    if not validate_contact(job["contact"]):
        raise MediaError("地名服务需要可识别的服务联系信息", code="gis_contact_required", status=400)
    return host, "/search?" + urlencode({"q": query, "format": "jsonv2", "limit": 5, "addressdetails": 0, "accept-language": "zh,en"})


def validate_search(data, content_type):
    if content_type.split(";", 1)[0].strip().lower() != "application/json" or not isinstance(data, bytes) or not 0 < len(data) <= SEARCH_MAX_BYTES:
        raise MediaError("地名服务须返回不超过64KiB的JSON", code="gis_search_response", status=502)
    try:
        raw = json.loads(data.decode("utf-8"))
        if not isinstance(raw, list) or len(raw) > 5:
            raise ValueError("result count")
        results = []
        for item in raw:
            name = item["display_name"]
            if not isinstance(name, str) or not 1 <= len(name) <= 500 or any(unicodedata.category(char).startswith("C") for char in name):
                raise ValueError("name")
            values = []
            for key, bound in (("lat", 90), ("lon", 180)):
                value = item[key]
                if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                    raise ValueError("coordinate")
                value = float(value)
                if not math.isfinite(value) or not -bound <= value <= bound:
                    raise ValueError("coordinate range")
                values.append(value)
            results.append({"name": name, "latitude": values[0], "longitude": values[1]})
        return results
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError) as exc:
        raise MediaError("地名响应格式或WGS84坐标无效，未采用任何结果", code="gis_search_response", status=502) from exc
