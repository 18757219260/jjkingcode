"""Regression checks for the trajectory WIP review (no live provider calls)."""
import json
import threading

import pytest

from agri_structed.schema import measurement, standard_measurement, unit_factor
from jjkingcode.core.trace import TraceWriter


@pytest.mark.parametrize("unit", ["喷雾器", "桶水", "盖", "瓶盖", "指水"])
def test_ambiguous_units_keep_original_without_guessing_capacity(unit):
    raw = f"2{unit}"
    parsed = measurement(raw)
    assert parsed["raw"] == raw
    assert unit_factor(unit)[0] is None
    assert standard_measurement(parsed) is None


def test_explicit_units_still_convert():
    assert standard_measurement(measurement("250毫升"))["value"] == .25
    assert standard_measurement(measurement("2公斤"))["value"] == 2


def test_fanout_does_not_charge_an_already_settled_provider_turn(monkeypatch):
    from jjkingcode.core import providers, quota
    from jjkingcode.multi_agent.fanout import make_llm_caller

    def stream(**kwargs):
        yield providers.AssistantTurn(text="summary", tool_calls=[], in_tokens=12, out_tokens=3)

    def duplicate_charge(*args, **kwargs):
        pytest.fail("provider adapters settle usage; fanout must not record it again")

    monkeypatch.setattr(providers, "stream", stream)
    monkeypatch.setattr(quota, "record_usage", duplicate_charge)
    assert make_llm_caller({"model": "test"})("system", "input") == "summary"


def test_trace_contains_metadata_not_private_payloads(tmp_path):
    path = tmp_path / "private.trace.jsonl"
    tw = TraceWriter("session", trace_path=path)
    secret = "PRIVATE_SENTINEL_api_key_password"
    tw.turn_start(1, secret)
    tw.request_header(1, 1, "test", secret, ["Read"], {"api_key": secret})
    tw.assistant_message(1, 1, secret, reasoning_content=secret,
                         tool_calls=[{"id": "call1", "name": "Read", "arguments": {"token": secret}}],
                         usage={"in_tokens": 12, "out_tokens": 3})
    tw.tool_call(1, 1, "call1", "Read", {"content": secret})
    tw.tool_result(1, 1, "call1", "Read", duration_ms=2, result=secret)
    tw.approval_asked(id="approval1", call_id="call1", tool_name="Read", reason=secret,
                      continuation_token=secret, params={"content": secret})
    tw.approval_decided(id="approval1", call_id="call1", outcome="rejected", comment=secret,
                        modified_arguments={"token": secret})
    tw.turn_end(1, "cancelled", secret)
    assert secret not in path.read_text()
    assert secret not in json.dumps(tw.read_all())
    projected = tw.project_trajectory()
    assert secret not in json.dumps(projected)
    assert projected["stats"]["tokens"]["input"] == 12
    assert projected["stats"]["total_tool_calls"] == 1
    assert projected["status"] == "cancelled"
    assert path.stat().st_mode & 0o777 == 0o600


def test_trace_write_failure_never_interrupts_execution(tmp_path, monkeypatch):
    tw = TraceWriter("session", trace_path=tmp_path / "trace.jsonl")
    def unavailable(*args, **kwargs):
        raise OSError("disk unavailable")
    monkeypatch.setattr("jjkingcode.core.trace.os.open", unavailable)
    tw.turn_start(1, "input")
    tw.tool_result(1, 1, "call", "Read", duration_ms=1)


def test_trace_symlink_is_not_followed(tmp_path):
    target = tmp_path / "target"
    target.write_text("do not change")
    path = tmp_path / "trace.jsonl"
    path.symlink_to(target)
    tw = TraceWriter("session", trace_path=path)
    tw.turn_start(1, "input")
    assert target.read_text() == "do not change"
    assert tw.read_all() == []


def test_trace_two_writers_share_monotonic_sequence(tmp_path):
    path = tmp_path / "trace.jsonl"
    a = TraceWriter("session", trace_path=path)
    b = TraceWriter("session", trace_path=path)
    threads = [threading.Thread(target=lambda writer=w: [writer.turn_start(1, "input") for _ in range(8)])
               for w in (a, b)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    seqs = [event["seq"] for event in a.read_events()]
    assert seqs == list(range(1, 17))


def test_trace_sanitizes_legacy_records_on_read(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_text(json.dumps({"type": "session", "id": "session", "cwd": "PRIVATE_OLD"}) + "\n" +
                    json.dumps({"seq": 1, "time": 1, "type": "assistant/message",
                                "data": {"turn": 1, "step": 1, "content": "PRIVATE_OLD",
                                         "reasoning_content": "PRIVATE_OLD"}}) + "\n")
    tw = TraceWriter("session", trace_path=path)
    assert "PRIVATE_OLD" not in json.dumps(tw.read_all())
    assert "PRIVATE_OLD" not in json.dumps(tw.project_trajectory())


@pytest.fixture
def approval_db(tmp_path, monkeypatch):
    from jjkingcode.web import db
    from jjkingcode.web.models import ChatSessionRow, User
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    db.init_db(tmp_path / "approvals.db")
    with db.session_scope() as session:
        session.add(User(id=1, username="owner", password_hash="test-only"))
        session.add(ChatSessionRow(id="session", user_id=1, title="test"))
    yield db
    db._engine.dispose()


def _approval(db, **kwargs):
    return db.repo.create_pending_approval(
        approval_id="approval", continuation_token="ct_test", session_id="session",
        user_id=1, call_id="call", tool_name="Read", arguments={}, reason="test", **kwargs)


def test_approval_decision_is_atomic(approval_db):
    from concurrent.futures import ThreadPoolExecutor
    _approval(approval_db)
    barrier = threading.Barrier(4)
    def decide(_):
        barrier.wait()
        return approval_db.repo.update_approval_decision("approval", outcome="allowed-once")
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(decide, range(4))).count(True) == 1


def test_expired_approval_cannot_be_decided_or_listed(approval_db):
    _approval(approval_db, expires_in_seconds=-1)
    assert not approval_db.repo.update_approval_decision("approval", outcome="allowed-once")
    assert approval_db.repo.list_pending_approvals(1) == []


def test_approval_rejects_invalid_decision(approval_db):
    _approval(approval_db)
    with pytest.raises(ValueError):
        approval_db.repo.update_approval_decision("approval", outcome="anything")
    assert approval_db.repo.get_pending_approval("approval")["status"] == "pending"


def test_approval_requires_owned_session(approval_db):
    with pytest.raises(ValueError):
        approval_db.repo.create_pending_approval(
            approval_id="wrong", continuation_token="ct_wrong", session_id="session",
            user_id=2, call_id="call", tool_name="Read", arguments={}, reason="test")


def test_deleting_session_removes_approval(approval_db):
    _approval(approval_db)
    assert approval_db.repo.delete_session("session", 1)
    assert approval_db.repo.get_pending_approval("approval") is None


def test_replayer_rejects_private_runtime_trace_as_model_fixture(tmp_path):
    from jjkingcode.testing.mock_replayer import MockReplayer
    path = tmp_path / "trace.jsonl"
    tw = TraceWriter("session", trace_path=path)
    tw.assistant_message(1, 1, "text")
    with pytest.raises(ValueError, match="Metadata-only"):
        MockReplayer(path)


def test_replayer_matches_keyword_provider_and_fanout_contracts(tmp_path):
    from jjkingcode.core.providers import AssistantTurn
    from jjkingcode.testing.mock_replayer import MockReplayer, create_mock_llm_caller
    path = tmp_path / "fixture.jsonl"
    path.write_text(json.dumps({"type": "assistant/message", "data": {
        "content": "test response", "tool_calls": [{"id": "call", "name": "Read", "input": {"file_path": "a"}}]
    }}) + "\n")
    replay = MockReplayer(path)
    chunks = list(replay.stream_mock(model="test", system="s", messages=[], tool_schemas=[], config={}))
    turn = next(chunk for chunk in chunks if isinstance(chunk, AssistantTurn))
    assert turn.in_tokens == turn.out_tokens == 0  # Missing usage is not invented.
    turn.tool_calls[0]["input"]["file_path"] = "changed"
    assert replay._turns[0]["tool_calls"][0]["input"]["file_path"] == "a"
    replay.assert_consumed()
    assert create_mock_llm_caller(MockReplayer(path))("system", "input") == "test response"


def test_replayer_rejects_malformed_fixture_and_consumes_error_patch(tmp_path):
    from jjkingcode.testing.mock_replayer import MockReplayer
    path = tmp_path / "fixture.jsonl"
    path.write_text("not json\n")
    with pytest.raises(ValueError, match="line 1"):
        MockReplayer(path)
    path.write_text("\n".join(json.dumps({"type": "assistant/message", "data": {"content": text}})
                             for text in ("first", "second")) + "\n")
    replay = MockReplayer(path, override_patches=[{"at_step": 1, "kind": "throw"}])
    with pytest.raises(RuntimeError, match="Simulated"):
        list(replay.stream_mock([], {}))
    assert replay.remaining == 1
    assert list(replay.stream_mock([], {}))[-1].text == "second"


def test_trace_download_sanitizes_legacy_bytes_and_disables_cache(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from jjkingcode.web.routers import trajectory
    path = tmp_path / "legacy.jsonl"
    path.write_text(json.dumps({"type": "session", "id": "session", "cwd": "PRIVATE_RAW"}) + "\n" +
                    json.dumps({"seq": 1, "time": 1, "type": "turn/start", "data": {"turn": 1, "input": "PRIVATE_RAW"}}) + "\n")
    tw = TraceWriter("session", trace_path=path)
    monkeypatch.setattr(trajectory, "owned_chat", lambda *args: SimpleNamespace(_trace_writer=tw))
    response = trajectory.get_session_trace_jsonl("session", after_seq=0, limit=1, download=True, uid=1, request=None)
    async def collect():
        return [part async for part in response.body_iterator]
    payload = "".join(asyncio.run(collect()))
    assert "PRIVATE_RAW" not in payload
    assert len(payload.splitlines()) == 2  # Header does not consume the event limit.
    assert response.headers["cache-control"] == "private, no-store"


def test_historical_approval_decision_still_wins_after_expiry(tmp_path):
    import time
    tw = TraceWriter("session", trace_path=tmp_path / "trace.jsonl")
    tw.turn_start(1, "input")
    tw.approval_asked(id="approval", call_id="call", tool_name="Read", reason="test",
                      continuation_token="ct_test", expires_at=time.time() - 1)
    tw.approval_decided(id="approval", call_id="call", outcome="allowed-once")
    projection = tw.project_trajectory()
    assert projection["stats"]["approvals"]["approved"] == 1
    assert projection["stats"]["approvals"]["pending"] == 0


def test_approval_audit_event_does_not_reactivate_finished_turn(tmp_path):
    tw = TraceWriter("session", trace_path=tmp_path / "trace.jsonl")
    tw.turn_start(1, "input")
    tw.turn_end(1, "cancelled")
    tw.approval_decided(id="approval", call_id="call", outcome="rejected")
    assert tw.project_trajectory()["status"] == "cancelled"


def test_legacy_record_limit_reports_incomplete_projection(tmp_path, monkeypatch):
    from jjkingcode.core import trace
    monkeypatch.setattr(trace, "MAX_EVENTS", 2)
    path = tmp_path / "legacy.jsonl"
    records = [{"type": "session", "id": "session"}] + [
        {"seq": seq, "time": seq, "type": "turn/start", "data": {"turn": seq, "input": "private"}}
        for seq in range(1, 4)]
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    projection = TraceWriter("session", trace_path=path).project_trajectory()
    assert projection["stats"]["total_turns"] == 2
    assert projection["recording_error"] == "trace_limit_reached"


def test_trace_byte_budget_disables_recording_without_breaking_run(tmp_path):
    path = tmp_path / "trace.jsonl"
    tw = TraceWriter("session", trace_path=path, max_file_bytes=1024)
    for _ in range(30):
        tw.turn_start(1, "input")
    assert path.stat().st_size <= 1024
    assert tw.project_trajectory()["recording_error"] == "trace_limit_reached"
