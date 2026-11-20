"""Native execution and bounded readback without a live provider."""
import json
import shlex
import sys

import pytest

from jjkingcode.core import agent
from jjkingcode.common.media import MediaError
from jjkingcode.tools import registry
from jjkingcode.web import api, db
from jjkingcode.web.run_logs import RunLog
from jjkingcode.web.workspace import Workspace


def test_native_bash_can_recover_discarded_output(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(tmp_path / "web.db"))
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(tmp_path / "records"))
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(api, "_chat_sessions", {})
    db.init_db(tmp_path / "web.db")
    owner = db.repo.create_user("owner", "test-only")["id"]
    secret = "fixture-private-output-secret"
    code = f"print('中间结果'); print({secret!r}); [print('z' * 250) for _ in range(160)]"
    command = shlex.join([sys.executable, "-I", "-c", code])
    chat = api.create_chat_session({"model": "test", "permission_mode": "manual",
        "log_level": "off", "context_window": 32768, "custom_api_key": secret,
        "_allowed_tools": ["Bash", "ReadRunOutput"]}, owner)
    observed = []

    def stream(**kwargs):
        last = kwargs["messages"][-1]
        exposed = {item["name"] for item in kwargs["tool_schemas"]}
        if last["role"] == "user":
            yield agent.AssistantTurn("", [{"id": "shell", "name": "Bash", "input": {"command": command}}], 1, 1)
        elif last.get("name") == "Bash":
            observed.append(last["content"])
            assert "ReadRunOutput" in exposed
            assert "中间结果" not in last["content"]
            assert "ReadRunOutput" in last["content"]
            call_id = next(call["tool_call_id"] for call in chat.get_ui_snapshot()["tool_calls"] if call["name"] == "Bash")
            assert call_id in last["content"]
            yield agent.AssistantTurn("", [{"id": "page", "name": "ReadRunOutput", "input": {"call_id": call_id}}], 1, 1)
        else:
            observed.append(last["content"])
            page = json.loads(last["content"])
            assert "中间结果" in page["text"] and secret not in page["text"]
            assert page["more"] and page["next_cursor"] > 0
            yield agent.AssistantTurn("recovered", [], 1, 1)

    monkeypatch.setattr(agent, "stream", stream)
    subscription = chat.subscribe()
    try:
        assert chat.submit_prompt("run the fixture", request_key="readback-fixture")
        for _ in range(100):
            event = subscription.get(timeout=5)
            if event.type == "permission_request":
                assert chat.approve_permission(True, event.data["request_id"], run_id=event.data["run_id"])
            if event.type == "status" and event.data["state"] == "idle":
                break
        assert chat.get_messages()[-1]["content"] == "recovered"
        assert len(observed) == 2
    finally:
        chat.unsubscribe(subscription)
        if not chat.is_idle():
            chat.request_stop()
        if chat._agent_thread:
            chat._agent_thread.join(5)
        api.remove_chat_session(chat.session_id, owner)
        db._engine.dispose()


@pytest.fixture
def owned_log(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    db.init_db(tmp_path / "web.db")
    owner = db.repo.create_user("log-owner", "test-only")["id"]
    stranger = db.repo.create_user("log-stranger", "test-only")["id"]
    db.repo.upsert_session("session", owner, title="test", config={})
    workspace = Workspace()
    run = workspace.begin(owner, "session", "test")
    yield RunLog(workspace, owner, run["id"], {"custom_api_key": "fixture-page-secret"}), stranger
    db._engine.dispose()


def test_model_pages_preserve_utf8_and_only_read_requested_call(owned_log):
    log, stranger = owned_log
    line = '水"\\' * 950 + "\n"
    log.write("a", "stdout", line)
    log.write("b", "stdout", "NOT_THE_REQUESTED_CALL\n")
    log.write("a", "stderr", "line with fixture-page-secret\n")
    log.flush()
    cursor, output = 0, []
    for _ in range(12):
        raw = log.read_for_model("a", cursor)
        assert len(raw.encode()) <= 1500
        page = json.loads(raw)
        output.append(page["text"])
        if not page["more"]:
            break
        assert page["next_cursor"] > cursor
        cursor = page["next_cursor"]
    else:
        pytest.fail("readback did not reach the end")
    assert "".join(output) == line + "line with [hidden]\n"
    assert page["stream"] == "stderr"
    assert len(log.read()["entries"]) == 3  # Existing browser page remains intact.
    for invalid in (True, -1, 1.5, 10**13):
        with pytest.raises(MediaError):
            log.read_for_model("a", invalid)
    with pytest.raises(MediaError):
        log.read_for_model("foreign_call")
    with pytest.raises(MediaError):
        RunLog(log.workspace, stranger, log.rid)


def test_contextless_tool_is_neither_advertised_nor_executable():
    assert "ReadRunOutput" not in {item["name"] for item in registry.get_tool_schemas()}
    outcome = registry.execute_tool_outcome("ReadRunOutput", {"call_id": "a"}, {})
    assert outcome.error_code == "tool_unavailable"
