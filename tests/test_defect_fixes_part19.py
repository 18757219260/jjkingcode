"""Regression tests for defect fixes (Part 19).

Validates:
1. Web /clear command properly clears in-memory and SQLite message history,
   ensuring messages do not resurrect on reload/rehydration, and validates repo.clear_messages.
2. React settings render all 5 server-declared PERMISSION_MODES
   ('auto', 'accept-edits', 'accept-all', 'manual', 'plan') with friendly labels.
3. web/api.py has removed redundant tickle_daemon calls.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import pytest

from test_agri_web import request, response_json, status, web
from jjkingcode.core import agent
from jjkingcode.tools.permissions import PERMISSION_MODES
from jjkingcode.web import api, db
from jjkingcode.web.asgi_bridge import ChatSessionBridge


# ── Defect 1: /clear clears in-memory messages and SQLite DB messages ────────

def test_web_clear_clears_memory_and_db_and_does_not_resurrect(web):
    # Seed messages
    web.session._append_msg({"role": "user", "content": "你好，这是一条历史消息"})
    web.session._append_msg({"role": "assistant", "content": "收到，我是助农助手"})

    assert len(web.session.get_messages()) == 2
    assert len(db.repo.get_messages(web.sid)) == 2
    assert len(db.repo.get_model_messages(web.sid, web.uid)) == 2

    # Use the same subscription path as HTTP/WS, never replace _broadcast.
    bridge = ChatSessionBridge(web.session)
    bridge.attach()
    events = []
    try:
        assert web.session.submit_prompt('/clear') is True
        cursor, _ = web.session.event_checkpoint()
        while bridge.cursor < cursor:
            event = bridge.poll()
            assert event is not None
            events.append(event)
    finally:
        bridge.unsubscribe()
    assert any(e.get("type") == "command_result" and "Conversation cleared." in e.get("data", {}).get("output", "")
               for e in events)

    # 1. In-memory messages must be empty
    assert web.session.get_messages() == [], "In-memory session messages must be empty after /clear"

    # 2. SQLite messages table must be empty
    assert db.repo.get_messages(web.sid) == [], "SQLite messages must be empty after /clear"
    assert db.repo.get_model_messages(web.sid, web.uid) == [], "SQLite model messages must be empty after /clear"

    # 3. Rehydrating session from DB must not resurrect old messages
    api._chat_sessions.pop(web.sid, None)
    rehydrated = api.get_chat_session(web.sid, web.uid, web.session.config)
    assert rehydrated is not None
    assert rehydrated.get_messages() == [], "Rehydrated session messages must be empty"
    assert len(rehydrated._agent_state.messages) == 0, "Rehydrated agent state messages must be empty"


def test_web_clear_via_submit_prompt_and_http_get_session(web):
    web.session._append_msg({"role": "user", "content": "待清除的历史问题"})
    web.session._append_msg({"role": "assistant", "content": "待清除的回答"})
    assert len(web.session.get_messages()) == 2

    # submit_prompt with /clear
    handled = web.session.submit_prompt("/clear")
    assert handled is True
    assert web.session.get_messages() == []
    assert db.repo.get_messages(web.sid) == []

    # GET /api/sessions/{id} returns empty messages
    res = request(f"/api/sessions/{web.sid}", cookie=web.cookie)
    assert "200 OK" in status(res)
    body = response_json(res)
    assert body["messages"] == [], "HTTP GET /api/sessions/{id} must reflect empty messages after /clear"


def test_repo_clear_messages_ownership_isolation(web):
    web.session._append_msg({"role": "user", "content": "机密消息"})
    assert len(db.repo.get_messages(web.sid)) == 1

    # Calling clear_messages with a different user_id (visitor) must not clear owner's messages
    cleared = db.repo.clear_messages(web.sid, web.visitor)
    assert not cleared
    assert len(db.repo.get_messages(web.sid)) == 1

    # Calling clear_messages with valid owner must clear
    cleared = db.repo.clear_messages(web.sid, web.uid)
    assert cleared
    assert len(db.repo.get_messages(web.sid)) == 0


def test_session_clear_messages_method(web):
    web.session._append_msg({"role": "user", "content": "测试消息1"})
    web.session._append_msg({"role": "assistant", "content": "测试回答1"})
    assert len(web.session.get_messages()) == 2

    web.session.clear_messages()
    assert web.session.get_messages() == []
    assert len(web.session._agent_state.messages) == 0
    assert db.repo.get_messages(web.sid) == []


# ── Defect 2: React settings preserve every permission mode and its label ─────

def test_settings_permission_select_contains_all_modes(web):
    from frontend_regressions import require_frontend_suite
    payload = response_json(request("/api/platform/capabilities", cookie=web.cookie))
    assert set(payload["permission_modes"]) == set(PERMISSION_MODES)
    require_frontend_suite("settings parity renders every server-declared permission mode")


def test_settings_permission_labels_cover_all_modes():
    source = Path(__file__).resolve().parents[1] / "jjkingcode/web/frontend/src/components/workbench/tabs/SettingsTab.tsx"
    content = source.read_text(encoding="utf-8")
    for mode in PERMISSION_MODES:
        assert re.search(rf"(?:['\"]{re.escape(mode)}['\"]|\b{re.escape(mode)})\s*:", content), mode
    assert "permissionLabels[value] ?? value" in content


# ── Defect 3: No tickle_daemon in web/api.py ──────────────────────────────────

def test_no_tickle_daemon_in_web_api():
    api_path = Path(__file__).resolve().parents[1] / "jjkingcode" / "web" / "api.py"
    content = api_path.read_text(encoding="utf-8")
    assert "tickle_daemon" not in content, "web/api.py should not contain tickle_daemon"
