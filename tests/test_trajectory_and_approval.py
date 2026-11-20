"""Trajectory metadata, live native approval and explicit replay fixtures.

These are local security/protocol regressions, not evidence of live LLM quality.
An approval audit row cannot restart a completed native generator.
"""
from __future__ import annotations

import json
import threading

import pytest
from fastapi.testclient import TestClient

from jjkingcode.core import agent, runtime
from jjkingcode.core.trace import TraceWriter
from jjkingcode.testing.mock_replayer import MockReplayer
from jjkingcode.tools import registry
from jjkingcode.web import api, db
from jjkingcode.web.asgi import create_app
from jjkingcode.web.security import require_user


@pytest.fixture(autouse=True)
def setup_test_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(tmp_path / "web.db"))
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(tmp_path / "agri"))
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(api, "_chat_sessions", {})
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    registry.clear_tool_cache()
    db.init_db(tmp_path / "web.db")
    with db.session_scope() as session:
        session.add(db.User(id=1, username="owner", password_hash="test-only"))
    yield
    for chat in list(api._chat_sessions.values()):
        if not chat.is_idle():
            chat.request_stop()
        if chat._agent_thread:
            chat._agent_thread.join(4)
            assert not chat._agent_thread.is_alive()
        runtime.release_session_ctx(chat.session_id)
    registry.clear_tool_cache()
    db._engine.dispose()


def test_trace_writer_and_3lane_projection(tmp_path):
    writer = TraceWriter("session", trace_path=tmp_path / "trace.jsonl")
    writer.turn_start(1, "PRIVATE_INPUT")
    writer.assistant_message(1, 1, "PRIVATE_RESPONSE", reasoning_content="PRIVATE_REASONING",
        tool_calls=[{"id": "call", "name": "Probe"}],
        usage={"in_tokens": 850, "out_tokens": 120, "reasoning_tokens": 60, "cache_read": 500},
        metrics={"ttft_ms": 280, "decode_ms": 1100})
    writer.tool_call(1, 1, "call", "Probe", {"value": "PRIVATE_PARAM"})
    writer.tool_result(1, 1, "call", "Probe", duration_ms=450, exit_code=0, result="PRIVATE_RESULT")
    writer.turn_end(1, "completed")
    assert [event["seq"] for event in writer.read_events()] == [1, 2, 3, 4, 5]
    projected = writer.project_trajectory()
    assert projected["stats"]["total_tool_calls"] == 1
    assert projected["stats"]["tokens"]["reasoning"] == 60
    assert projected["stats"]["tokens"]["input"] == 850
    assert {record["lane"] for record in projected["turns"][0]["records"]} == {0, 1, 2}
    assert "PRIVATE_" not in json.dumps(projected)
    assert "PRIVATE_" not in writer.trace_path.read_text()


def test_tool_outcome_duration_and_exit_code(monkeypatch):
    times = iter((10.0, 10.02))
    monkeypatch.setattr(registry.time, "perf_counter", lambda: next(times))
    registry.register_tool(registry.ToolDef("Probe", {"name": "Probe", "input_schema": {}},
        lambda params, config: registry.ToolOutcome("done")))
    outcome = registry.execute_tool_outcome("Probe", {}, {})
    assert outcome.status == "success" and str(outcome) == "done"
    assert outcome.exit_code is None  # An ordinary handler is not a process.
    assert outcome.duration_ms == pytest.approx(20)


def test_pending_approval_sqlite_lifecycle():
    with db.session_scope() as session:
        session.add(db.ChatSessionRow(id="session", user_id=1, title="test"))
    record = db.repo.create_pending_approval(approval_id="approval", continuation_token="ct_test",
        session_id="session", user_id=1, call_id="call", tool_name="Probe", arguments={}, reason="test")
    assert record["status"] == "pending"
    assert db.repo.get_pending_approval_by_token("ct_test")["id"] == "approval"
    assert db.repo.update_approval_decision("approval", outcome="allowed-once", decided_by="test")
    assert not db.repo.update_approval_decision("approval", outcome="allowed-once")
    assert db.repo.get_pending_approval("approval")["decided_by"] == "test"


def test_chatsession_expired_approval_is_not_a_resumable_job(monkeypatch):
    effects = []
    registry.register_tool(registry.ToolDef("Probe", {"name": "Probe", "input_schema": {}},
        lambda params, config: effects.append(1) or "done"))
    calls = []
    def stream(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            yield agent.AssistantTurn("", [{"id": "call", "name": "Probe", "input": {}}], 1, 1)
        else:
            yield agent.AssistantTurn("permission expired", [], 1, 1)
    monkeypatch.setattr(agent, "stream", stream)
    chat = api.create_chat_session({"model": "test", "permission_mode": "manual", "log_level": "off",
                                    "_allowed_tools": ["Probe"]}, 1)
    chat._permission_timeout = .02
    assert chat.submit_prompt("probe", request_key="test-native-expiry")
    chat._agent_thread.join(4)
    assert chat.is_idle()
    assert effects == []
    record = db.repo.list_pending_approvals(1, session_id=chat.session_id, status="")[0]
    assert record["status"] == "expired"
    assert chat.resume_continuation(record["continuation_token"]) is None
    assert effects == [] and chat._pending_permission is None


def test_fastapi_trajectory_and_approval_endpoints(tmp_path):
    config = {"model": "test", "log_level": "off"}
    application = create_app(base_config=config, allowed_origins=("http://testserver",))
    application.dependency_overrides[require_user] = lambda: 1
    chat = api.create_chat_session(config, 1)
    chat._trace_writer.turn_start(1, "PRIVATE_INPUT")
    chat._trace_writer.assistant_message(1, 1, "PRIVATE_RESPONSE")
    chat._trace_writer.turn_end(1, "completed")
    with TestClient(application, raise_server_exceptions=True) as client:
        trajectory = client.get(f"/api/session/{chat.session_id}/trajectory")
        assert trajectory.status_code == 200
        assert trajectory.json()["session_id"] == chat.session_id
        assert "PRIVATE_" not in trajectory.text
        ledger = client.get(f"/api/session/{chat.session_id}/trace.jsonl")
        assert ledger.status_code == 200 and len(ledger.text.splitlines()) == 4
        record = db.repo.create_pending_approval(approval_id="approval", continuation_token="ct_test",
            session_id=chat.session_id, user_id=1, call_id="call", tool_name="Probe", arguments={}, reason="test")
        client.cookies.set("ccsrf", "test-csrf")
        stale = client.post(f"/api/approvals/{record['id']}/decide", headers={"X-CSRF-Token": "test-csrf"},
                            json={"continuation_token": "ct_test", "outcome": "allowed-once"})
        assert stale.status_code == 409  # A DB row is not an executable continuation.


def test_deterministic_mock_replayer(tmp_path):
    fixture = tmp_path / "synthetic.jsonl"
    fixture.write_text(json.dumps({"type": "assistant/message", "data": {
        "content": "synthetic response", "tool_calls": [], "usage": {"in_tokens": 200, "out_tokens": 40}}}) + "\n")
    replay = MockReplayer(fixture)
    chunks = list(replay.stream_mock(model="test", system="test", messages=[], tool_schemas=[], config={}))
    assert chunks[-1].text == "synthetic response"
    assert chunks[-1].in_tokens == 200 and chunks[-1].out_tokens == 40
    replay.assert_consumed()
