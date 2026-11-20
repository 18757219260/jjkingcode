"""Trace metadata and approval audit storage use only temporary files."""
import uuid

import pytest

from jjkingcode.core.trace import TraceWriter
from jjkingcode.web import db


@pytest.fixture
def approval_store(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    db.init_db(tmp_path / "web.db")
    with db.session_scope() as session:
        session.add(db.User(id=1, username="owner", password_hash="test-only"))
        session.add(db.ChatSessionRow(id="sess_test", user_id=1, title="test"))
    yield db.repo
    db._engine.dispose()


def test_trace_writer_basic(tmp_path):
    trace_file = tmp_path / "test.trace.jsonl"
    tw = TraceWriter("sess_123", trace_path=trace_file, model="test")
    tw.turn_start(1, "input")
    tw.assistant_message(1, 1, "response", tool_calls=[{"id": "c1", "name": "test_tool"}],
                         usage={"in_tokens": 100, "out_tokens": 50})
    tw.tool_call(1, 1, "c1", "test_tool", {"field_id": "plot_1"})
    tw.tool_result(1, 1, "c1", "test_tool", duration_ms=120, exit_code=0, status="success", result="result")
    tw.turn_end(1, "completed")
    events = tw.read_events()
    assert [event["type"] for event in events] == [
        "turn/start", "assistant/message", "tool/call", "tool/result", "turn/end"]
    projection = tw.project_trajectory()
    assert projection["session_id"] == "sess_123"
    assert projection["stats"]["total_tool_calls"] == 1
    assert projection["stats"]["tokens"]["input"] == 100
    assert len(projection["turns"]) == 1
    assert len(projection["turns"][0]["records"]) >= 3


def test_pending_approval_db(approval_store):
    token = f"ct_{uuid.uuid4().hex}"
    app_id = f"appr_{uuid.uuid4().hex}"
    approval = approval_store.create_pending_approval(
        approval_id=app_id, continuation_token=token, session_id="sess_test", user_id=1,
        call_id="c_test", tool_name="test_tool", arguments={"dose": 15}, reason="test")
    assert approval["id"] == app_id and approval["status"] == "pending"
    assert approval["arguments"] == {"dose": 15}
    assert approval_store.get_pending_approval_by_token(token)["id"] == app_id
    assert approval_store.update_approval_decision(app_id, outcome="allowed-once", comment="test")
    decided = approval_store.get_pending_approval(app_id)
    assert decided["status"] == "decided"
    assert decided["outcome"] == "allowed-once" and decided["comment"] == "test"
    assert not approval_store.update_approval_decision(app_id, outcome="allowed-once")
