"""Session file lifecycle, immutable references and native read integration."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import uuid

import pytest
from fastapi.testclient import TestClient

from test_fastapi_web import web_app, register, new_session
from test_web_uploads import create, send_all, finish
from jjkingcode.core import agent
from jjkingcode.tools import registry as tool_registry
from jjkingcode.common.media import MediaError
from jjkingcode.web.uploads import CHUNK_BYTES
from jjkingcode.web import api, db
from jjkingcode.web.protocol import FileReference
from jjkingcode.web.session_files import SessionFiles
from jjkingcode.web.workspace import Workspace


@pytest.fixture
def file_app(web_app):
    client, app, root = web_app
    user, headers = register(client)
    sid = new_session(client, headers)
    return client, app, root, user["id"], sid, headers


def upload_data(fixture, content=b"native-file-fact", name="sample.txt"):
    client, _, _, _, sid, headers = fixture
    intent, _ = create(client, sid, headers, content, name=name, mime="application/octet-stream", kind="data")
    send_all(client, intent, content, headers)
    result = finish(client, intent["id"], headers)
    assert result.status_code == 200, result.text
    asset = result.json()["asset"]
    return {"kind": "data", "id": asset["id"], "sha256": asset["sha256"]}


def ended_run(fixture, *, layout="session", content=b"result original"):
    _, _, _, uid, sid, _ = fixture
    store = Workspace()
    run = store.begin(uid, sid, "File source", workspace_layout=layout)
    db.repo.append_run_event(uid, run["id"], "run_status", {"state": "running"}, status="running")
    config = {"_command_surface": "web", "_authenticated_user_id": uid, "_session_id": sid}
    store.configure(config, run)
    (Path(run["workspace"]) / "result.txt").write_bytes(content)
    artifact = store.publish(config, "result.txt")
    db.repo.set_run_outcome(uid, run["id"], termination_confirmed=True)
    db.repo.append_run_event(uid, run["id"], "run_status", {"state": "completed"}, status="completed")
    return store, run, artifact


def wait_chat(chat):
    chat._agent_thread.join(timeout=8)
    assert not chat._agent_thread.is_alive() and chat.is_idle()


def test_session_creation_initializes_private_role_directories(file_app):
    _, _, _, uid, sid, _ = file_app
    root = Workspace().base / "sessions" / str(uid) / sid
    assert {path.name for path in root.iterdir()} == {"skill_inputs", "skill_outputs", "artifacts"}
    assert all(path.stat().st_mode & 0o777 == 0o700 for path in root.iterdir())


@pytest.mark.parametrize("layout", ["legacy", "session"])
def test_new_and_legacy_runs_and_artifacts_are_readable_without_moving_files(file_app, layout):
    client, _, _, uid, sid, _ = file_app
    store, run, artifact = ended_run(file_app, layout=layout)
    expected = store.base / "workspaces" / str(uid) / sid / run["id"] if layout == "legacy" else \
        store.base / "sessions" / str(uid) / sid / "skill_outputs" / run["id"]
    assert store.run_path(uid, run["id"]) == expected
    assert expected.is_dir() and (expected / "result.txt").read_bytes() == b"result original"
    assert store.artifact(uid, artifact["id"], read=True)["data"] == b"result original"
    assert "_storage_layout" not in store.artifact(uid, artifact["id"])["metadata"]
    if layout == "session":
        assert list((store.base / "sessions" / str(uid) / sid / "artifacts").glob("*.bin"))
    listing = client.get(f"/api/session-files/{sid}", params={"path": "artifacts"}).json()
    entry = next(item for item in listing["entries"] if item["artifact_id"] == artifact["id"])
    assert entry["reference"]["sha256"] == hashlib.sha256(b"result original").hexdigest()
    download = client.get(f"/api/session-files/{sid}/download", params={"path": entry["path"]})
    assert download.status_code == 200 and download.content == b"result original"
    assert expected.is_dir()


def test_dual_space_browser_never_exposes_host_paths_or_model_history(file_app):
    client, _, _, uid, sid, _ = file_app
    reference = upload_data(file_app)
    chat = api.get_chat_session(sid, uid)
    chat._append_msg({"role": "user", "content": "公开短消息"}, model_content="PRIVATE_MODEL_ONLY")
    root = client.get(f"/api/session-files/{sid}").json()
    assert {item["name"] for item in root["entries"]} == {"skill_inputs", "skill_outputs", "artifacts", "messages.jsonl"}
    assert str(Workspace().base) not in json.dumps(root)
    uploads = client.get(f"/api/session-files/{sid}", params={"space": "uploads"}).json()
    assert uploads["entries"][0]["reference"] == reference
    document = client.get(f"/api/session-files/{sid}/file", params={"space": "uploads", "path": reference["id"]}).json()
    assert document["text"] == "native-file-fact" and document["truncated"] is False
    history = client.get(f"/api/session-files/{sid}/download", params={"path": "messages.jsonl"})
    assert history.status_code == 200 and "PRIVATE_MODEL_ONLY" not in history.text
    assert json.loads(history.text.splitlines()[0])["content"] == "公开短消息"


def test_pin_is_an_immutable_versioned_input_not_a_copy_per_retry(file_app):
    client, _, _, uid, sid, _ = file_app
    reference = FileReference.model_validate(upload_data(file_app))
    files = SessionFiles()
    first = files.pin(uid, sid, reference)
    second = files.pin(uid, sid, reference)
    assert first["id"] == second["id"]
    assert Path(first["path"]).read_bytes() == b"native-file-fact"
    assert Path(first["path"]).stat().st_mode & 0o777 == 0o400
    assert Path(first["path"]).parent.name == "skill_inputs"
    assert db.repo.session_input_usage(uid, sid)["files"] == 1
    entries = client.get(f"/api/session-files/{sid}", params={"path": "skill_inputs"}).json()["entries"]
    assert entries[0]["reference"]["id"] == first["id"]
    assert client.get(f'/api/data-assets/{first["id"]}/download').content == b"native-file-fact"
    source_of_input = FileReference(kind="data", id=first["id"], sha256=first["sha256"])
    assert files.pin(uid, sid, source_of_input)["id"] == first["id"]


def test_file_only_prompt_native_read_private_context_and_v2_retry(file_app, monkeypatch):
    client, _, _, uid, sid, headers = file_app
    reference = upload_data(file_app)
    seen, rounds = [], {}
    def stream(model, system, messages, tool_schemas, config):
        seen.append({"files": config["_input_files"], "config": dict(config), "messages": messages[:]})
        rid = config["_web_run_id"]
        rounds[rid] = rounds.get(rid, 0) + 1
        last_user = [message for message in messages if message["role"] == "user"][-1]["content"]
        if rounds[rid] == 1:
            path = config["_input_files"][-1]["path"]
            assert path in last_user and reference["sha256"] in last_user
            yield agent.AssistantTurn(text="", tool_calls=[{"id": "read-input", "name": "Read", "input": {"file_path": path}}], in_tokens=1, out_tokens=1)
        else:
            assert "native-file-fact" in json.dumps(messages, ensure_ascii=False)
            yield agent.TextChunk("已由原生工具读取版本输入。")
            yield agent.AssistantTurn(text="已由原生工具读取版本输入。", tool_calls=[], in_tokens=1, out_tokens=1)
    monkeypatch.setattr(agent, "stream", stream)
    response = client.post("/api/prompt", headers=headers, json={"session_id": sid, "prompt": "", "file_refs": [reference], "request_key": "file-only-original-key"})
    assert response.status_code == 200, response.text
    rid = response.json()["run_id"]
    chat = api.get_chat_session(sid, uid)
    wait_chat(chat)
    assert db.repo.get_run_info(uid, rid)["status"] == "completed"
    request = db.repo.get_run_request(uid, rid)
    assert request["version"] == 2 and request["file_refs"] == [reference]
    assert db.repo.get_run_info(uid, rid)["retryable"] is True
    public = client.get(f"/api/sessions/{sid}").json()["messages"]
    assert public[0]["content"] == "请处理所选资料文件。\n\n资料：sample.txt"
    assert "skill_inputs" not in public[0]["content"] and "native-file-fact" not in public[0]["content"]
    input_path = Path(seen[0]["files"][-1]["path"])
    assert str(input_path.parent) in seen[0]["config"]["_readonly_roots"]
    write = tool_registry.get_tool("Write")
    assert write is not None
    from jjkingcode.tools.security import _check_path_allowed
    denied = _check_path_allowed(str(input_path), seen[0]["config"], read_only=False)
    assert isinstance(denied, str) and denied
    assert write.func({"file_path": str(input_path), "content": "overwrite attempt"}, seen[0]["config"]) == denied
    assert input_path.read_bytes() == b"native-file-fact"
    retry = client.post(f"/api/runs/{rid}/retry", headers=headers, json={"request_key": "file-only-retry-key"})
    assert retry.status_code == 200, retry.text
    wait_chat(chat)
    assert db.repo.get_run_info(uid, retry.json()["run_id"])["status"] == "completed"
    assert db.repo.session_input_usage(uid, sid)["files"] == 1


def test_same_text_and_key_with_different_files_conflicts_before_pinning(file_app):
    client, _, _, uid, sid, headers = file_app
    first = upload_data(file_app, b"first", "first.txt")
    second = upload_data(file_app, b"second", "second.txt")
    body = {"session_id": sid, "prompt": "读取资料", "request_key": "same-file-request-key", "file_refs": [first]}
    assert client.post("/api/prompt", headers=headers, json=body).status_code == 200
    wait_chat(api.get_chat_session(sid, uid))
    assert client.post("/api/prompt", headers=headers, json={**body, "file_refs": [second]}).status_code == 409
    assert db.repo.session_input_usage(uid, sid)["files"] == 1
    assert client.post("/api/prompt", headers=headers, json={**body, "request_key": "new-request-key", "file_refs": [{**second, "sha256": "0" * 64}]}).status_code == 409


def test_file_import_is_new_owned_work_file_not_script_execution_or_overwrite(file_app):
    client, _, _, uid, sid, headers = file_app
    reference = upload_data(file_app, b"print('offline only')\n", "uploaded.py")
    store, run, _ = ended_run(file_app)
    endpoint = f'/api/session-files/{sid}/import/{run["id"]}'
    payload = {"reference": reference, "path": "code/uploaded.py"}
    response = client.post(endpoint, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    assert (store.run_path(uid, run["id"]) / "code/uploaded.py").read_bytes() == b"print('offline only')\n"
    assert client.post(endpoint, headers=headers, json=payload).status_code == 409
    assert len(db.repo.list_runs(uid, sid)) == 1
    assert client.post(endpoint, json=payload).status_code == 403


def test_legacy_v1_prompt_request_and_retry_stay_v1_when_no_files_are_referenced(file_app):
    client, _, _, uid, sid, headers = file_app
    response = client.post("/api/prompt", headers=headers, json={"session_id": sid, "prompt": "plain task", "request_key": "legacy-prompt-request"})
    wait_chat(api.get_chat_session(sid, uid))
    request = db.repo.get_run_request(uid, response.json()["run_id"])
    assert request == {"version": 1, "kind": "agent", "prompt": "plain task", "skill_name": None, "attachments": []}


def test_foreign_owner_and_arbitrary_paths_cannot_be_read_or_cited(file_app):
    client, app, _, _, sid, headers = file_app
    reference = upload_data(file_app)
    for path in ("../web.db", "/etc/passwd", "skill_inputs/../../web.db", "unknown/path"):
        response = client.get(f"/api/session-files/{sid}/file", params={"path": path})
        assert response.status_code in {403, 404}
    visitor = TestClient(app)
    try:
        _, vh = register(visitor, "filevisitor")
        vsid = new_session(visitor, vh)
        assert visitor.get(f"/api/session-files/{sid}").status_code == 404
        assert visitor.post("/api/prompt", headers=vh, json={"session_id": vsid, "prompt": "read", "file_refs": [reference]}).status_code == 404
        assert visitor.get(f"/api/session-files/{vsid}", params={"space": "uploads"}).json()["entries"] == []
    finally:
        visitor.close()


def test_preview_is_explicitly_truncated_and_does_not_execute_html(file_app):
    client, _, _, _, sid, _ = file_app
    reference = upload_data(file_app, b"<script>window.__xss = true</script>\n" + b"x" * (260 * 1024), "large.html")
    response = client.get(f"/api/session-files/{sid}/file", params={"space": "uploads", "path": reference["id"]})
    assert response.status_code == 200
    document = response.json()
    assert document["truncated"] is True and "256" in document["reason"]
    assert document["text"].startswith("<script>") and len(document["text"]) <= 256 * 1024
    assert response.headers["content-type"].startswith("application/json")


def test_upload_pool_lists_original_attachments_without_bypassing_review(file_app):
    client, app, _, uid, sid, headers = file_app
    content = b"synthetic audio transport, not a recognition result"
    intent, _ = create(client, sid, headers, content, name="sample.wav", mime="audio/wav", kind="media")
    send_all(client, intent, content, headers)
    aid = finish(client, intent["id"], headers).json()["attachment"]["id"]
    pool = client.get(f"/api/session-files/{sid}", params={"space": "uploads"}).json()
    entry = next(item for item in pool["entries"] if item["attachment_id"] == aid)
    assert entry["source"] == "attachment" and entry["reference"] is None and entry["session_id"] == sid
    raw = client.get(f"/api/session-files/{sid}/download", params={"space": "uploads", "path": entry["path"]})
    assert raw.status_code == 200 and raw.content == content
    assert client.post("/api/prompt", headers=headers, json={"session_id": sid, "prompt": "read",
        "file_refs": [{"kind": "attachment", "id": aid, "sha256": hashlib.sha256(content).hexdigest()}]}).status_code == 400
    assert db.repo.session_input_usage(uid, sid)["files"] == 0
    assert db.repo.list_runs(uid, sid) == []
    visitor = TestClient(app)
    try:
        _, vh = register(visitor, "poolvisitor")
        vsid = new_session(visitor, vh)
        assert visitor.get(f"/api/session-files/{vsid}", params={"space": "uploads"}).json()["entries"] == []
        assert visitor.get(f"/api/session-files/{vsid}/download", params={"space": "uploads", "path": entry["path"]}).status_code == 404
    finally:
        visitor.close()


def test_legacy_attachment_copies_are_visible_in_the_session_input_view(file_app):
    client, _, _, uid, sid, headers = file_app
    content = b"owned original attachment"
    intent, _ = create(client, sid, headers, content, name="note.txt", mime="text/plain")
    send_all(client, intent, content, headers)
    aid = finish(client, intent["id"], headers).json()["attachment"]["id"]
    result = client.post("/api/prompt", headers=headers, json={"session_id": sid, "prompt": "读取附件", "attachment_ids": [aid]})
    assert result.status_code == 200
    wait_chat(api.get_chat_session(sid, uid))
    rid = result.json()["run_id"]
    directory = f"skill_inputs/attachments/{rid}"
    listing = client.get(f"/api/session-files/{sid}", params={"path": directory}).json()
    entry = next(item for item in listing["entries"] if item["name"].endswith("note.txt"))
    assert entry["reference"] is None
    assert client.get(f"/api/session-files/{sid}/download", params={"path": entry["path"]}).content == content
    assert db.repo.get_run_request(uid, rid)["version"] == 1


def test_deleting_source_session_preserves_owned_upload_but_disables_attachment_navigation(file_app):
    client, _, _, _, sid, headers = file_app
    intent, _ = create(client, sid, headers, b"owned upload", name="note.txt", mime="text/plain")
    send_all(client, intent, b"owned upload", headers)
    aid = finish(client, intent["id"], headers).json()["attachment"]["id"]
    assert client.delete(f"/api/sessions/{sid}", headers=headers).status_code == 200
    new_sid = new_session(client, headers)
    pool = client.get(f"/api/session-files/{new_sid}", params={"space": "uploads"}).json()
    entry = next(item for item in pool["entries"] if item["attachment_id"] == aid)
    assert entry["session_id"] is None and entry["reference"] is None
    assert client.get(f"/api/session-files/{new_sid}/download", params={"space": "uploads", "path": entry["path"]}).content == b"owned upload"


@pytest.mark.parametrize("stop_at", [1, 3])
def test_pin_cancellation_before_or_during_copy_leaves_no_input(file_app, stop_at):
    _, _, _, uid, sid, _ = file_app
    reference = FileReference.model_validate(upload_data(file_app, b"x" * (CHUNK_BYTES + 1)))
    files = SessionFiles()
    calls = 0
    def cancelled():
        nonlocal calls
        calls += 1
        return calls >= stop_at
    with pytest.raises(MediaError) as error:
        files.pin(uid, sid, reference, cancelled=cancelled)
    assert error.value.code == "input_cancelled"
    assert db.repo.session_input_usage(uid, sid)["files"] == 0
    assert list((files.ensure(uid, sid) / "skill_inputs").iterdir()) == []


def test_corrupted_existing_input_is_rejected_not_reused_or_duplicated(file_app):
    _, _, _, uid, sid, _ = file_app
    reference = FileReference.model_validate(upload_data(file_app))
    files = SessionFiles()
    pinned = files.pin(uid, sid, reference)
    path = Path(pinned["path"])
    path.chmod(0o600)
    path.write_bytes(b"x" * pinned["size_bytes"])
    with pytest.raises(MediaError):
        files.pin(uid, sid, reference)
    assert db.repo.session_input_usage(uid, sid)["files"] == 1
    assert list(path.parent.iterdir()) == [path]


def test_cancelled_file_initialization_persists_terminal_status_and_releases_chat(file_app, monkeypatch):
    client, _, _, uid, sid, headers = file_app
    reference = upload_data(file_app)
    chat = api.get_chat_session(sid, uid)
    def cancel_pin(self, owner, session_id, references, *, cancelled=None):
        assert owner == uid and session_id == sid
        chat._cancel_event.set()
        raise MediaError("任务已停止，未创建文件输入", code="input_cancelled", status=409)
    monkeypatch.setattr(SessionFiles, "pin_all", cancel_pin)
    response = client.post("/api/prompt", headers=headers, json={"session_id": sid, "prompt": "读取资料",
        "file_refs": [reference], "request_key": "cancel-file-initialization"})
    assert response.status_code == 409, response.text
    runs = db.repo.list_runs(uid, sid)
    assert len(runs) == 1 and runs[0]["status"] == "cancelled"
    assert Workspace().owned_run(uid, runs[0]["id"])["editable"] is True
    assert chat.is_idle() and chat._active_run is None
    assert db.repo.session_input_usage(uid, sid)["files"] == 0


def test_import_rejects_target_run_from_another_owned_session(file_app):
    client, _, _, _, _, headers = file_app
    reference = upload_data(file_app)
    store, run, _ = ended_run(file_app)
    other_sid = new_session(client, headers)
    response = client.post(f'/api/session-files/{other_sid}/import/{run["id"]}', headers=headers,
        json={"reference": reference, "path": "foreign-session-copy.txt"})
    assert response.status_code == 404, response.text
    assert not (Path(run["workspace"]) / "foreign-session-copy.txt").exists()
