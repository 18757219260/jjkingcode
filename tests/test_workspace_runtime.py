from __future__ import annotations

import json
from pathlib import Path
import time
import uuid

import pytest

from jjkingcode.core import agent
from jjkingcode.core import runtime
from jjkingcode.common.media import MediaError
from jjkingcode.web import api, db, attachment_routes, platform_routes
from jjkingcode.web.attachments import AttachmentStore
from jjkingcode.web.run_logs import RunLog


@pytest.fixture
def execution(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(home / "agri"))
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    db.init_db(tmp_path / "web.db")
    uid = db.repo.create_user("execution-owner", "fixture")["id"]
    visitor = db.repo.create_user("execution-visitor", "fixture")["id"]
    chat = api.create_chat_session({"permission_mode": "manual", "tool_profile": "standard",
                                   "custom_api_key": "fixture-console-secret-123"}, uid)
    store = chat._workspace
    source = store.begin(uid, chat.session_id, "Prepared script")
    db.repo.set_run_outcome(uid, source["id"], termination_confirmed=True)
    store.event(uid, source["id"], "run_status", {"state": "completed"}, status="completed")
    monkeypatch.setattr(agent, "stream", lambda *a, **k: pytest.fail("File execution must not invoke an LLM"))
    yield chat, store, source, visitor
    if not chat.is_idle():
        chat.request_stop()
    if chat._agent_thread:
        chat._agent_thread.join(timeout=8)
    if chat.is_idle():
        api.remove_chat_session(chat.session_id, uid)
    runtime.release_session_ctx(chat.session_id)
    db._engine.dispose()


def body(file, **changes):
    return {"path": file["path"], "runtime": "python", "args": [], "include_paths": [file["path"]],
            "sha256": file["sha256"], "timeout": 10, "request_key": uuid.uuid4().hex, **changes}


def permission(chat, events):
    while True:
        event = events.get(timeout=5)
        if event.type == "permission_request":
            return event.data["request_id"]


def finish(chat):
    chat._agent_thread.join(timeout=10)
    assert not chat._agent_thread.is_alive()
    assert chat.is_idle()


def test_owned_script_manual_approval_live_output_and_idempotent_submission(execution):
    chat, store, source, visitor = execution
    file = store.save_file(chat.user_id, source["id"], "main.py",
        "import time\nfrom pathlib import Path\nprint('started', flush=True)\ntime.sleep(1)\nPath('summary.csv').write_text('group,value\\nA,42\\n')\nprint('finished')\n", None)
    events = chat.subscribe()
    payload = body(file)
    accepted = chat.submit_file_run(source["id"], payload)
    rid = accepted["run_id"]
    approval = permission(chat, events)
    assert chat.active_run_state()["pending_permission"]["request_id"] == approval
    assert chat.submit_file_run(source["id"], payload)["run_id"] == rid
    root = store.run_path(chat.user_id, rid)
    assert not (root / "summary.csv").exists()
    chat.unsubscribe(events)  # Disconnecting a browser must not cancel its worker.
    assert not chat.approve_permission(True, "stale-request")
    assert chat.approve_permission(True, approval)
    saw_live_output = False
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        page = RunLog(store, chat.user_id, rid).read()
        if any("started" in item["text"] for item in page["entries"]):
            saw_live_output = not chat.is_idle()
            break
        time.sleep(.02)
    assert saw_live_output
    finish(chat)
    result = store.get_run(chat.user_id, rid)
    assert result["status"] == "completed" and result["exit_code"] == 0
    assert result["parent_run_id"] == source["id"]
    assert result["input_manifest"][0]["sha256"] == file["sha256"]
    assert (root / "summary.csv").read_text() == "group,value\nA,42\n"
    assert not (Path(source["workspace"]) / "summary.csv").exists()
    assert "fixture-console-secret" not in json.dumps(db.repo.get_run_request(chat.user_id, rid))
    output = store.read_file(chat.user_id, rid, "summary.csv")
    artifact = store.publish_file(chat.user_id, rid, "summary.csv", output["sha256"])
    assert store.preview(chat.user_id, artifact["id"])["rows"] == [["A", "42"]]
    with pytest.raises(MediaError):
        store.read_file(visitor, rid, "summary.csv")


def test_denial_does_not_start_script_and_busy_session_cannot_be_deleted(execution):
    chat, store, source, visitor = execution
    file = store.save_file(chat.user_id, source["id"], "main.py", "from pathlib import Path\nPath('started').touch()\n", None)
    events = chat.subscribe()
    rid = chat.submit_file_run(source["id"], body(file))["run_id"]
    request_id = permission(chat, events)
    with pytest.raises(MediaError, match="仍在运行"):
        api.remove_chat_session(chat.session_id, chat.user_id)
    assert api.remove_chat_session(chat.session_id, visitor) is False
    assert api.get_chat_session(chat.session_id, chat.user_id) is chat
    assert chat.approve_permission(False, request_id)
    finish(chat)
    assert store.get_run(chat.user_id, rid)["status"] == "cancelled"
    assert not (store.run_path(chat.user_id, rid) / "started").exists()
    chat.unsubscribe(events)


def test_file_retry_uses_original_snapshot_not_edited_workspace(execution):
    chat, store, source, _ = execution
    chat.config["permission_mode"] = "accept-all"
    original = "from pathlib import Path\nPath('value.txt').write_text('original')\n"
    changed = "from pathlib import Path\nPath('value.txt').write_text('edited')\n"
    file = store.save_file(chat.user_id, source["id"], "main.py", original, None)
    first = chat.submit_file_run(source["id"], body(file))["run_id"]
    finish(chat)
    edited = store.save_file(chat.user_id, first, "main.py", changed, file["sha256"])
    retry = chat.retry_run(first, {"request_key": uuid.uuid4().hex})["run_id"]
    finish(chat)
    assert store.read_file(chat.user_id, retry, "value.txt")["text"] == "original"
    assert store.get_run(chat.user_id, retry)["parent_run_id"] == first
    updated = chat.submit_file_run(first, body(edited))["run_id"]
    finish(chat)
    assert store.read_file(chat.user_id, updated, "value.txt")["text"] == "edited"


@pytest.mark.parametrize("runtime_name,filename,program,output", [
    ("python", "args.py", "import json,sys\nfrom pathlib import Path\nPath('args.txt').write_text(sys.argv[1])\n", "args.txt"),
    ("node", "args.js", "require('fs').writeFileSync('args.txt', process.argv[2]); console.log('node-ready');\n", "args.txt"),
    ("shell", "args.sh", "printf '%s' \"$1\" > args.txt\nprintf 'shell-ready\\n'\n", "args.txt"),
])
def test_installed_runtimes_keep_arguments_literal(execution, runtime_name, filename, program, output):
    from jjkingcode.web.run_requests import runtime_catalog
    available = next(item["available"] for item in runtime_catalog() if item["name"] == runtime_name)
    if not available:
        pytest.skip(f"{runtime_name} is not installed")
    chat, store, source, _ = execution
    chat.config["permission_mode"] = "accept-all"
    file = store.save_file(chat.user_id, source["id"], filename, program, None)
    value = "literal; echo should-not-be-a-command"
    rid = chat.submit_file_run(source["id"], body(file, runtime=runtime_name, args=[value]))["run_id"]
    finish(chat)
    assert store.get_run(chat.user_id, rid)["status"] == "completed"
    assert store.read_file(chat.user_id, rid, output)["text"] == value


def test_nonzero_exit_and_profile_disabling_are_real_failures(execution):
    chat, store, source, _ = execution
    file = store.save_file(chat.user_id, source["id"], "main.py", "import sys\nprint('specific failure', file=sys.stderr)\nsys.exit(7)\n", None)
    chat.config["permission_mode"] = "accept-all"
    rid = chat.submit_file_run(source["id"], body(file))["run_id"]
    finish(chat)
    run = store.get_run(chat.user_id, rid)
    assert run["status"] == "failed" and run["exit_code"] == 7
    assert any(item["stream"] == "stderr" and "specific failure" in item["text"] for item in RunLog(store, chat.user_id, rid).read()["entries"])
    for changes in ({"disabled_tools": ["Bash"]}, {"permission_mode": "plan"}, {"shell_policy": "deny"}):
        previous = dict(chat.config)
        chat.config.update(changes)
        with pytest.raises(MediaError, match="不允许"):
            chat.submit_file_run(source["id"], body(file))
        chat.config = previous


def test_cancelling_owned_execution_prevents_late_file(execution):
    chat, store, source, _ = execution
    chat.config["permission_mode"] = "accept-all"
    file = store.save_file(chat.user_id, source["id"], "main.py", "import time\nfrom pathlib import Path\nprint('ready', flush=True)\ntime.sleep(10)\nPath('late.txt').touch()\n", None)
    rid = chat.submit_file_run(source["id"], body(file, timeout=20))["run_id"]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if RunLog(store, chat.user_id, rid).read()["entries"]:
            break
        time.sleep(.02)
    assert chat.request_stop(rid)
    finish(chat)
    result = store.get_run(chat.user_id, rid)
    assert result["status"] == "cancelled" and result["termination_confirmed"]
    assert "late.txt" not in {entry["name"] for entry in store.list_files(chat.user_id, rid)["entries"]}


def test_agent_retry_checks_attachment_review_version(execution, tmp_path, monkeypatch):
    chat, store, _, _ = execution
    attachments = AttachmentStore(tmp_path / "input-attachments.db")
    item = attachments.save(str(chat.user_id), chat.session_id, "input.txt", "text/plain", b"original input")["attachment"]
    monkeypatch.setattr(attachment_routes, "get_attachments", lambda: attachments)
    monkeypatch.setattr(chat, "_run_agent", lambda _: None)
    key = uuid.uuid4().hex
    assert chat.submit_prompt("Read this attachment", [item["id"]], request_key=key)
    finish(chat)
    rid = chat.accepted_run_id(key)
    assert db.repo.get_run_request(chat.user_id, rid)["prompt"] == "Read this attachment"
    attachments.set_transcript(str(chat.user_id), item["id"], "reviewed new input")
    with pytest.raises(MediaError, match="版本已变化"):
        chat.retry_run(rid, {"request_key": uuid.uuid4().hex})


def test_event_resume_replays_only_unseen_events_from_live_instance(execution):
    chat, _, _, _ = execution
    chat._broadcast(api.ChatEvent("text_chunk", {"text": "first"}))
    first = chat.subscribe()
    event = first.get(timeout=1)
    chat.unsubscribe(first)
    chat._broadcast(api.ChatEvent("text_chunk", {"text": "second"}))
    resumed = chat.subscribe(after_cursor=event.data["event_cursor"], event_stream=event.data["event_stream"])
    assert resumed.get(timeout=1).data["text"] == "second"
    assert resumed.empty()
    chat.unsubscribe(resumed)
    different = chat.subscribe(after_cursor=999999, event_stream="different-instance")
    assert different.get(timeout=1).data["text"] == "first"
    chat.unsubscribe(different)


def test_files_http_put_obeys_csrf_and_owner(execution):
    from test_farmer_web import request as http_request
    from jjkingcode.web import auth
    chat, store, source, visitor = execution
    token = auth.issue_token(chat.user_id, "execution-owner")
    csrf = "file-csrf-token"
    url = f"/api/runs/{source['id']}/file"
    payload = json.dumps({"path": "manual.py", "text": "print(42)\n", "sha256": None}).encode()
    assert http_request(url, method="PUT", headers=f"Cookie: ccjwt={token}\r\n", body=payload).startswith(b"HTTP/1.1 403")
    response = http_request(url, method="PUT", headers=f"Cookie: ccjwt={token}; ccsrf={csrf}\r\nX-CSRF-Token: {csrf}\r\n", body=payload)
    assert response.startswith(b"HTTP/1.1 200"), response
    outsider = auth.issue_token(visitor, "execution-visitor")
    response = http_request(f"/api/runs/{source['id']}/files", headers=f"Cookie: ccjwt={outsider}\r\n")
    assert response.startswith(b"HTTP/1.1 404")
    assert store.read_file(chat.user_id, source["id"], "manual.py")["text"] == "print(42)\n"
