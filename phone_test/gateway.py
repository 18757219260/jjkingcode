"""ASGI gateway adding passcode auth, public-origin registration, and mobile UI enhancements."""
from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import json
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from starlette.datastructures import Headers
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from jjkingcode.web.asgi import create_app
from jjkingcode.web.security import allowed_host, allowed_origin, cookie_value

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
AUTH_COOKIE_NAME = "jjphone_auth"
AUTH_TTL_SECONDS = 12 * 3600
MAX_UNLOCK_BODY_BYTES = 4096
RATE_LIMIT_WINDOW_SECONDS = 300
RATE_LIMIT_MAX_FAILURES = 15
_PASSCODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_ORIGIN_LOCK = threading.Lock()

_STATIC_ASSETS: dict[str, tuple[Path, str]] = {
    "/__phone__/manifest.webmanifest": (
        ASSETS_DIR / "manifest.webmanifest",
        "application/manifest+json; charset=utf-8",
    ),
    "/__phone__/mobile.css": (
        ASSETS_DIR / "mobile.css",
        "text/css; charset=utf-8",
    ),
    "/__phone__/mobile.js": (
        ASSETS_DIR / "mobile.js",
        "application/javascript; charset=utf-8",
    ),
}

_HEAD_INJECTION = (
    '\n    <meta name="theme-color" content="#faf9f5" />'
    '\n    <meta name="apple-mobile-web-app-capable" content="yes" />'
    '\n    <meta name="mobile-web-app-capable" content="yes" />'
    '\n    <meta name="apple-mobile-web-app-status-bar-style" content="default" />'
    '\n    <meta name="apple-mobile-web-app-title" content="jjkingcode" />'
    '\n    <link rel="apple-touch-icon" href="/static/favicon.png" />'
    '\n    <link rel="manifest" href="/__phone__/manifest.webmanifest" />'
    '\n    <link rel="stylesheet" href="/__phone__/mobile.css" />'
    '\n    <script defer src="/__phone__/mobile.js"></script>\n  '
)


def generate_passcode(length: int = 6) -> str:
    """Return an unambiguous uppercase alphanumeric passcode."""
    if length < 4:
        raise ValueError("passcode length must be at least 4")
    return "".join(secrets.choice(_PASSCODE_ALPHABET) for _ in range(length))


def allow_public_origin(app: Any, origin: str) -> None:
    """Thread-safely register a public or LAN origin on both app.state and env."""
    parsed = urlsplit(origin.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"invalid origin: {origin!r}")
    normalized_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    hostname = parsed.hostname.lower()
    netloc = parsed.netloc.lower()

    with _ORIGIN_LOCK:
        existing_origins = list(getattr(app.state, "allowed_origins", ()) or ())
        if normalized_origin not in existing_origins:
            existing_origins.append(normalized_origin)
        app.state.allowed_origins = tuple(existing_origins)

        env_origins = [
            item.strip()
            for item in os.environ.get("JJKINGCODE_WEB_ALLOWED_ORIGINS", "").split(",")
            if item.strip()
        ]
        if normalized_origin not in env_origins:
            env_origins.append(normalized_origin)
        os.environ["JJKINGCODE_WEB_ALLOWED_ORIGINS"] = ",".join(env_origins)

        existing_hosts = list(getattr(app.state, "allowed_hosts", ()) or ())
        for host_item in (hostname, netloc):
            if host_item not in existing_hosts:
                existing_hosts.append(host_item)
        app.state.allowed_hosts = tuple(existing_hosts)

        env_hosts = [
            item.strip()
            for item in os.environ.get("JJKINGCODE_WEB_ALLOWED_HOSTS", "").split(",")
            if item.strip()
        ]
        for host_item in (hostname, netloc):
            if host_item not in env_hosts:
                env_hosts.append(host_item)
        os.environ["JJKINGCODE_WEB_ALLOWED_HOSTS"] = ",".join(env_hosts)


def _is_loopback_ip(raw_host: str | None) -> bool:
    if not raw_host:
        return False
    candidate = raw_host.strip().strip("[]").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(candidate)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_loopback
    except ValueError:
        return False


def _host_hostname(host_header: str | None) -> str:
    if not host_header:
        return ""
    try:
        return (urlsplit(f"http://{host_header}").hostname or "").lower()
    except ValueError:
        return ""


def _is_local_direct(scope: Scope, headers: Headers) -> bool:
    """Return True only for direct loopback browser requests (no proxy headers)."""
    client = scope.get("client")
    client_host = client[0] if client else ""
    if not _is_loopback_ip(client_host):
        return False
    for proxy_header in ("cf-connecting-ip", "x-forwarded-for", "x-forwarded-host", "x-real-ip"):
        if headers.get(proxy_header):
            return False
    return _host_hostname(headers.get("host")) in {"127.0.0.1", "localhost", "::1"}


def _client_ip(headers: Headers, scope: Scope) -> str:
    client = scope.get("client")
    client_host = client[0] if client else "unknown"
    if _is_loopback_ip(client_host):
        cf_ip = headers.get("cf-connecting-ip", "").strip()
        if cf_ip:
            return cf_ip
        xff = headers.get("x-forwarded-for", "").strip()
        if xff:
            return xff.split(",", 1)[0].strip() or client_host
        real_ip = headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip
    return client_host or "unknown"


def _safe_next_path(raw_next: str | None) -> str:
    if not raw_next:
        return "/chat"
    candidate = raw_next.strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\r" in candidate or "\n" in candidate:
        return "/chat"
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return "/chat"
    path = parsed.path or "/chat"
    return f"{path}?{parsed.query}" if parsed.query else path


def _prefers_json(headers: Headers, path: str) -> bool:
    if path.startswith("/api/") or path == "/metrics":
        return True
    accept = headers.get("accept", "").lower()
    return "application/json" in accept and "text/html" not in accept


def _render_unlock_html(*, next_path: str, error_message: str | None = None, is_https: bool = True) -> str:
    escaped_next = html.escape(next_path, quote=True)
    error_block = (
        f'<div class="notice error" role="alert">{html.escape(error_message)}</div>'
        if error_message
        else ""
    )
    https_note = (
        ""
        if is_https
        else '<div class="notice warn">当前为 HTTP 连接，手机浏览器可能限制实时语音与 GPS 定位；建议使用 HTTPS 隧道链接。</div>'
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
    <meta name="theme-color" content="#faf9f5" />
    <link rel="icon" type="image/png" sizes="256x256" href="/static/favicon.png" />
    <link rel="apple-touch-icon" href="/static/favicon.png" />
    <link rel="manifest" href="/__phone__/manifest.webmanifest" />
    <title>访问验证 - jjkingcode 农业科研工作台</title>
    <style>
      :root {{
        color-scheme: light;
        --bg: #faf9f5;
        --card: #ffffff;
        --fg: #191815;
        --muted: #5e5951;
        --border: #e3dfd5;
        --seal: #b63b2e;
        --primary: #1c1b18;
      }}
      * {{ box-sizing: border-box; }}
      html, body {{
        margin: 0;
        min-height: 100dvh;
        background: var(--bg);
        color: var(--fg);
        font-family: "PingFang SC", "Noto Sans SC", "Microsoft YaHei", -apple-system, sans-serif;
        -webkit-tap-highlight-color: transparent;
      }}
      main {{
        min-height: 100dvh;
        display: flex;
        align-items: center;
        justify-content: center;
        padding: 1.25rem;
        padding-bottom: max(1.25rem, env(safe-area-inset-bottom));
      }}
      .card {{
        width: 100%;
        max-width: 24rem;
        background: var(--card);
        border: 1px solid var(--border);
        border-radius: 1rem;
        padding: 1.5rem;
        box-shadow: 0 8px 24px -10px rgba(25, 24, 21, 0.12);
      }}
      .brand {{
        display: flex;
        align-items: center;
        gap: 0.625rem;
        margin-bottom: 0.5rem;
      }}
      .seal {{
        width: 0.25rem;
        height: 1.25rem;
        border-radius: 999px;
        background: var(--seal);
        flex-shrink: 0;
      }}
      h1 {{
        margin: 0;
        font-size: 1.125rem;
        font-weight: 700;
      }}
      .sub {{
        margin: 0 0 1rem;
        font-size: 0.875rem;
        line-height: 1.5;
        color: var(--muted);
      }}
      .notice {{
        border-radius: 0.625rem;
        padding: 0.625rem 0.75rem;
        font-size: 0.8125rem;
        line-height: 1.45;
        margin-bottom: 0.875rem;
      }}
      .notice.error {{
        background: #fdf2f0;
        border: 1px solid #f0c7c2;
        color: var(--seal);
      }}
      .notice.warn {{
        background: #fbf6eb;
        border: 1px solid #ead8b1;
        color: #7c521b;
      }}
      label {{
        display: block;
        font-size: 0.875rem;
        font-weight: 500;
        margin-bottom: 0.375rem;
      }}
      input[type="password"],
      input[type="text"] {{
        width: 100%;
        height: 2.875rem;
        padding: 0 0.875rem;
        border: 1px solid #dcd7cb;
        border-radius: 0.625rem;
        background: #faf9f5;
        color: var(--fg);
        font-size: 16px;
        letter-spacing: 0.12em;
        outline: none;
      }}
      input:focus {{
        border-color: var(--primary);
        background: #ffffff;
      }}
      button {{
        margin-top: 0.875rem;
        width: 100%;
        height: 2.875rem;
        border: 0;
        border-radius: 0.625rem;
        background: var(--primary);
        color: #faf9f5;
        font-size: 0.9375rem;
        font-weight: 600;
        cursor: pointer;
        touch-action: manipulation;
      }}
      button:active {{ opacity: 0.9; }}
      .foot {{
        margin: 1rem 0 0;
        font-size: 0.75rem;
        line-height: 1.5;
        color: var(--muted);
      }}
    </style>
  </head>
  <body>
    <main>
      <section class="card" aria-labelledby="unlock-title">
        <div class="brand">
          <span class="seal" aria-hidden="true"></span>
          <h1 id="unlock-title">农业科研 Agent 工作台</h1>
        </div>
        <p class="sub">请输入本次启动口令后继续访问。</p>
        {error_block}
        {https_note}
        <form method="post" action="/__phone__/unlock">
          <input type="hidden" name="next" value="{escaped_next}" />
          <label for="passcode-input">访问口令</label>
          <input
            id="passcode-input"
            name="passcode"
            type="password"
            inputmode="text"
            autocomplete="current-password"
            autocapitalize="characters"
            spellcheck="false"
            placeholder="输入口令"
            required
            autofocus
          />
          <button type="submit">验证并进入工作台</button>
        </form>
        <p class="foot">仅限课题组内部临时使用；本机工具执行在启动主机上运行。</p>
      </section>
    </main>
  </body>
</html>
"""


class PhoneGatewayMiddleware:
    """ASGI wrapper enforcing remote passcode auth and mobile HTML/CSS/JS enhancements."""

    def __init__(
        self,
        inner_app: ASGIApp,
        *,
        passcode: str | None,
        require_local_auth: bool = False,
        signing_secret: bytes | None = None,
    ) -> None:
        self.inner_app = inner_app
        self.passcode = passcode.strip() if passcode else None
        self.require_local_auth = require_local_auth
        self._secret = signing_secret or secrets.token_bytes(32)
        self._passcode_digest = (
            hashlib.sha256(self.passcode.upper().encode("utf-8")).hexdigest()
            if self.passcode
            else ""
        )
        self._failures: dict[str, deque[float]] = {}
        self._rate_lock = threading.Lock()

    def _with_app(self, scope: Scope) -> Scope:
        if scope.get("app") is self.inner_app:
            return scope
        copied = dict(scope)
        copied["app"] = self.inner_app
        return copied

    def _normalize_scope(self, scope: Scope, headers: Headers) -> Scope:
        client = scope.get("client")
        client_host = client[0] if client else ""
        if _is_loopback_ip(client_host) and headers.get("x-forwarded-proto", "").strip().lower() == "https":
            copied = dict(scope)
            copied["scheme"] = "wss" if scope["type"] == "websocket" else "https"
            return copied
        return scope

    def _make_auth_cookie(self, *, is_https: bool) -> str:
        issued = str(int(time.time()))
        payload = f"{issued}:{self._passcode_digest}".encode("utf-8")
        sig = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
        token = f"{issued}.{sig}"
        cookie = f"{AUTH_COOKIE_NAME}={token}; HttpOnly; Path=/; SameSite=Lax; Max-Age={AUTH_TTL_SECONDS}"
        if is_https:
            cookie += "; Secure"
        return cookie

    def _clear_auth_cookie(self, *, is_https: bool) -> str:
        cookie = f"{AUTH_COOKIE_NAME}=; HttpOnly; Path=/; SameSite=Lax; Max-Age=0"
        if is_https:
            cookie += "; Secure"
        return cookie

    def _verify_auth_cookie(self, cookie_header: str) -> bool:
        if not self.passcode:
            return True
        token = cookie_value(cookie_header, AUTH_COOKIE_NAME)
        issued_str, sep, sig = token.partition(".")
        if not sep or not issued_str.isdigit() or not sig:
            return False
        issued = int(issued_str)
        now = time.time()
        if issued > now + 60 or now - issued > AUTH_TTL_SECONDS:
            return False
        payload = f"{issued_str}:{self._passcode_digest}".encode("utf-8")
        expected = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    def _verify_passcode(self, supplied: str | None) -> bool:
        if not self.passcode:
            return True
        if not supplied:
            return False
        return hmac.compare_digest(supplied.strip().upper(), self.passcode.upper())

    def _is_rate_limited(self, ip: str) -> bool:
        now = time.monotonic()
        cutoff = now - RATE_LIMIT_WINDOW_SECONDS
        with self._rate_lock:
            bucket = self._failures.get(ip)
            if not bucket:
                return False
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if not bucket:
                self._failures.pop(ip, None)
                return False
            return len(bucket) >= RATE_LIMIT_MAX_FAILURES

    def _record_failure(self, ip: str) -> None:
        now = time.monotonic()
        cutoff = now - RATE_LIMIT_WINDOW_SECONDS
        with self._rate_lock:
            bucket = self._failures.setdefault(ip, deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            bucket.append(now)

    def _clear_failures(self, ip: str) -> None:
        with self._rate_lock:
            self._failures.pop(ip, None)

    async def _read_bounded_body(self, receive: Receive, limit: int) -> bytes | None:
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return b""
            if message["type"] != "http.request":
                continue
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > limit:
                return None
            chunks.append(chunk)
            if not message.get("more_body", False):
                return b"".join(chunks)

    async def _send_json_error(self, scope: Scope, receive: Receive, send: Send, status: int, message: str, code: str | None = None) -> None:
        payload: dict[str, Any] = {"error": message}
        if code:
            payload["code"] = code
        response = JSONResponse(
            payload,
            status_code=status,
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
        await response(scope, receive, send)

    async def _send_unlock_page(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        status: int,
        next_path: str,
        error_message: str | None = None,
    ) -> None:
        html_doc = _render_unlock_html(
            next_path=next_path,
            error_message=error_message,
            is_https=scope.get("scheme") == "https",
        )
        response = HTMLResponse(
            html_doc,
            status_code=status,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
        await response(scope, receive, send)

    async def _handle_phone_route(self, scope: Scope, receive: Receive, send: Send, headers: Headers) -> None:
        path = scope["path"]
        method = scope["method"].upper()
        app_scope = self._with_app(scope)
        if not allowed_host(app_scope, headers.get("host")):
            await self._send_json_error(scope, receive, send, 403, "host not allowed")
            return

        if path in _STATIC_ASSETS:
            if method not in {"GET", "HEAD"}:
                await self._send_json_error(scope, receive, send, 405, "method not allowed")
                return
            file_path, media_type = _STATIC_ASSETS[path]
            content = b"" if method == "HEAD" else file_path.read_bytes()
            response = Response(
                content,
                media_type=media_type,
                headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
            )
            await response(scope, receive, send)
            return

        query = parse_qs(scope.get("query_string", b"").decode("utf-8", errors="replace"), keep_blank_values=False)

        if path == "/__phone__/unlock" and method == "GET":
            next_path = _safe_next_path(query.get("next", [None])[0])
            err_msg = "访问口令错误，请重试。" if query.get("err", [None])[0] == "1" else None
            await self._send_unlock_page(scope, receive, send, status=200, next_path=next_path, error_message=err_msg)
            return

        if path == "/__phone__/unlock" and method == "POST":
            origin = headers.get("origin")
            if origin and not allowed_origin(app_scope, origin):
                await self._send_json_error(scope, receive, send, 403, "origin not allowed")
                return

            client_ip = _client_ip(headers, scope)
            if self._is_rate_limited(client_ip):
                if _prefers_json(headers, path):
                    await self._send_json_error(scope, receive, send, 429, "尝试次数过多，请稍后再试。", "rate_limited")
                else:
                    await self._send_unlock_page(
                        scope, receive, send, status=429, next_path="/chat", error_message="尝试次数过多，请 5 分钟后再试。"
                    )
                return

            body = await self._read_bounded_body(receive, MAX_UNLOCK_BODY_BYTES)
            if body is None:
                await self._send_json_error(scope, receive, send, 413, "request body too large")
                return

            content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            supplied = ""
            next_raw = None
            if content_type == "application/json":
                try:
                    parsed = json.loads(body.decode("utf-8"))
                    if isinstance(parsed, dict):
                        supplied = str(parsed.get("passcode") or "")
                        next_raw = parsed.get("next")
                except (UnicodeDecodeError, json.JSONDecodeError):
                    await self._send_json_error(scope, receive, send, 400, "invalid JSON")
                    return
            else:
                form = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
                supplied = form.get("passcode", [""])[0]
                next_raw = form.get("next", [None])[0]

            next_path = _safe_next_path(next_raw if isinstance(next_raw, str) else None)
            if not self._verify_passcode(supplied):
                self._record_failure(client_ip)
                if _prefers_json(headers, path):
                    await self._send_json_error(scope, receive, send, 401, "访问口令错误。", "invalid_passcode")
                else:
                    await self._send_unlock_page(
                        scope, receive, send, status=401, next_path=next_path, error_message="访问口令错误，请重试。"
                    )
                return

            self._clear_failures(client_ip)
            cookie_header = self._make_auth_cookie(is_https=scope.get("scheme") == "https")
            if _prefers_json(headers, path):
                resp = JSONResponse({"ok": True, "next": next_path}, headers={"Cache-Control": "no-store"})
            else:
                resp = RedirectResponse(url=next_path, status_code=302, headers={"Cache-Control": "no-store"})
            resp.headers.append("Set-Cookie", cookie_header)
            await resp(scope, receive, send)
            return

        if path == "/__phone__/logout" and method == "POST":
            origin = headers.get("origin")
            if origin and not allowed_origin(app_scope, origin):
                await self._send_json_error(scope, receive, send, 403, "origin not allowed")
                return
            resp = RedirectResponse(url="/__phone__/unlock", status_code=302, headers={"Cache-Control": "no-store"})
            resp.headers.append("Set-Cookie", self._clear_auth_cookie(is_https=scope.get("scheme") == "https"))
            await resp(scope, receive, send)
            return

        await self._send_json_error(scope, receive, send, 404, "not found")

    async def _forward_with_html_injection(self, scope: Scope, receive: Receive, send: Send) -> None:
        injecting: bool | None = None
        start_message: Message | None = None
        chunks: list[bytes] = []

        async def wrapped_send(message: Message) -> None:
            nonlocal injecting, start_message
            msg_type = message["type"]
            if msg_type == "http.response.start":
                status = message.get("status", 200)
                raw_headers = list(message.get("headers", []))
                content_type = ""
                has_encoding = False
                for name, value in raw_headers:
                    lname = name.lower()
                    if lname == b"content-type":
                        content_type = value.decode("latin1").lower()
                    elif lname == b"content-encoding":
                        has_encoding = True
                if status == 200 and content_type.startswith("text/html") and not has_encoding:
                    injecting = True
                    start_message = dict(message)
                    return
                injecting = False
                await send(message)
                return

            if msg_type == "http.response.body" and injecting:
                chunks.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                raw_body = b"".join(chunks)
                try:
                    text = raw_body.decode("utf-8")
                    if "/__phone__/mobile.css" not in text and "</head>" in text:
                        text = text.replace("</head>", f"{_HEAD_INJECTION}</head>", 1)
                        raw_body = text.encode("utf-8")
                except UnicodeDecodeError:
                    pass
                assert start_message is not None
                updated_headers = [
                    (name, value)
                    for name, value in start_message.get("headers", [])
                    if name.lower() not in {b"content-length", b"etag"}
                ]
                updated_headers.append((b"content-length", str(len(raw_body)).encode("ascii")))
                start_message["headers"] = updated_headers
                await send(start_message)
                await send({"type": "http.response.body", "body": raw_body, "more_body": False})
                return

            await send(message)

        await self.inner_app(scope, receive, wrapped_send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope["type"]
        if scope_type == "lifespan":
            await self.inner_app(scope, receive, send)
            return

        if scope_type not in {"http", "websocket"}:
            await self.inner_app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        scope = self._normalize_scope(scope, headers)
        path = scope.get("path", "")

        if scope_type == "http" and path.startswith("/__phone__/"):
            await self._handle_phone_route(scope, receive, send, headers)
            return

        app_scope = self._with_app(scope)
        if not allowed_host(app_scope, headers.get("host")):
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self._send_json_error(scope, receive, send, 403, "host not allowed")
            return

        requires_auth = bool(self.passcode) and (self.require_local_auth or not _is_local_direct(scope, headers))
        if requires_auth and path not in {"/favicon.ico", "/favicon.png", "/static/favicon.png"}:
            if scope_type == "http" and scope["method"].upper() == "GET" and path in {"/", "/chat", "/index.html"}:
                query = parse_qs(scope.get("query_string", b"").decode("utf-8", errors="replace"), keep_blank_values=False)
                magic_keys = query.get("key")
                if magic_keys:
                    client_ip = _client_ip(headers, scope)
                    if self._is_rate_limited(client_ip):
                        await self._send_unlock_page(
                            scope, receive, send, status=429, next_path="/chat", error_message="尝试次数过多，请 5 分钟后再试。"
                        )
                        return
                    if self._verify_passcode(magic_keys[0]):
                        self._clear_failures(client_ip)
                        target = "/chat" if path == "/" else path
                        resp = RedirectResponse(url=target, status_code=302, headers={"Cache-Control": "no-store"})
                        resp.headers.append("Set-Cookie", self._make_auth_cookie(is_https=scope.get("scheme") == "https"))
                        await resp(scope, receive, send)
                        return
                    self._record_failure(client_ip)
                    await self._send_unlock_page(
                        scope, receive, send, status=401, next_path="/chat", error_message="访问口令无效或已过期，请重新输入。"
                    )
                    return

            if not self._verify_auth_cookie(headers.get("cookie", "")):
                if scope_type == "websocket":
                    await send({"type": "websocket.close", "code": 4401})
                    return
                if _prefers_json(headers, path):
                    await self._send_json_error(scope, receive, send, 401, "请先通过手机访问口令验证", "phone_auth_required")
                    return
                raw_qs = scope.get("query_string", b"").decode("utf-8", errors="replace")
                next_candidate = f"{path}?{raw_qs}" if raw_qs else path
                await self._send_unlock_page(scope, receive, send, status=401, next_path=_safe_next_path(next_candidate))
                return

        if scope_type == "http" and scope["method"].upper() == "GET" and path in {"/", "/chat", "/index.html"}:
            await self._forward_with_html_injection(scope, receive, send)
            return

        await self.inner_app(scope, receive, send)


def build_phone_app(
    *,
    passcode: str | None,
    require_local_auth: bool = False,
    allowed_origins: tuple[str, ...] = (),
    dist_dir: Path | None = None,
) -> tuple[Any, PhoneGatewayMiddleware]:
    """Create the underlying FastAPI app and wrap it with PhoneGatewayMiddleware."""
    inner_app = create_app(allowed_origins=allowed_origins, dist_dir=dist_dir)
    for origin in allowed_origins:
        allow_public_origin(inner_app, origin)
    wrapped = PhoneGatewayMiddleware(
        inner_app,
        passcode=passcode,
        require_local_auth=require_local_auth,
    )
    return inner_app, wrapped