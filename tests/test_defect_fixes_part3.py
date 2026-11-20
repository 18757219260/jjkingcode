from __future__ import annotations

import io
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from jjkingcode.web import auth
from jjkingcode.web import db
from jjkingcode.web.api import ChatSession, create_chat_session, _API_KEY_CONFIG_MAP
from jjkingcode.core import runtime


# ── 1. Bug 1: Hydration of AgentState messages from SQLite ────────────────────

def test_chat_session_hydrates_agent_state_messages(tmp_path, monkeypatch):
    """Verify that when ChatSession is rehydrated from DB, self._agent_state.messages
    is populated with conversation history rather than remaining empty."""
    db_file = tmp_path / "test_hydrate.db"
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(db_file))
    db._engine = None
    db._SessionLocal = None
    db.init_db()

    # Pre-populate session and messages in DB
    sid = "test_hydrate_sid"
    uid = 42
    db.repo.upsert_session(sid, uid, title="Hydration Test", config={"model": "qwen"})
    db.repo.append_message(sid, "user", "请问5号田适合种什么？")
    db.repo.append_message(
        sid,
        "assistant",
        "建议种植南粳46。",
        tool_calls=[{"name": "AgriQuery", "inputs": {"plot": "5"}, "status": "done", "result": "土壤肥沃"}],
    )

    # Hydrate ChatSession
    session = ChatSession(base_config={"model": "qwen"}, user_id=uid, session_id=sid)

    # Messages in UI list
    assert len(session.messages) == 2

    # Messages in AgentState must NOT be empty
    assert session._agent_state is not None, "AgentState must be initialized"
    agent_msgs = session._agent_state.messages
    assert len(agent_msgs) == 2, f"Expected 2 messages in AgentState, got {len(agent_msgs)}"
    assert agent_msgs[0]["role"] == "user"
    assert agent_msgs[0]["content"] == "请问5号田适合种什么？"
    assert agent_msgs[1]["role"] == "assistant"
    assert "建议种植南粳46" in agent_msgs[1]["content"]


# ── 2. Bug 2: last_active uses time.monotonic() consistently ──────────────────

def test_chat_session_last_active_clock_consistency():
    """Verify last_active is initialized with monotonic time so is_stale works correctly."""
    sess = ChatSession(base_config={}, user_id=1)
    mono_now = time.monotonic()

    # last_active should be close to time.monotonic(), not Unix epoch (~1.7e9)
    assert abs(sess.last_active - mono_now) < 5.0, (
        f"last_active was initialized to {sess.last_active}, expected monotonic ~{mono_now}"
    )
    assert not sess.is_stale()

    # Simulate 31 minutes passing
    sess.last_active = mono_now - 1900
    assert sess.is_stale(), "Session older than 1800s monotonic should be stale"


# ── 3. Bug 3: server.py OPTIONS preflight has DELETE and X-CSRF-Token ─────────

def test_server_cors_options_includes_delete_and_csrf():
    """Verify OPTIONS preflight response contains DELETE method and X-CSRF-Token header."""
    from fastapi.testclient import TestClient
    from jjkingcode.web.asgi import create_app

    client = TestClient(create_app(base_config={}, allowed_origins=("http://localhost:3000",)))
    try:
        response = client.options("/api/prompt", headers={"Origin": "http://localhost:3000"})
    finally:
        client.close()
    assert response.status_code == 204
    headers = response.headers

    allowed_methods = headers.get("access-control-allow-methods", "")
    allowed_headers = headers.get("access-control-allow-headers", "")

    methods_list = [m.strip() for m in allowed_methods.split(",") if m.strip()]
    headers_list = [h.strip() for h in allowed_headers.split(",") if h.strip()]

    assert "DELETE" in methods_list, f"OPTIONS response methods {methods_list} must include DELETE"
    assert "X-CSRF-Token" in headers_list, f"OPTIONS response headers {headers_list} must include X-CSRF-Token"


# ── 4. Bug 4: auth.py extracts ccjwt Cookie ────────────────────────────────────

def test_auth_cookie_name_extracts_ccjwt():
    """Verify auth.extract_token_from_cookie and auth_user_id recognize ccjwt cookie."""
    token = auth.issue_token(999, "farmer_joe")
    cookie_hdr = f"other_cookie=abc; {auth.COOKIE_NAME}={token}; session=xyz"

    extracted = auth.extract_token_from_cookie(cookie_hdr)
    assert extracted == token, "extract_token_from_cookie must extract ccjwt cookie"

    uid = auth.auth_user_id(cookie_hdr)
    assert uid == 999, f"auth_user_id must return 999, got {uid}"


# ── 5. Bug 5: Multi-tenant API key isolation in api_credentials ───────────────

def test_update_config_isolates_api_keys_per_user(tmp_path, monkeypatch):
    """Verify update_config stores API keys in user-scoped DB table and not global config.json."""
    db_file = tmp_path / "test_creds.db"
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(db_file))
    db._engine = None
    db._SessionLocal = None
    db.init_db()

    global_cfg_file = tmp_path / "global_config.json"
    global_cfg_file.write_text("{}", encoding="utf-8")

    monkeypatch.setattr("jjkingcode.common.config.CONFIG_FILE", global_cfg_file)
    monkeypatch.setattr("jjkingcode.common.config.load_config", lambda: json.loads(global_cfg_file.read_text()))
    monkeypatch.setattr("jjkingcode.common.config.save_config", lambda d: global_cfg_file.write_text(json.dumps(d)))

    sess = ChatSession(base_config={}, user_id=101)
    sess.update_config({"qwen_api_key": "user_101_qwen_key"})

    # 1. Key must be stored in DB under user 101
    user_creds = db.repo.get_credentials(101)
    assert user_creds.get("qwen") == "user_101_qwen_key", "Key must be saved in user credentials table"

    # 2. Key must NOT be written to global config.json
    global_cfg = json.loads(global_cfg_file.read_text())
    assert "qwen_api_key" not in global_cfg, "User API key must NOT be saved to global config.json"

    # 3. Another user hydrating a session must NOT inherit user 101's key
    sess2 = ChatSession(base_config={}, user_id=102)
    assert "qwen_api_key" not in sess2.config

    # 4. Same user rehydrating a session DOES load their credentials
    sess1_new = ChatSession(base_config={}, user_id=101)
    assert sess1_new.config.get("qwen_api_key") == "user_101_qwen_key"


# ── 6. Bug 6: ChatSession cleanup unblocks waiting web_input_event ─────────────

def test_chat_session_cleanup_awakens_web_input_event():
    """Verify that cleanup wakes up any pending web_input_event to prevent deadlock."""
    sess = ChatSession(base_config={}, user_id=1)
    ctx = runtime.get_session_ctx(sess.session_id)
    evt = threading.Event()
    ctx.web_input_event = evt

    sess.cleanup()
    assert evt.is_set(), "cleanup() must set pending web_input_event to avoid hanging threads"


# ── 7. Bug 6 Part 1: server.py routes / and /chat to chat.html and static files ─

def test_server_static_and_root_routing(tmp_path):
    """Unknown files stay 404 rather than receiving the SPA shell."""
    from asgi_http import request

    response = request("/nonexistent_file_12345.xyz")
    assert response.startswith(b"HTTP/1.1 404 Not Found")


def test_api_credentials_encrypted_at_rest_and_legacy_compatible(tmp_path, monkeypatch):
    """Verify ApiCredential values are AES-256-GCM encrypted at rest with AAD binding
    and remain backward-compatible with legacy plaintext rows."""
    db_file = tmp_path / "test_creds_enc.db"
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(db_file))
    monkeypatch.setenv("JJKINGCODE_WEB_SECRET", "secret-alpha-0123456789")
    monkeypatch.setattr(auth, "_JWT_SECRET", None)
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    db.init_db()
    try:
        u1 = db.repo.create_user("enc_user_1", "hash1")
        u2 = db.repo.create_user("enc_user_2", "hash2")
        db.repo.upsert_session("sess-enc-1", u1["id"])

        db.repo.set_credential(u1["id"], "openai", "sk-secret-openai-1")
        db.repo.save_settings(u1["id"], "sess-enc-1", {"model": "qwen"}, {"qwen": "sk-secret-qwen-2"})

        with sqlite3.connect(db_file) as raw_conn:
            raw_rows = dict(raw_conn.execute(
                "SELECT provider, api_key FROM api_credentials WHERE user_id=?", (u1["id"],)
            ).fetchall())
        assert raw_rows["openai"].startswith("enc:v1:")
        assert raw_rows["qwen"].startswith("enc:v1:")
        assert "sk-secret-openai-1" not in raw_rows["openai"]
        assert "sk-secret-qwen-2" not in raw_rows["qwen"]

        assert db.repo.get_credentials(u1["id"]) == {
            "openai": "sk-secret-openai-1",
            "qwen": "sk-secret-qwen-2",
        }

        # Legacy plaintext row remains readable, while AAD-mismatched rows are skipped cleanly.
        with sqlite3.connect(db_file) as raw_conn:
            raw_conn.execute(
                "INSERT INTO api_credentials(user_id, provider, api_key, created_at) VALUES(?, ?, ?, ?)",
                (u1["id"], "deepseek", "sk-legacy-plain", time.time()),
            )
            raw_conn.execute(
                "INSERT INTO api_credentials(user_id, provider, api_key, created_at) VALUES(?, ?, ?, ?)",
                (u2["id"], "openai", raw_rows["openai"], time.time()),
            )
            raw_conn.execute(
                "INSERT INTO api_credentials(user_id, provider, api_key, created_at) VALUES(?, ?, ?, ?)",
                (u1["id"], "zhipu", raw_rows["openai"], time.time()),
            )
            raw_conn.commit()

        assert db.repo.get_credentials(u2["id"]) == {}
        assert db.repo.get_credentials(u1["id"]) == {
            "openai": "sk-secret-openai-1",
            "qwen": "sk-secret-qwen-2",
            "deepseek": "sk-legacy-plain",
        }

        # Secret rotation skips undecryptable ciphertexts without crashing or leaking ciphertext.
        monkeypatch.setenv("JJKINGCODE_WEB_SECRET", "secret-beta-9876543210")
        monkeypatch.setattr(auth, "_JWT_SECRET", None)
        assert db.repo.get_credentials(u1["id"]) == {"deepseek": "sk-legacy-plain"}
    finally:
        if db._engine is not None:
            db._engine.dispose()


def test_package_version_matches_pyproject():
    import jjkingcode

    init_path = Path(jjkingcode.__file__).resolve()
    assert "agri-sturctred-note" not in init_path.read_text(encoding="utf-8")
    pyproject = init_path.parent.parent / "pyproject.toml"
    expected = next(
        line.split("=", 1)[1].strip().strip('"').strip("'")
        for line in pyproject.read_text(encoding="utf-8").splitlines()
        if line.startswith("version")
    )
    assert jjkingcode.__version__ == jjkingcode._read_version() == expected
