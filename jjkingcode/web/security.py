"""HTTP request bounds, Origin/Host checks and CSRF protection for local Web runtime."""
from __future__ import annotations

import hmac
import os
import secrets
from urllib.parse import unquote, urlsplit

from fastapi import Request
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

LOCAL_OWNER_ID = 1
MAX_BODY_BYTES = 12 * 1024 * 1024
CSRF_COOKIE_NAME = "ccsrf"


def cookie_value(header: str, name: str) -> str:
    for part in header.split(";"):
        key, separator, value = part.strip().partition("=")
        if separator and key == name:
            return unquote(value)
    return ""


def allowed_host(scope: Scope, host_header: str | None) -> bool:
    """Allow loopback hosts, testserver (under TestClient), or explicit configured hosts."""
    if not host_header or not host_header.isascii() or any(ch in host_header for ch in "\r\n\t "):
        return False
    try:
        parsed = urlsplit(f"http://{host_header}")
        if (parsed.username or parsed.password or parsed.path or parsed.query
                or parsed.fragment or not parsed.hostname):
            return False
        hostname = parsed.hostname.lower()
    except ValueError:
        return False

    if hostname in {"localhost", "127.0.0.1", "::1"}:
        return True
    server = scope.get("server")
    if hostname == "testserver" and bool(server) and server[0] == "testserver":
        return True

    app = scope.get("app")
    state = getattr(app, "state", None)
    configured_hosts = {value.strip().lower() for value in getattr(state, "allowed_hosts", ())}
    configured_hosts |= {
        value.strip().lower()
        for value in os.environ.get("JJKINGCODE_WEB_ALLOWED_HOSTS", "").split(",")
        if value.strip()
    }
    if hostname in configured_hosts or host_header.lower() in configured_hosts:
        return True

    configured_origins = set(getattr(state, "allowed_origins", ())) | {
        value.strip()
        for value in os.environ.get("JJKINGCODE_WEB_ALLOWED_ORIGINS", "").split(",")
        if value.strip()
    }
    for origin in configured_origins:
        try:
            op = urlsplit(origin)
            if op.hostname and op.hostname.lower() == hostname:
                return True
        except ValueError:
            continue
    return False


def allowed_origin(scope: Scope, origin: str | None) -> bool:
    """Allow explicit deployment origins or the actual same-origin loopback URL."""
    if not origin or origin == "null" or not origin.isascii() or any(character in origin for character in "\r\n"):
        return False
    app = scope.get("app")
    configured = getattr(getattr(app, "state", None), "allowed_origins", ())
    configured = set(configured) | {value.strip() for value in
        os.environ.get("JJKINGCODE_WEB_ALLOWED_ORIGINS", "").split(",") if value.strip()}
    if origin in configured:
        return True
    try:
        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password \
                or parsed.path or parsed.query or parsed.fragment:
            return False
        host = Headers(scope=scope).get("host", "")
        scheme = "https" if scope.get("scheme") in {"https", "wss"} else "http"
        server = scope.get("server")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return (parsed.hostname in {"localhost", "127.0.0.1", "::1"}
                and parsed.netloc.lower() == host.lower()
                and parsed.scheme == scheme and bool(server) and port == server[1])
    except ValueError:
        return False


def get_current_user_id(request: Request) -> int:
    return LOCAL_OWNER_ID


def require_user(request: Request) -> int:
    return LOCAL_OWNER_ID


def same_token(expected: str, supplied: str) -> bool:
    try:
        return bool(expected and supplied and hmac.compare_digest(
            expected.encode("ascii"), supplied.encode("ascii")))
    except UnicodeError:
        return False


def check_csrf(request: Request) -> bool:
    cookie = cookie_value(request.headers.get("cookie", ""), CSRF_COOKIE_NAME)
    return same_token(cookie, request.headers.get("x-csrf-token", ""))


class SecurityMiddleware:
    """Bound actual request bytes before JSON parsing, including chunked bodies.

    Plain ASGI middleware keeps streaming responses and disconnect notifications
    intact. A forged Connection: upgrade header never exempts HTTP CSRF checks.
    """
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        cors = {"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Credentials": "true", "Vary": "Origin"} \
            if origin and allowed_origin(scope, origin) else {}

        async def reject(status: int, message: str):
            response = JSONResponse({"error": message}, status_code=status,
                headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", **cors})
            await response(scope, receive, send)

        if not allowed_host(scope, headers.get("host")):
            return await reject(403, "host not allowed")

        lengths = headers.getlist("content-length")
        if lengths:
            try:
                values = [int(value) for value in lengths]
                if any(value < 0 for value in values) or len(set(values)) != 1:
                    raise ValueError
            except ValueError:
                return await reject(400, "invalid Content-Length")
            if values[0] > MAX_BODY_BYTES:
                return await reject(413, "request body exceeds 12 MB")

        if origin and not allowed_origin(scope, origin):
            return await reject(403, "origin not allowed")
        if scope["method"] == "OPTIONS":
            response = Response(status_code=204, headers={**cors,
                "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, X-CSRF-Token, X-Chunk-SHA256"})
            return await response(scope, receive, send)

        cookie_header = headers.get("cookie", "")
        csrf = cookie_value(cookie_header, CSRF_COOKIE_NAME)
        if scope["method"] in {"POST", "PUT", "PATCH", "DELETE"}:
            supplied = headers.get("x-csrf-token", "")
            if not same_token(csrf, supplied):
                return await reject(403, "csrf token mismatch")

        chunks, size = [], 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                return await reject(413, "request body exceeds 12 MB")
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        delivered = False

        async def replay_receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        async def secure_send(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                raw = list(message.get("headers", []))
                names = {name.lower() for name, _ in raw}
                if cors:
                    raw = [(name, value) for name, value in raw if name.lower() not in {
                        b"access-control-allow-origin", b"access-control-allow-credentials"}]
                    raw.extend([(b"access-control-allow-origin", origin.encode("ascii")),
                                (b"access-control-allow-credentials", b"true")])
                    vary = next((value for name, value in raw if name.lower() == b"vary"), b"")
                    raw = [(name, value) for name, value in raw if name.lower() != b"vary"]
                    raw.append((b"vary", vary if b"origin" in [item.strip().lower() for item in vary.split(b",")]
                                else vary + (b", Origin" if vary else b"Origin")))
                if b"x-content-type-options" not in names:
                    raw.append((b"x-content-type-options", b"nosniff"))
                if scope["path"].startswith("/api/") and b"cache-control" not in names:
                    raw.append((b"cache-control", b"private, no-store"))
                has_csrf = any(name.lower() == b"set-cookie" and value.startswith(b"ccsrf=")
                               for name, value in raw)
                if len(csrf) < 16 and not has_csrf:
                    token = secrets.token_urlsafe(24)
                    value = f"ccsrf={token}; Path=/; SameSite=Strict; Max-Age=86400"
                    if scope.get("scheme") == "https":
                        value += "; Secure"
                    raw.append((b"set-cookie", value.encode("ascii")))
                message["headers"] = raw
            await send(message)

        await self.app(scope, replay_receive, secure_send)
