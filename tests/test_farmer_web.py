from __future__ import annotations

import atexit
import importlib.util
import os
import queue
import secrets
import shutil
import socket
import tempfile
import threading
from pathlib import Path

# Establish disposable persistence and signing locations before importing the app.
_TEST_HOME = Path(tempfile.mkdtemp(prefix="farmer-web-tests-"))
os.environ["HOME"] = str(_TEST_HOME)
os.environ["USERPROFILE"] = str(_TEST_HOME)
os.environ["CHEETAHCLAWS_WEB_DB"] = str(_TEST_HOME / "web.db")
os.environ["CHEETAHCLAWS_WEB_SECRET"] = secrets.token_urlsafe(40)
for _key in (
    "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "OPENAI_API_KEY",
    "OPENAI_BASE_URL", "GOOGLE_API_KEY", "GEMINI_API_KEY",
    "GEMINI_BASE_URL", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL",
    "QWEN_API_KEY", "QWEN_BASE_URL", "KIMI_API_KEY", "KIMI_BASE_URL",
    "MOONSHOT_API_KEY", "DASHSCOPE_API_KEY", "ZHIPU_API_KEY",
    "ZHIPU_BASE_URL", "MINIMAX_API_KEY", "MINIMAX_BASE_URL",
    "CUSTOM_API_KEY", "CUSTOM_BASE_URL", "ANTHROPIC_ENDPOINT",
    "OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "CC_LLM_API_KEY",
    "NVIDIA_API_KEY", "AZURE_API_KEY", "AZURE_OPENAI_API_KEY",
    "AZURE_OPENAI_ENDPOINT", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN", "OLLAMA_HOST", "LMSTUDIO_BASE_URL",
):
    os.environ.pop(_key, None)
atexit.register(shutil.rmtree, _TEST_HOME, ignore_errors=True)

import pytest

from cheetahclaws.web import server


def request(path: str, *, method: str = "GET", headers: str = "",
            body: bytes = b"") -> bytes:
    client, worker = socket.socketpair()
    client.settimeout(3)
    thread = threading.Thread(
        target=server._handle_connection,
        args=(worker, ("127.0.0.1", 12345)),
        daemon=True,
    )
    thread.start()
    request_headers = f"{headers}"
    if body:
        request_headers += (
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
        )
    payload = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: localhost\r\n{request_headers}\r\n"
    ).encode() + body
    response = bytearray()
    try:
        client.sendall(payload)
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            response.extend(chunk)
    finally:
        client.close()
        worker.close()
        thread.join(timeout=3)
    assert not thread.is_alive(), "HTTP handler did not finish after client close"
    return bytes(response)


def test_home_and_chat_routes_serve_farmer_chat():
    for path in ("/", "/index.html", "/chat"):
        response = request(path)
        assert response.startswith(b"HTTP/1.1 200 OK")
        assert b"/static/js/chat.js" in response
        assert "农事助手".encode() in response
        assert b"CheetahClaws Web Terminal" not in response


def test_terminal_route_keeps_password_gate_and_api_requires_auth(monkeypatch):
    monkeypatch.setattr(server, "_server_no_auth", False)
    monkeypatch.setattr(server, "_server_password", "test-password")
    terminal = request("/terminal")
    assert terminal.startswith(b"HTTP/1.1 200 OK")
    assert b'<div id="login" class="">' in terminal
    assert terminal.index(b'<div id="login"') < terminal.index(b'<div id="terminal">')

    unauthorized = request(
        "/api/session", method="POST", body=b'{"cols":80,"rows":24}'
    )
    assert b"401 Unauthorized" in unauthorized or b"403 Forbidden" in unauthorized
    assert b"CheetahClaws Web Terminal" not in request("/")


def test_chat_auth_api_rejects_missing_user_cookie():
    response = request("/api/auth/whoami")
    assert response.startswith(b"HTTP/1.1 401 Unauthorized")


def test_user_cannot_read_another_users_chat_session():
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("bcrypt")
    pytest.importorskip("jwt")
    from cheetahclaws.web import auth, db

    db.init_db()
    owner = db.repo.create_user("owner", auth.hash_password("owner-password"), True)
    visitor = db.repo.create_user("visitor", auth.hash_password("visitor-password"))
    db.repo.upsert_session("private-session", owner["id"], title="Private")
    token = auth.issue_token(visitor["id"], visitor["username"])

    response = request(
        "/api/sessions/private-session",
        headers=f"Cookie: ccjwt={token}\r\n",
    )
    assert response.startswith(b"HTTP/1.1 404 Not Found")
    assert b"Private" not in response


def test_web_server_fallback_launches_package_module(monkeypatch):
    pytest.importorskip("sqlalchemy")
    from cheetahclaws.web import db, logging_setup

    monkeypatch.delenv("CHEETAHCLAWS_WEB_SERVER", raising=False)
    for name in ("_server_no_auth", "_server_password", "_chat_ui_ready", "_chat_ui_error"):
        monkeypatch.setattr(server, name, getattr(server, name))
    monkeypatch.setattr(db, "init_db", lambda: None)
    monkeypatch.setattr(db.repo, "user_count", lambda: 0)
    monkeypatch.setattr(logging_setup, "setup_logging", lambda: None)
    monkeypatch.setattr(logging_setup, "get_logger", lambda *_: None)
    monkeypatch.setattr(importlib.util, "find_spec", lambda *_: object())
    monkeypatch.setattr(server.shutil, "which", lambda _: None)
    monkeypatch.setattr(server, "_reap_stale_sessions", lambda: None)

    class FakeSocket:
        def listen(self, _backlog):
            raise KeyboardInterrupt

        def close(self):
            pass

    monkeypatch.setattr(server, "_bind_port", lambda _host, _port: (FakeSocket(), 8080))
    monkeypatch.setattr(server.threading, "Thread", lambda **_: type(
        "NoopThread", (), {"start": lambda self: None}
    )())
    monkeypatch.setattr(server, "_server_cmd", [])
    with pytest.raises(KeyboardInterrupt):
        server.start_web_server(port=8080, no_auth=True)
    assert server._server_cmd == [server.sys.executable, "-m", "cheetahclaws"]


def test_chat_session_rejects_duplicate_send_while_worker_is_busy(monkeypatch):
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("bcrypt")
    pytest.importorskip("jwt")
    from cheetahclaws.web import api, auth, db

    db.init_db()
    user = db.repo.create_user("duplicate-user", auth.hash_password("password"), True)
    session = api.create_chat_session({}, user["id"])
    started = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(session, "_run_agent", lambda _prompt: (
        started.set(), release.wait(timeout=3)
    ))
    events = session.subscribe()
    try:
        assert session.submit_prompt("first request")
        assert started.wait(timeout=3)
        assert session.is_idle() is False
        assert session.submit_prompt("duplicate request") is False
        assert sum(message["role"] == "user" for message in session.messages) == 1
    finally:
        release.set()
        if session._agent_thread:
            session._agent_thread.join(timeout=3)
        session.unsubscribe(events)
        api.remove_chat_session(session.session_id, user["id"])


def test_stop_releases_pending_approval_as_denied_and_persists_partial(monkeypatch):
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("bcrypt")
    pytest.importorskip("jwt")
    from cheetahclaws import agent
    from cheetahclaws.agent import PermissionRequest, TextChunk
    from cheetahclaws.web import api, auth, db

    db.init_db()
    user = db.repo.create_user("stop-user", auth.hash_password("password"), True)
    session = api.create_chat_session({}, user["id"])
    generator_closed = threading.Event()

    def fake_run(*_args, **_kwargs):
        request = PermissionRequest("需要确认的操作")
        try:
            yield TextChunk("部分答复")
            yield request
            if request.granted:
                yield TextChunk("不应继续")
        finally:
            generator_closed.set()

    monkeypatch.setattr(agent, "run", fake_run)
    events = session.subscribe()
    try:
        assert session.submit_prompt("开始工作")
        seen = []
        while True:
            event = events.get(timeout=3)
            seen.append(event)
            if event.type == "permission_request":
                break

        assert session.request_stop() is True
        while not any(e.type == "status" and e.data.get("state") == "idle"
                      for e in seen):
            seen.append(events.get(timeout=3))

        response = next(e for e in seen if e.type == "permission_response")
        assert response.data["granted"] is False
        assert not any(e.type == "text_chunk" and e.data.get("text") == "不应继续"
                       for e in seen)
        assert {"role": "assistant", "content": "部分答复"} in session.messages
        assert session.is_idle()
        assert generator_closed.is_set()
        assert any(e.type == "status" and e.data.get("state") == "stopped"
                   for e in seen)
        assert not any(e.type == "turn_done" for e in seen)
    finally:
        if session._agent_thread:
            session._agent_thread.join(timeout=3)
        session.unsubscribe(events)
        api.remove_chat_session(session.session_id, user["id"])


def test_stop_is_cooperative_and_worker_stays_busy_until_block_returns(monkeypatch):
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("bcrypt")
    pytest.importorskip("jwt")
    from cheetahclaws import agent
    from cheetahclaws.agent import TextChunk
    from cheetahclaws.web import api, auth, db

    db.init_db()
    user = db.repo.create_user("cooperative-stop-user",
                               auth.hash_password("password"), True)
    session = api.create_chat_session({}, user["id"])
    blocked = threading.Event()
    release = threading.Event()
    generator_closed = threading.Event()

    def fake_run(*_args, **_kwargs):
        try:
            yield TextChunk("已生成的部分")
            blocked.set()
            release.wait(timeout=10)
            yield TextChunk("停止请求后的事件")
        finally:
            generator_closed.set()

    monkeypatch.setattr(agent, "run", fake_run)
    events = session.subscribe()
    try:
        assert session.submit_prompt("开始一个阻塞操作")
        assert blocked.wait(timeout=3)
        assert session.request_stop() is True
        assert session.is_idle() is False
        assert generator_closed.is_set() is False
        stopping = events.get(timeout=3)
        while not (stopping.type == "status"
                   and stopping.data.get("state") == "stopping"):
            stopping = events.get(timeout=3)
        release.set()
        if session._agent_thread:
            session._agent_thread.join(timeout=3)
        assert session.is_idle()
        assert generator_closed.is_set()
        assert not any(message.get("content") == "停止请求后的事件"
                       for message in session.messages)
        assert {"role": "assistant", "content": "已生成的部分"} in session.messages
    finally:
        release.set()
        if session._agent_thread:
            session._agent_thread.join(timeout=3)
        session.unsubscribe(events)
        api.remove_chat_session(session.session_id, user["id"])


def test_stop_endpoint_enforces_session_owner_and_csrf(monkeypatch):
    monkeypatch.setattr(server, "_server_no_auth", False)
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("bcrypt")
    pytest.importorskip("jwt")
    from cheetahclaws.web import api, auth, db

    db.init_db()
    owner = db.repo.create_user("stop-owner", auth.hash_password("password"), True)
    visitor = db.repo.create_user("stop-visitor", auth.hash_password("password"))
    session = api.create_chat_session({}, owner["id"])
    calls = []
    monkeypatch.setattr(session, "request_stop", lambda: calls.append(True) or True)
    csrf = "isolated-csrf-token"

    def stop_request(token):
        return request(
            "/api/stop", method="POST",
            headers=(f"Cookie: ccjwt={token}; ccsrf={csrf}\r\n"
                     f"X-CSRF-Token: {csrf}\r\n"),
            body=(f'{{"session_id":"{session.session_id}"}}').encode(),
        )

    try:
        visitor_response = stop_request(
            auth.issue_token(visitor["id"], visitor["username"])
        )
        assert visitor_response.startswith(b"HTTP/1.1 404 Not Found")
        assert calls == []

        owner_response = stop_request(
            auth.issue_token(owner["id"], owner["username"])
        )
        assert owner_response.startswith(b"HTTP/1.1 200 OK")
        assert b'"stopping": true' in owner_response
        assert calls == [True]

        no_csrf = request(
            "/api/stop", method="POST",
            headers=f"Cookie: ccjwt={auth.issue_token(owner['id'], owner['username'])}\r\n",
            body=(f'{{"session_id":"{session.session_id}"}}').encode(),
        )
        assert no_csrf.startswith(b"HTTP/1.1 403 Forbidden")
        assert calls == [True]
    finally:
        api.remove_chat_session(session.session_id, owner["id"])
