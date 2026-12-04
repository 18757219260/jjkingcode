"""Small read-only JSAPI proxy allowlist; never a generic AMap WebService proxy."""
import json
import math
import re
from urllib.parse import urlencode

from jjkingcode.common.media import MediaError

AMAP_MAX_BYTES = 128 * 1024
AMAP_PATHS = {"v3/log/init": "restapi.amap.com", "v4/map/styles": "webapi.amap.com"}
_CALLBACK = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*){0,6}$")


def amap_parameters(pairs):
    if not isinstance(pairs, list) or len(pairs) > 40:
        raise MediaError("高德SDK代理参数超过限额", code="gis_amap_request", status=400)
    result = {}
    for pair in pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise MediaError("高德SDK代理参数无效", code="gis_amap_request", status=400)
        name, value = pair
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,31}", name) or name.lower() in {"jscode", "securityjscode", "url", "host", "target"} \
                or name in result or not isinstance(value, str) or len(value) > 4096 or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise MediaError("高德SDK代理参数无效或包含禁止字段", code="gis_amap_request", status=400)
        result[name] = value
    if len(urlencode(result).encode()) > 8192:
        raise MediaError("高德SDK代理查询超过8KiB", code="gis_amap_request", status=400)
    callback = result.get("callback", "")
    if callback and (len(callback) > 128 or not _CALLBACK.fullmatch(callback) or any(part in {"__proto__", "prototype", "constructor", "eval", "Function"} for part in callback.split("."))):
        raise MediaError("高德SDK回调名称无效", code="gis_amap_request", status=400)
    return result


def amap_target(job):
    if set(job) != {"kind", "path", "parameters", "key", "security_key"} or job["kind"] != "amap":
        raise MediaError("高德SDK代理目标无效", code="gis_amap_request", status=400)
    path = job["path"]
    if path not in AMAP_PATHS:
        raise MediaError("此高德SDK请求路径尚未纳入只读白名单，已拒绝；不会开放通用代理", code="gis_amap_path", status=400)
    values = amap_parameters(job["parameters"])
    for secret in (job["key"], job["security_key"]):
        if not isinstance(secret, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", secret):
            raise MediaError("高德地图 Key 或安全密钥未配置或格式无效", code="gis_key_required", status=400)
    if values.get("key", job["key"]) != job["key"]:
        raise MediaError("高德SDK Key与所属会话授权不符", code="gis_amap_key", status=403)
    # Ask for data, not upstream executable JSONP. The trusted adapter reconstructs it.
    values.pop("callback", None)
    values.update(key=job["key"], jscode=job["security_key"], output="json")
    return AMAP_PATHS[path], "/" + path + "?" + urlencode(values)


def validate_amap(data, content_type, security_key):
    mime = content_type.split(";", 1)[0].strip().lower()
    allowed_mimes = {"application/json", "text/json", "application/octet-stream", "text/plain", "application/javascript", "text/javascript"}
    if not isinstance(data, bytes) or not 0 < len(data) <= AMAP_MAX_BYTES or mime not in allowed_mimes:
        raise MediaError("高德SDK代理只接受128KiB以内的JSON数据，不执行上游脚本", code="gis_amap_response", status=502)
    try:
        value = json.loads(data.decode("utf-8"), parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
        if not isinstance(value, (dict, list)):
            raise ValueError("root")
        nodes = 0
        def check(item, depth=0):
            nonlocal nodes
            nodes += 1
            if depth > 16 or nodes > 20000:
                raise ValueError("budget")
            if isinstance(item, float) and not math.isfinite(item):
                raise ValueError("nonfinite")
            if isinstance(item, str) and (security_key in item or len(item) > 65536):
                raise ValueError("secret or string budget")
            if isinstance(item, dict):
                for key, child in item.items():
                    check(key, depth + 1)
                    check(child, depth + 1)
            elif isinstance(item, list):
                for child in item:
                    check(child, depth + 1)
        check(value)
        if isinstance(value, dict) and str(value.get("status", "")) == "0":
            raise MediaError("高德上游未确认本次访问，请核对自有Key/安全密钥/使用资格；未自动重试", code="gis_amap_auth", status=502)
        return value
    except (ValueError, UnicodeError, TypeError, RecursionError) as exc:
        raise MediaError("高德SDK响应格式、预算或秘密回显检查未通过，未交付浏览器", code="gis_amap_response", status=502) from exc


def amap_response(value, callback):
    encoded = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return (f"/**/{callback}({encoded});".encode(), "application/javascript") if callback else (encoded.encode(), "application/json")
