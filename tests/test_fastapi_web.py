"""Public ASGI HTTP/WS integration, including owner and CSRF boundaries."""
from __future__ import annotations

import base64
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from jjkingcode.core import agent
from jjkingcode.tools import registry as tool_registry
from jjkingcode.web import api, auth, db
from jjkingcode.web.asgi import create_app
from jjkingcode.web.protocol import SERVER_EVENT, parse_client_message
from jjkingcode.web.responses import RouteResponse
from jjkingcode.web.routers.platform import to_fastapi_response


@pytest.fixture
def web_app(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(tmp_path / "web.sqlite3"))
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(tmp_path / "agri"))
    monkeypatch.setenv("JJKINGCODE_WEB_SECRET", "offline-fastapi-test-secret-0123456789")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(auth, "_JWT_SECRET", None)
    monkeypatch.setattr(api, "_chat_sessions", {})
    monkeypatch.setattr(tool_registry, "_registry", dict(tool_registry._registry))

    def offline_stream(model, system, messages, tool_schemas, config):
        yield agent.TextChunk("offline reply")
        yield agent.AssistantTurn(text="offline reply", tool_calls=[], in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, "stream", offline_stream)
    config = {"model": "openai/gpt-4o-mini", "tool_profile": "full", "permission_mode": "accept-all",
              "log_level": "off", "max_tokens": 1024, "context_window": 32768}
    application = create_app(base_config=config, allowed_origins=("http://testserver",),
                             dist_dir=tmp_path / "no-build")
    try:
        with TestClient(application) as client:
            yield client, application, tmp_path
    finally:
        if db._engine is not None:
            db._engine.dispose()


def register(client, name="owner"):
    response = client.post("/api/auth/register", json={"username": name, "password": "Offline-test-password!"})
    assert response.status_code == 200, response.text
    return response.json()["user"], {"X-CSRF-Token": client.cookies["ccsrf"]}


def new_session(client, headers):
    response = client.post("/api/sessions", json={"title": "Test Chat"}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["session"]["id"]


def hello(client, sid):
    return {"type": "subscribe", "session_id": sid, "csrf_token": client.cookies["ccsrf"],
            "event_cursor": 0}


def test_stop_with_explicit_null_cannot_cancel_a_current_run(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    started, release = threading.Event(), threading.Event()

    def waiting_stream(**kwargs):
        started.set()
        if not release.wait(5):
            raise AssertionError('control test did not release provider')
        yield agent.AssistantTurn(text='done', tool_calls=[], in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', waiting_stream)
    try:
        accepted = client.post('/api/prompt', headers=headers,
            json={'session_id': sid, 'prompt': 'check stop identity', 'request_key': 'control-stop-identity'})
        assert accepted.status_code == 200, accepted.text
        rid = accepted.json()['run_id']
        assert started.wait(3)
        rejected = client.post('/api/stop', headers=headers, json={'session_id': sid, 'run_id': None})
        assert rejected.status_code == 200 and rejected.json() == {'stopping': False}
        assert client.get(f'/api/sessions/{sid}').json()['busy'] is True
        stopped = client.post('/api/stop', headers=headers, json={'session_id': sid, 'run_id': rid})
        assert stopped.status_code == 200 and stopped.json() == {'stopping': True}
    finally:
        release.set()
        chat = api.get_chat_session(sid)
        deadline = time.monotonic() + 5
        while chat is not None and not chat.is_idle() and time.monotonic() < deadline:
            time.sleep(.01)


def test_health_and_metrics_use_real_database(web_app):
    client, _, _ = web_app
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True and response.json()["db"] == "ok"
    metrics = client.get("/metrics")
    assert metrics.status_code == 200 and "jjkingcode_uptime_seconds" in metrics.text


def test_auth_sessions_and_safe_configuration(web_app):
    client, _, _ = web_app
    assert client.get("/api/auth/bootstrap").json()["has_users"] is False
    assert client.post("/api/auth/register", json={"username": "owner", "password": "12"}).status_code == 400
    user, headers = register(client)
    assert client.get("/api/auth/whoami").json()["user"]["id"] == user["id"]
    sid = new_session(client, headers)
    assert client.get(f"/api/sessions/{sid}").json()["title"] == "Test Chat"
    assert len(client.get("/api/sessions").json()["sessions"]) == 1
    assert client.patch("/api/config", headers=headers,
        json={"session_id": sid, "config": {"max_tokens": 2048}}).status_code == 200
    assert client.get(f"/api/config?sid={sid}").json()["max_tokens"] == 2048
    assert client.get("/api/config").status_code == 404
    assert client.delete(f"/api/sessions/{sid}", headers=headers).json() == {"ok": True}


def test_http_csrf_cannot_be_bypassed_by_upgrade_header(web_app):
    client, _, _ = web_app
    register(client)
    for headers in ({}, {"Connection": "upgrade"}):
        response = client.post("/api/sessions", headers=headers, json={"title": "blocked"})
        assert response.status_code == 403
        assert response.json() == {"error": "csrf token mismatch"}
    assert client.get("/api/sessions").json()["sessions"] == []


def test_auth_cookies_are_distinct_and_not_combined(web_app):
    client, _, _ = web_app
    response = client.post("/api/auth/register", json={"username": "owner", "password": "password123"})
    cookies = response.headers.get_list("set-cookie")
    assert sum(value.startswith("ccjwt=") for value in cookies) == 1
    assert sum(value.startswith("ccsrf=") for value in cookies) == 1
    assert "HttpOnly" in next(value for value in cookies if value.startswith("ccjwt="))
    adapted = to_fastapi_response(RouteResponse(200, "text/plain", b"ok",
        "Set-Cookie: a=1\r\nSet-Cookie: b=2\r\nCache-Control: private, no-store\r\n"))
    assert adapted.headers.getlist("set-cookie") == ["a=1", "b=2"]
    assert adapted.headers["cache-control"] == "private, no-store"


def test_actual_chunked_body_is_limited_without_trusting_content_length(web_app):
    client, _, _ = web_app
    oversized = client.post("/api/auth/login", content=iter([b"x" * (1024 * 1024)] * 13),
                            headers={"Content-Type": "application/json", "Transfer-Encoding": "chunked"})
    assert oversized.status_code == 413
    assert oversized.json() == {"error": "request body exceeds 12 MB"}
    claimed = client.post("/api/auth/login", content=b"x", headers={"Content-Length": str(13 * 1024 * 1024)})
    assert claimed.status_code == 413


def test_root_domain_routes_do_not_redirect_or_disappear(web_app):
    client, _, _ = web_app
    register(client)
    for path, key in (("/api/runs", "runs"), ("/api/artifacts", "artifacts"), ("/api/skills", "skills")):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 200, (path, response.text)
        assert key in response.json()


def test_ws_requires_origin_csrf_and_explicit_subscription(web_app):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"Origin": "https://untrusted.invalid"}):
            pass
    for first in ({"session_id": sid}, {**hello(client, sid), "csrf_token": "wrong-token-0123456789"}):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as socket:
                socket.send_json(first)
                socket.receive_json()


def test_ws_snapshot_and_incremental_messages_are_typed_and_private(web_app):
    client, _, _ = web_app
    user, headers = register(client)
    sid = new_session(client, headers)
    session = api.get_chat_session(sid, user["id"])
    session._append_msg({"role": "user", "content": "短显示"}, model_content="PRIVATE_MODEL_FACT")
    with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as socket:
        socket.send_json(hello(client, sid))
        snapshot = socket.receive_json()
        SERVER_EVENT.validate_python(snapshot)
        assert snapshot["type"] == "ui_snapshot"
        assert snapshot["data"]["messages"][0]["content"] == "短显示"
        assert "PRIVATE_MODEL_FACT" not in json.dumps(snapshot)
        head = snapshot["event_cursor"]
        session._broadcast(api.ChatEvent("text_chunk", {"text": "LIVE_MARKER"}))
        event = socket.receive_json()
        SERVER_EVENT.validate_python(event)
        assert event["type"] == "text_chunk" and event["event_cursor"] == head + 1
        assert event["data"]["text"] == "LIVE_MARKER" and event["data"]["message_id"]
    assert "PRIVATE_MODEL_FACT" not in client.get(f"/api/sessions/{sid}").text
    assert "PRIVATE_MODEL_FACT" not in client.get(f"/api/sessions/{sid}/export").text


def test_foreign_owner_cannot_read_session_or_subscribe(web_app):
    owner, application, _ = web_app
    _, headers = register(owner)
    sid = new_session(owner, headers)
    visitor = TestClient(application)
    try:
        register(visitor, "visitor")
        assert visitor.get(f"/api/sessions/{sid}").status_code == 404
        assert visitor.post("/api/prompt", headers={"X-CSRF-Token": visitor.cookies["ccsrf"]},
                            json={"session_id": sid, "prompt": "hello"}).status_code == 404
        with pytest.raises(WebSocketDisconnect):
            with visitor.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as socket:
                socket.send_json(hello(visitor, sid))
                socket.receive_json()
    finally:
        visitor.close()


def test_attachment_routes_preserve_owner_and_download_headers(web_app):
    client, application, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    response = client.post("/api/attachments", headers=headers, json={"session_id": sid,
        "filename": "field.txt", "content_type": "text/plain",
        "data_base64": base64.b64encode(b"offline field record").decode()})
    assert response.status_code == 200, response.text
    aid = response.json()["attachment"]["id"]
    download = client.get(f"/api/attachments/{aid}")
    assert download.status_code == 200 and download.content == b"offline field record"
    assert download.headers["x-content-type-options"] == "nosniff"
    assert download.headers["content-type"].startswith("text/plain")
    assert download.headers["cache-control"] == "private, no-store"
    # Attachment bytes remain inline-capable for image/audio/document preview.
    assert not download.headers.get("content-disposition", "").startswith("attachment")
    visitor = TestClient(application)
    try:
        register(visitor, "visitor")
        assert visitor.get(f"/api/attachments/{aid}").status_code == 404
    finally:
        visitor.close()


def test_artifact_download_preserves_disposition_and_bytes(web_app):
    import hashlib
    from jjkingcode.web.workspace import Workspace
    client, _, _ = web_app
    user, headers = register(client)
    sid = new_session(client, headers)
    workspace = Workspace()
    run = workspace.begin(user["id"], sid, "offline publication")
    payload = b"real immutable result\n"
    (Path(run["workspace"]) / "result.txt").write_bytes(payload)
    db.repo.set_run_outcome(user["id"], run["id"], termination_confirmed=True)
    db.repo.append_run_event(user["id"], run["id"], "run_status", {"state": "completed"}, status="completed")
    published = workspace.publish_file(user["id"], run["id"], "result.txt", hashlib.sha256(payload).hexdigest())
    result = client.get(f"/api/artifacts/{published['id']}/download")
    assert result.status_code == 200 and result.content == payload
    assert result.headers["content-disposition"].startswith("attachment;")
    assert "result.txt" in result.headers["content-disposition"]
    assert result.headers["cache-control"] == "private, no-store"


def test_ws_disconnect_does_not_cancel_active_native_run(web_app, monkeypatch):
    client, _, _ = web_app
    user, headers = register(client)
    sid = new_session(client, headers)
    session = api.get_chat_session(sid, user["id"])
    release, entered = threading.Event(), threading.Event()

    def blocking_run(prompt):
        entered.set()
        while not release.wait(.02) and not session._cancel_event.is_set():
            pass

    monkeypatch.setattr(session, "_run_agent", blocking_run)
    try:
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as socket:
            socket.send_json(hello(client, sid))
            assert socket.receive_json()["type"] == "ui_snapshot"
            response = client.post("/api/prompt", headers=headers,
                json={"session_id": sid, "prompt": "offline wait", "request_key": "disconnect-run-key"})
            assert response.status_code == 200 and entered.wait(2)
        assert session._busy.is_set() and not session._cancel_event.is_set()
        assert client.delete(f"/api/sessions/{sid}", headers=headers).status_code == 409
    finally:
        release.set()
        if session._agent_thread:
            session._agent_thread.join(4)
    assert not session._agent_thread.is_alive()


def test_ws_disconnect_finishes_subscription_cleanup_when_lock_is_contended(web_app):
    client, _, _ = web_app
    user, headers = register(client)
    sid = new_session(client, headers)
    session = api.get_chat_session(sid, user["id"])
    timer = None
    try:
        with client.websocket_connect("/ws", headers={"Origin": "http://testserver"}) as socket:
            socket.send_json(hello(client, sid))
            assert socket.receive_json()["type"] == "ui_snapshot"
            session._sub_lock.acquire()
            # Amplify the real lock contention at unsubscribe, not a fake transport.
            timer = threading.Timer(.15, session._sub_lock.release)
            timer.start()
        assert session._subscribers == []
    finally:
        if timer is not None:
            timer.join(2)


def test_retired_terminal_never_spawns_even_after_authentication(web_app, monkeypatch):
    import subprocess
    client, _, _ = web_app
    _, headers = register(client)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: pytest.fail("retired terminal spawned"))
    assert client.post("/api/session", headers=headers, json={}).status_code == 404
    assert client.post("/api/auth", headers=headers, json={"token": "obsolete"}).status_code == 404
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/terminal", headers={"Origin": "http://testserver"}):
            pass


def test_unbuilt_frontend_does_not_silently_serve_legacy_html(web_app):
    client, _, _ = web_app
    assert client.get("/chat").status_code == 503
    assert client.get("/api/missing-route").status_code == 404


def test_static_route_query_cannot_override_server_file(web_app, tmp_path, monkeypatch):
    from jjkingcode.web import asgi
    public = tmp_path / "public"
    public.mkdir()
    (public / "favicon.ico").write_bytes(b"offline favicon fixture")
    private = tmp_path / "private.txt"
    private.write_text("PRIVATE_STATIC_MARKER", encoding="utf-8")
    monkeypatch.setattr(asgi, "WEB_DIR", public)
    with TestClient(create_app(base_config={}, dist_dir=tmp_path / "dist")) as client:
        response = client.get("/favicon.ico", params={"f": str(private), "path": str(private)})
        assert response.status_code == 200
        assert response.content == b"offline favicon fixture"
