"""Small response values shared by authenticated Web route adapters."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from urllib.parse import unquote


_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,160}$")


@dataclass(frozen=True)
class RouteResponse:
    status: int
    content_type: str
    body: bytes
    headers: str = ""


def json_response(payload: dict, status: int = 200, headers: str = "") -> RouteResponse:
    return RouteResponse(status, "application/json; charset=utf-8",
                         json.dumps(payload, ensure_ascii=False, allow_nan=False).encode(),
                         "Cache-Control: private, no-store\r\n" + headers)


def error(status: int, message: str, **details) -> RouteResponse:
    return json_response({"error": message, **({"details": details} if details else {})}, status)


def valid_id(raw: str) -> str | None:
    value = unquote(raw)
    return value if _SAFE_ID.fullmatch(value) else None


def failure(exc: Exception) -> RouteResponse:
    if all(hasattr(exc, key) for key in ("code", "status", "message")):
        return json_response({"error": exc.message, "code": exc.code,
                              "details": getattr(exc, "details", {})}, exc.status)
    return error(503, "功能暂时不可用，请检查本地依赖与任务状态。")
