"""独立CLI共用的标准库I/O与参考资料载荷，不依赖宿主。"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


def query_url(url, params):
    query = urllib.parse.urlencode(params, doseq=True)
    return f"{url}?{query}" if query else url


def http_json(url, params, *, timeout=20, retries=0, user_agent="agri-structured-reference/1.0"):
    address = query_url(url, params)
    for attempt in range(retries + 1):
        try:
            request = urllib.request.Request(address, headers={"User-Agent": user_agent})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError) as exc:
            transient = not isinstance(exc, urllib.error.HTTPError) or exc.code in (408, 429) or exc.code >= 500
            if attempt == retries or not transient:
                raise RuntimeError(f"参考接口请求失败（{urllib.parse.urlsplit(url).netloc}）：{exc}") from exc
            time.sleep(1.5 * (attempt + 1))


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("参考数值缺失或不是有限数字")
    return float(value)


def validate_coordinates(lon, lat):
    if isinstance(lon, bool) or isinstance(lat, bool):
        raise ValueError("经纬度不能是布尔值")
    try:
        lon, lat = float(lon), float(lat)
    except (TypeError, ValueError) as exc:
        raise ValueError("经纬度必须是数值") from exc
    if not math.isfinite(lon) or not math.isfinite(lat) or not (-180 <= lon <= 180) or not (-90 <= lat <= 90):
        raise ValueError(f"经纬度超出有效范围：lon={lon}, lat={lat}")
    return lon, lat


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def reference_data(extensions, provenance, processor):
    """仅生成资料与来源；身份、农事事件和保存权限由原有流程维护。"""
    meta = {}
    for group, value in extensions.items():
        fields = value.items() if isinstance(value, dict) else ((None, value),)
        for name, scalar in fields:
            if scalar is None:
                continue
            path = f"extensions.{group}" + (f".{name}" if name else "")
            meta[path] = {"state": "known", "source": "tool_reference", "precision": "reference",
                          "raw": scalar if isinstance(scalar, str) else json.dumps(scalar, ensure_ascii=False, allow_nan=False)}
    return {"record": {"extensions": extensions}, "field_meta": meta,
            "sources": [{"kind": "structured", "field": "extensions", "processor": processor,
                         "raw": json.dumps(provenance, ensure_ascii=False, allow_nan=False, separators=(",", ":"))}]}
