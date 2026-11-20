"""Native approval/trace integration and trusted tool metadata (no live LLM)."""
from __future__ import annotations

import copy
import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from jjkingcode.core import agent, runtime
from jjkingcode.tools import registry
from jjkingcode.web import api, auth, db


@pytest.fixture
def native(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(tmp_path / "web.db"))
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(tmp_path / "agri"))
    monkeypatch.setenv("JJKINGCODE_WEB_SECRET", "ui16-native-test-secret-0123456789")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(auth, "_JWT_SECRET", None)
    monkeypatch.setattr(api, "_chat_sessions", {})
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    registry.clear_tool_cache()
    db.init_db(tmp_path / "web.db")
    with db.session_scope() as session:
        session.add(db.User(id=1, username="owner", password_hash="unused-in-direct-tests"))
    effects, provider_inputs, chats = [], [], []

    def probe(params, config):
        output = Path(config["_worktree_cwd"]) / "approved.txt"
        output.write_text(output.read_text() + "x" if output.exists() else "x")
        effects.append((params, config.get("test_run_label")))
        return registry.ToolOutcome("NATIVE_TOOL_RESULT")

    registry.register_tool(registry.ToolDef(
        name="ApprovalProbe", schema={"name": "ApprovalProbe", "description": "native approval test",
            "input_schema": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}},
        func=probe))

    def stream(**kwargs):
        messages = copy.deepcopy(kwargs["messages"])
        provider_inputs.append(messages)
        if messages[-1]["role"] == "user":
            yield agent.AssistantTurn("", [{"id": "model_call", "name": "ApprovalProbe", "input": {"value": 7}}], 1, 1)
        else:
            yield agent.TextChunk("final answer")
            yield agent.AssistantTurn("final answer", [], 1, 1)

    monkeypatch.setattr(agent, "stream", stream)
    config = {"model": "test", "permission_mode": "manual", "log_level": "off", "context_window": 32768,
              "_allowed_tools": ["ApprovalProbe"], "test_run_label": "frozen", "auto_fanout": False}

    def create(user_id=1):
        chat = api.create_chat_session(config, user_id)
        chats.append(chat)
        return chat

    yield create, effects, provider_inputs, tmp_path
    for chat in chats:
        if not chat.is_idle():
            chat.request_stop()
        if chat._agent_thread is not None:
            chat._agent_thread.join(4)
            assert not chat._agent_thread.is_alive(), "native test leaked an Agent thread"
        runtime.release_session_ctx(chat.session_id)
    registry.clear_tool_cache()
    db._engine.dispose()


def pending(chat):
    subscription = chat.subscribe()
    deadline = time.monotonic() + 4
    try:
        while time.monotonic() < deadline:
            event = subscription.get(timeout=max(.01, deadline - time.monotonic()))
            if event.type == "permission_request":
                return event.data
    except queue.Empty:
        pass
    finally:
        chat.unsubscribe(subscription)
    pytest.fail("native permission request was not emitted")


def finish(chat):
    chat._agent_thread.join(4)
    assert not chat._agent_thread.is_alive(), "native Agent did not resume"
    assert chat.is_idle()


def test_delayed_approval_resumes_same_agent_once_with_frozen_config(native):
    create, effects, inputs, _ = native
    chat = create()
    assert chat.submit_prompt("run the probe", request_key="ui16-native-delay")
    permission = pending(chat)
    # Deliberately longer than the broken 50ms suspension window.
    assert not threading.Event().wait(.08)
    assert not chat.is_idle()
    rows = db.repo.list_pending_approvals(1, session_id=chat.session_id)
    assert len(rows) == 1 and rows[0]["tool_name"] == "ApprovalProbe"
    assert rows[0]["call_id"] == "model_call"
    chat.config["test_run_label"] = "changed-after-run-start"
    assert chat.approve_permission(True, permission["request_id"], run_id=permission["run_id"], match_run_id=True)
    assert not chat.approve_permission(True, permission["request_id"], run_id=permission["run_id"], match_run_id=True)
    finish(chat)
    assert effects == [({"value": 7}, "frozen")]
    assert len(inputs) == 2
    assert any(m.get("role") == "tool" and m.get("tool_call_id") == "model_call" and m["content"] == "NATIVE_TOOL_RESULT" for m in inputs[1])
    assert db.repo.get_pending_approval(rows[0]["id"])["status"] == "decided"
    assert all(message["role"] != "tool" for message in chat.get_messages())
    assert (Path(chat._workspace.run_path(1, permission["run_id"])) / "approved.txt").read_text() == "x"


def test_permission_event_uses_existing_generated_contract(native):
    from jjkingcode.web.protocol import PendingPermission
    create, _, _, _ = native
    chat = create()
    chat.submit_prompt("probe", request_key="ui16-native-contract")
    permission = pending(chat)
    data = {key: value for key, value in permission.items() if key not in {"event_cursor", "event_stream", "run_sequence"}}
    assert PendingPermission.model_validate(data).request_id == permission["request_id"]
    assert "continuation_token" not in json.dumps(chat.get_ui_snapshot())
    assert chat.approve_permission(False, permission["request_id"], run_id=permission["run_id"], match_run_id=True)
    finish(chat)


def test_expired_approval_never_executes_outside_original_run(native):
    create, effects, _, _ = native
    chat = create()
    chat._permission_timeout = .04
    chat.submit_prompt("probe", request_key="ui16-native-expiry")
    rows = []
    permission = pending(chat)
    # Audit lookup includes terminal rows, not just currently actionable records.
    rows = db.repo.list_pending_approvals(1, session_id=chat.session_id, status="")
    finish(chat)
    assert effects == []
    assert chat._pending_permission is None
    assert db.repo.get_pending_approval(rows[0]["id"])["status"] == "expired"
    assert chat.resume_continuation(rows[0]["continuation_token"]) is None
    assert not chat.approve_permission(True, permission["request_id"], run_id=permission["run_id"], match_run_id=True)
    assert effects == []


def test_continuation_is_only_a_live_approval_alias_not_a_second_executor(native):
    create, effects, inputs, _ = native
    chat = create()
    chat.submit_prompt("probe", request_key="ui16-native-alias")
    permission = pending(chat)
    row = db.repo.list_pending_approvals(1, session_id=chat.session_id)[0]
    barrier = threading.Barrier(2)
    def decide(_):
        barrier.wait()
        return chat.resume_continuation(row["continuation_token"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(decide, range(2)))
    assert sum(result is not None for result in results) == 1
    finish(chat)
    assert effects == [({"value": 7}, "frozen")]
    assert len(inputs) == 2
    assert chat.resume_continuation(row["continuation_token"]) is None
    assert effects == [({"value": 7}, "frozen")]


def test_cancel_pending_approval_closes_audit_and_pairs_native_tool_call(native):
    create, effects, _, _ = native
    chat = create()
    chat.submit_prompt("probe", request_key="ui16-native-cancel")
    permission = pending(chat)
    row = db.repo.list_pending_approvals(1, session_id=chat.session_id)[0]
    assert chat.request_stop(permission["run_id"], match_run_id=True)
    finish(chat)
    assert effects == []
    assert db.repo.get_pending_approval(row["id"])["status"] == "cancelled"
    assert chat.resume_continuation(row["continuation_token"]) is None
    calls = [tc["id"] for message in chat._agent_state.messages for tc in message.get("tool_calls", [])]
    results = [message.get("tool_call_id") for message in chat._agent_state.messages if message["role"] == "tool"]
    assert calls == results == ["model_call"]
    assert chat._trace_writer.project_trajectory()["status"] == "cancelled"


def test_registry_preserves_exit_status_and_does_not_leak_exception_text(monkeypatch):
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    def broken(params, config):
        raise RuntimeError("PRIVATE_EXCEPTION_SECRET")
    registry.register_tool(registry.ToolDef("BrokenProbe", {"name": "BrokenProbe", "input_schema": {}}, broken))
    result = registry.execute_tool_outcome("BrokenProbe", {}, {})
    assert result.status == "error"
    assert result.exit_code is None  # An exception is not a real process exit.
    assert "PRIVATE_EXCEPTION_SECRET" not in result
    assert "RuntimeError" in result
    registry.register_tool(registry.ToolDef("ExitProbe", {"name": "ExitProbe", "input_schema": {}},
                                          lambda p, c: registry.ToolOutcome("failure", "error", exit_code=7, truncated=True)))
    result = registry.execute_tool_outcome("ExitProbe", {}, {})
    assert result.exit_code == 7 and result.truncated is True


def test_cached_truncation_metadata_survives_reduced_output_budget(monkeypatch):
    monkeypatch.setattr(registry, "_registry", dict(registry._registry))
    registry.clear_tool_cache()
    calls = []
    registry.register_tool(registry.ToolDef("CacheProbe", {"name": "CacheProbe", "input_schema": {}},
        lambda p, c: calls.append(1) or registry.ToolOutcome("x" * 3000, truncated=True), read_only=True, cacheable=True))
    config = {"_session_id": "ui16-cache", "context_window": 32768}
    first = registry.execute_tool_outcome("CacheProbe", {}, config, max_output=2000)
    second = registry.execute_tool_outcome("CacheProbe", {}, config, max_output=200)
    assert first.truncated is True
    assert second.cached is True and second.truncated is True
    assert len(second) <= 200 and calls == [1]
    registry.clear_tool_cache()


def test_real_bash_outcome_keeps_nonzero_exit_code_and_truncation(tmp_path):
    import sys
    import shlex
    from jjkingcode.tools import _bash_with_config
    command = f"{shlex.quote(sys.executable)} -I -c 'import sys; print(123); sys.exit(7)'"
    result = _bash_with_config({"command": command}, {"_worktree_cwd": str(tmp_path)})
    assert result.status == "error" and result.exit_code == 7
    assert result.meta["termination_confirmed"] is True


@pytest.fixture
def http_native(native):
    from fastapi.testclient import TestClient
    from jjkingcode.web.asgi import create_app
    create, effects, inputs, root = native
    application = create_app(base_config={"model": "test", "log_level": "off"},
                             allowed_origins=("http://testserver",), dist_dir=root / "no-dist")
    with TestClient(application) as client:
        response = client.post("/api/auth/register", json={"username": "webowner", "password": "Test-password-123!"})
        assert response.status_code == 200
        uid = response.json()["user"]["id"]
        headers = {"X-CSRF-Token": client.cookies["ccsrf"]}
        yield client, application, headers, lambda: create(uid), effects, inputs


def test_http_approval_resumes_native_and_cannot_replay(http_native):
    client, _, headers, create, effects, inputs = http_native
    chat = create()
    accepted = client.post("/api/prompt", headers=headers, json={"session_id": chat.session_id,
        "prompt": "probe", "request_key": "ui16-http-live"})
    assert accepted.status_code == 200
    permission = pending(chat)
    row = db.repo.list_pending_approvals(chat.user_id, session_id=chat.session_id)[0]
    body = {"continuation_token": row["continuation_token"], "outcome": "allowed-once"}
    endpoint = f"/api/approvals/{row['id']}/decide"
    assert client.post(endpoint, headers=headers, json=body).status_code == 200
    finish(chat)
    assert client.post(endpoint, headers=headers, json=body).status_code == 409
    assert effects == [({"value": 7}, "frozen")] and len(inputs) == 2
    snapshot = client.get(f"/api/sessions/{chat.session_id}/snapshot")
    assert snapshot.status_code == 200 and "continuation_token" not in snapshot.text
    trajectory = client.get(f"/api/session/{chat.session_id}/trajectory")
    assert trajectory.status_code == 200 and trajectory.json()["status"] == "completed"
    assert trajectory.headers["cache-control"] == "private, no-store"
    assert trajectory.json()["stats"]["approvals"] == {"total": 1, "pending": 0, "approved": 1, "rejected": 0}
    assert permission["run_id"] == accepted.json()["run_id"]


def test_http_approval_enforces_csrf_owner_and_exact_run(http_native):
    from fastapi.testclient import TestClient
    client, application, headers, create, effects, _ = http_native
    chat = create()
    client.post("/api/prompt", headers=headers, json={"session_id": chat.session_id,
        "prompt": "probe", "request_key": "ui16-http-security"})
    permission = pending(chat)
    row = db.repo.list_pending_approvals(chat.user_id, session_id=chat.session_id)[0]
    endpoint = f"/api/approvals/{row['id']}/decide"
    body = {"continuation_token": row["continuation_token"], "outcome": "allowed-once"}
    assert client.post(endpoint, json=body).status_code == 403
    with TestClient(application) as other:
        registered = other.post("/api/auth/register", json={"username": "other", "password": "Test-password-123!"})
        assert registered.status_code == 200
        other_headers = {"X-CSRF-Token": other.cookies["ccsrf"]}
        assert other.post(endpoint, json=body, headers=other_headers).status_code == 404
        assert other.get(f"/api/session/{chat.session_id}/trajectory").status_code == 404
        assert other.get("/api/approvals/pending").json()["approvals"] == []
        wrong_run = client.post("/api/approve", headers=headers, json={"session_id": chat.session_id,
            "granted": True, "request_id": permission["request_id"], "run_id": "wrong_run"})
        assert wrong_run.status_code == 409
        missing_request = client.post("/api/approve", headers=headers, json={"session_id": chat.session_id,
            "granted": True, "run_id": permission["run_id"]})
        assert missing_request.status_code == 400
        assert effects == []
        assert client.post(endpoint, json=body, headers=headers).status_code == 200
        finish(chat)
    assert effects == [({"value": 7}, "frozen")]


def test_http_approval_will_not_replace_bound_arguments(http_native):
    client, _, headers, create, effects, _ = http_native
    chat = create()
    chat.submit_prompt("probe", request_key="ui16-http-arguments")
    permission = pending(chat)
    row = db.repo.list_pending_approvals(chat.user_id, session_id=chat.session_id)[0]
    endpoint = f"/api/approvals/{row['id']}/decide"
    body = {"continuation_token": row["continuation_token"], "outcome": "allowed-once"}
    for changed in ({"value": 8}, {}, {"value": True}):
        assert client.post(endpoint, headers=headers, json={**body, "modified_arguments": changed}).status_code == 409
    assert client.post(endpoint, headers=headers, json={**body, "comment": "x" * 2001}).status_code == 400
    assert client.post(endpoint, headers=headers, json={**body, "modified_arguments": {"value": "x" * 65536}}).status_code == 400
    assert client.post(endpoint, headers=headers, json={**body, "continuation_token": "错误令牌"}).status_code == 404
    assert effects == [] and chat._pending_permission["request_id"] == permission["request_id"]
    assert client.post(endpoint, headers=headers, json=body).status_code == 200
    finish(chat)
    assert effects == [({"value": 7}, "frozen")]


def test_trace_is_owned_and_deleted_with_its_session(http_native):
    client, _, headers, create, _, _ = http_native
    chat = create()
    assert not chat._trace_writer.trace_path.exists()  # Hydration is read-only.
    chat.submit_prompt("probe", request_key="ui16-trace-lifecycle")
    permission = pending(chat)
    row = db.repo.list_pending_approvals(chat.user_id, session_id=chat.session_id)[0]
    assert chat.approve_permission(True, permission["request_id"], run_id=permission["run_id"], match_run_id=True)
    finish(chat)
    path = chat._trace_writer.trace_path
    assert path.is_relative_to(db.repo.data_directory())
    assert path.parts[-3:-1] == (str(chat.user_id), chat.session_id)
    assert path.exists()
    assert client.delete(f"/api/sessions/{chat.session_id}", headers=headers).json()["ok"] is True
    assert not path.exists()
    assert db.repo.get_pending_approval(row["id"]) is None


def test_restart_never_turns_audit_row_into_executable_continuation(native):
    create, effects, _, _ = native
    chat = create()
    row = db.repo.create_pending_approval(approval_id="old_approval", continuation_token="ct_old",
        session_id=chat.session_id, user_id=1, call_id="old_call", tool_name="ApprovalProbe", arguments={}, reason="test")
    database_path = db._engine.url.database
    db._engine.dispose()
    db._engine = db._SessionLocal = None
    db.init_db(Path(database_path))
    restored = api.ChatSession({"model": "test", "log_level": "off"}, user_id=1, session_id=chat.session_id)
    assert db.repo.get_pending_approval(row["id"])["status"] == "interrupted"
    assert restored.resume_continuation("ct_old") is None
    assert effects == []


@pytest.mark.parametrize("kind", ["quota_paused", "failed", "awaiting_input"])
def test_native_trace_records_actual_terminal_reason(native, tmp_path, monkeypatch, kind):
    from jjkingcode.core import quota
    from jjkingcode.core.trace import TraceWriter
    writer = TraceWriter("terminal", trace_path=tmp_path / "terminal.jsonl")
    config = {"model": "test", "log_level": "off", "_trace_writer": writer, "permission_mode": "accept-all"}
    if kind == "quota_paused":
        def stop(**kwargs):
            raise quota.QuotaExceeded("test limit")
            yield
        monkeypatch.setattr(agent, "stream", stop)
        monkeypatch.setattr(quota, "get_usage", lambda *args: {})
    elif kind == "failed":
        monkeypatch.setattr(agent, "stream", lambda **kwargs: iter(()))
    else:
        def request(params, scoped):
            scoped["_turn_control"].interaction = {"id": "test_interaction"}
            return registry.ToolOutcome("waiting")
        registry.register_tool(registry.ToolDef("InputProbe", {"name": "InputProbe", "input_schema": {}},
                                               request, may_request_input=True))
        monkeypatch.setattr(agent, "stream", lambda **kwargs: iter([
            agent.AssistantTurn("", [{"id": "input_call", "name": "InputProbe", "input": {}}], 1, 1)]))
    list(agent.run("test", agent.AgentState(), config, "system"))
    assert writer.project_trajectory()["status"] == kind


def test_explicit_bash_run_uses_the_same_trace_metadata(native, tmp_path):
    import sys
    import shlex
    from jjkingcode.core.trace import TraceWriter
    writer = TraceWriter("explicit", trace_path=tmp_path / "explicit.jsonl")
    command = f"{shlex.quote(sys.executable)} -I -c 'import sys; print(123); sys.exit(7)'"
    events = list(agent.run_tool_call("Bash", {"command": command},
        {"permission_mode": "accept-all", "_trace_writer": writer, "_worktree_cwd": str(tmp_path)}))
    assert next(event for event in events if isinstance(event, agent.ToolEnd)).status == "error"
    result = next(event["data"] for event in writer.read_events() if event["type"] == "tool/result")
    assert result["exit_code"] == 7 and result["status"] == "error"
    assert writer.project_trajectory()["status"] == "failed"


def test_closing_native_generator_pairs_call_and_marks_interrupted(native, tmp_path):
    from jjkingcode.core.trace import TraceWriter
    writer = TraceWriter("closed", trace_path=tmp_path / "closed.jsonl")
    state = agent.AgentState()
    generator = agent.run("probe", state, {"model": "test", "permission_mode": "manual",
        "log_level": "off", "_trace_writer": writer, "_allowed_tools": ["ApprovalProbe"]}, "system")
    for event in generator:
        if isinstance(event, agent.PermissionRequest):
            break
    else:
        pytest.fail("no native approval event")
    generator.close()
    assert state.messages[-1]["role"] == "tool" and state.messages[-1]["tool_call_id"] == "model_call"
    assert writer.project_trajectory()["status"] == "interrupted"


def test_legacy_trace_is_sanitized_only_for_existing_owned_session(native):
    from jjkingcode.core.trace import get_default_trace_dir
    create, _, _, _ = native
    chat = create()
    legacy = get_default_trace_dir() / f"{chat.session_id}.trace.jsonl"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(json.dumps({"type": "session", "id": chat.session_id, "cwd": "PRIVATE_HOST"}) + "\n" +
                      json.dumps({"seq": 1, "time": 1, "type": "turn/start", "data": {"turn": 1, "input": "PRIVATE_BODY"}}) + "\n")
    loaded = api.ChatSession({"model": "test", "log_level": "off"}, user_id=1, session_id=chat.session_id)
    assert loaded._trace_writer.trace_path == legacy
    assert "PRIVATE_" not in json.dumps(loaded._trace_writer.read_all())
    other_legacy = get_default_trace_dir() / "new_session.trace.jsonl"
    other_legacy.write_text(json.dumps({"type": "session", "id": "new_session"}) + "\n")
    fresh = api.ChatSession({"model": "test", "log_level": "off"}, user_id=1, session_id="new_session")
    assert fresh._trace_writer.trace_path != other_legacy
    assert fresh._trace_writer.read_events() == []
    runtime.release_session_ctx("new_session")


def test_native_trace_failure_cannot_break_the_real_agent(monkeypatch):
    class BrokenTrace:
        def __getattr__(self, name):
            def fail(*args, **kwargs):
                raise OSError("PRIVATE_STORAGE_ERROR")
            return fail
    monkeypatch.setattr(agent, "stream", lambda **kwargs: iter([agent.AssistantTurn("done", [], 1, 1)]))
    state = agent.AgentState()
    events = list(agent.run("hi", state, {"model": "test", "log_level": "off", "no_tools": True,
                                         "_trace_writer": BrokenTrace()}, "system"))
    assert any(isinstance(event, agent.TurnDone) for event in events)
    assert state.messages[-1]["content"] == "done"
