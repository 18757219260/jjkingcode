"""End-to-end tests for phone_test gateway middleware and remote auth."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from jjkingcode.web import db
from phone_test.gateway import AUTH_COOKIE_NAME, allow_public_origin, build_phone_app


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(tmp_path / "phone_test.db"))
    monkeypatch.setenv("JJKINGCODE_PROJECT_DIR", str(tmp_path / "project"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("JJKINGCODE_WEB_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("JJKINGCODE_WEB_ALLOWED_HOSTS", raising=False)
    (tmp_path / "project").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    return tmp_path


def test_localhost_direct_bypasses_passcode_and_injects_mobile(isolated_env):
    _inner, app = build_phone_app(passcode="ABC234")
    with TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000)) as client:
        resp = client.get("/chat")
        assert resp.status_code == 200
        assert "/__phone__/manifest.webmanifest" in resp.text
        assert "/__phone__/mobile.css" in resp.text
        assert "/__phone__/mobile.js" in resp.text

        boot = client.get("/api/auth/bootstrap")
        assert boot.status_code == 200
        assert boot.json()["ok"] is True


def test_spoofed_localhost_with_cf_ip_is_blocked(isolated_env):
    _inner, app = build_phone_app(passcode="ABC234")
    with TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000)) as client:
        resp = client.get(
            "/api/auth/bootstrap",
            headers={"Host": "127.0.0.1:8080", "CF-Connecting-IP": "1.2.3.4"},
        )
        assert resp.status_code == 401
        assert resp.json()["code"] == "phone_auth_required"


def test_rogue_host_rejected_with_403(isolated_env):
    inner, app = build_phone_app(passcode="ABC234")
    allow_public_origin(inner, "https://demo.trycloudflare.com")
    with TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000)) as client:
        resp = client.get(
            "/chat",
            headers={"Host": "evil.example.com", "X-Forwarded-Proto": "https"},
        )
        assert resp.status_code == 403

        magic_resp = client.get(
            "/chat?key=ABC234",
            headers={"Host": "evil.example.com", "X-Forwarded-Proto": "https"},
            follow_redirects=False,
        )
        assert magic_resp.status_code == 403


def test_proxied_http_with_x_forwarded_proto_https_marks_cookie_secure(isolated_env):
    inner, app = build_phone_app(passcode="LAB789")
    allow_public_origin(inner, "https://demo.trycloudflare.com")
    with TestClient(app, base_url="http://demo.trycloudflare.com", client=("127.0.0.1", 50000)) as client:
        resp = client.post(
            "/__phone__/unlock",
            headers={
                "Host": "demo.trycloudflare.com",
                "Origin": "https://demo.trycloudflare.com",
                "X-Forwarded-Proto": "https",
                "CF-Connecting-IP": "203.0.113.10",
            },
            data={"passcode": "LAB789", "next": "/chat"},
            follow_redirects=False,
        )
        assert resp.status_code == 302
        set_cookie_header = resp.headers.get("set-cookie", "")
        assert f"{AUTH_COOKIE_NAME}=" in set_cookie_header
        assert "HttpOnly" in set_cookie_header
        assert "Secure" in set_cookie_header


def test_remote_https_auth_csrf_and_websocket_flow(isolated_env):
    inner, app = build_phone_app(passcode="LAB789")
    allow_public_origin(inner, "https://demo.trycloudflare.com")
    remote_headers = {
        "Host": "demo.trycloudflare.com",
        "X-Forwarded-Proto": "https",
        "CF-Connecting-IP": "203.0.113.10",
    }

    with TestClient(app, base_url="https://demo.trycloudflare.com", client=("127.0.0.1", 50000)) as client:
        # 1. Unauthenticated HTML, API, and WebSocket are all blocked.
        unauth_html = client.get("/chat", headers=remote_headers)
        assert unauth_html.status_code == 401
        assert "访问口令" in unauth_html.text

        unauth_api = client.get("/api/auth/bootstrap", headers=remote_headers)
        assert unauth_api.status_code == 401
        assert unauth_api.json()["code"] == "phone_auth_required"

        with pytest.raises(WebSocketDisconnect) as ws_exc:
            with client.websocket_connect(
                "wss://demo.trycloudflare.com/ws",
                headers={
                    "Host": "demo.trycloudflare.com",
                    "Origin": "https://demo.trycloudflare.com",
                    "X-Forwarded-Proto": "https",
                },
            ):
                pass
        assert ws_exc.value.code == 4401

        # 2. Wrong passcode via POST /__phone__/unlock fails with 401.
        bad_post = client.post(
            "/__phone__/unlock",
            headers={**remote_headers, "Origin": "https://demo.trycloudflare.com"},
            data={"passcode": "WRONG1", "next": "/chat"},
            follow_redirects=False,
        )
        assert bad_post.status_code == 401

        # 3. Right passcode via POST /__phone__/unlock sets Secure HttpOnly cookie and redirects.
        good_post = client.post(
            "/__phone__/unlock",
            headers={**remote_headers, "Origin": "https://demo.trycloudflare.com"},
            data={"passcode": "lab789", "next": "/chat"},
            follow_redirects=False,
        )
        assert good_post.status_code == 302
        assert good_post.headers["location"] == "/chat"
        set_cookie_header = good_post.headers.get("set-cookie", "")
        assert f"{AUTH_COOKIE_NAME}=" in set_cookie_header
        assert "HttpOnly" in set_cookie_header
        assert "Secure" in set_cookie_header

        # 4. Magic link ?key=... also authenticates and strips key from URL.
        client.cookies.clear()
        magic_ok = client.get(
            "/chat?key=LAB789",
            headers=remote_headers,
            follow_redirects=False,
        )
        assert magic_ok.status_code == 302
        assert magic_ok.headers["location"] == "/chat"
        assert AUTH_COOKIE_NAME in client.cookies

        # 5. Authenticated GET /chat injects mobile assets and sets Secure ccsrf cookie.
        chat_page = client.get("/chat", headers=remote_headers)
        assert chat_page.status_code == 200
        assert "/__phone__/manifest.webmanifest" in chat_page.text
        assert "/__phone__/mobile.css" in chat_page.text
        assert "/__phone__/mobile.js" in chat_page.text
        ccsrf_cookie_headers = [
            v for k, v in chat_page.headers.multi_items()
            if k.lower() == "set-cookie" and v.startswith("ccsrf=")
        ]
        assert ccsrf_cookie_headers
        assert "Secure" in ccsrf_cookie_headers[0]
        csrf_token = client.cookies.get("ccsrf")
        assert csrf_token

        # 6. Mobile assets are served with expected types.
        manifest = client.get("/__phone__/manifest.webmanifest", headers=remote_headers)
        assert manifest.status_code == 200
        assert manifest.json()["short_name"] == "jjkingcode"

        css = client.get("/__phone__/mobile.css", headers=remote_headers)
        assert css.status_code == 200
        assert "@media (max-width: 1099px)" in css.text

        js = client.get("/__phone__/mobile.js", headers=remote_headers)
        assert js.status_code == 200
        assert "visualViewport" in js.text

        # 7. Authenticated API GET and mutating POST pass SecurityMiddleware + CSRF.
        boot = client.get("/api/auth/bootstrap", headers=remote_headers)
        assert boot.status_code == 200
        assert boot.json()["ok"] is True

        created = client.post(
            "/api/sessions",
            headers={
                **remote_headers,
                "Origin": "https://demo.trycloudflare.com",
                "X-CSRF-Token": csrf_token,
            },
            json={"title": "Phone Smoke Session"},
        )
        assert created.status_code == 200
        sid = created.json()["session"]["id"]

        # 8. Authenticated WebSocket connects and completes subscribe handshake.
        with client.websocket_connect(
            "wss://demo.trycloudflare.com/ws",
            headers={
                "Host": "demo.trycloudflare.com",
                "Origin": "https://demo.trycloudflare.com",
                "X-Forwarded-Proto": "https",
            },
        ) as ws:
            ws.send_text(json.dumps({
                "type": "subscribe",
                "session_id": sid,
                "csrf_token": csrf_token,
            }))
            msg = ws.receive_json()
            assert msg["type"] == "ui_snapshot"
            assert msg["session_id"] == sid