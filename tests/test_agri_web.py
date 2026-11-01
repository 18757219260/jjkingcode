from __future__ import annotations

import atexit
import base64
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import threading
from types import SimpleNamespace

import pytest


_TEST_HOME = Path(tempfile.mkdtemp(prefix="agri-web-tests-"))
os.environ["HOME"] = str(_TEST_HOME)
os.environ["USERPROFILE"] = str(_TEST_HOME)
os.environ["JJKINGCODE_WEB_DB"] = str(_TEST_HOME / "web.db")
os.environ["JJKINGCODE_WEB_SECRET"] = secrets.token_urlsafe(40)
os.environ["JJKINGCODE_AGRI_DIR"] = str(_TEST_HOME / "agri")
atexit.register(shutil.rmtree, _TEST_HOME, ignore_errors=True)

from jjkingcode.web import agri_routes, api, auth, db
from jjkingcode.tools import registry as tool_registry
from asgi_http import request


def status(response):
    return response.split(b"\r\n", 1)[0].decode()


def response_json(response):
    return json.loads(response.split(b"\r\n\r\n", 1)[1])


@pytest.fixture
def web(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    home = tmp_path / "home"
    directory = home / ".jjkingcode/skills"
    directory.mkdir(parents=True)
    for name in ("agri_structed",):
        (directory / name).symlink_to(root / name, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("JJKINGCODE_AGRI_DIR", str(tmp_path / "agri"))
    monkeypatch.setenv("JJKINGCODE_WEB_DB", str(tmp_path / "web.db"))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(api, "_chat_sessions", {})
    monkeypatch.setattr(tool_registry, "_registry", dict(tool_registry._registry))
    db.init_db()
    owner = db.repo.create_user("owner", "fixture-password-hash")
    visitor = db.repo.create_user("visitor", "fixture-password-hash")
    sid = "session-" + tmp_path.name
    config = {"model": "openai/gpt-4o-mini", "tool_profile": "agri", "log_level": "off"}
    session = api.ChatSession(config, owner["id"], session_id=sid)
    visitor_session = api.ChatSession(config, visitor["id"], session_id=sid + "-visitor")
    api._chat_sessions[sid] = session
    api._chat_sessions[visitor_session.session_id] = visitor_session
    owner_token = auth.issue_token(owner["id"], owner["username"])
    visitor_token = auth.issue_token(visitor["id"], visitor["username"])
    yield SimpleNamespace(uid=owner["id"], visitor=visitor["id"], sid=sid, session=session,
                          visitor_sid=visitor_session.session_id, backend=agri_routes.get_backend(), path=tmp_path,
                          cookie=f"ccjwt={owner_token}; ccsrf=csrf", visitor_cookie=f"ccjwt={visitor_token}; ccsrf=csrf")
    session.request_stop()
    visitor_session.request_stop()
    for item in (session, visitor_session):
        thread = getattr(item, "_agent_thread", None)
        if thread:
            thread.join(timeout=3)
        item.cleanup()
    db._engine.dispose()


def upload(web, *, filename="record.txt", mime="text/plain", data=b"record", sid=None, cookie=None):
    return request("/api/attachments", method="POST", cookie=cookie or web.cookie, csrf="csrf", body=json.dumps({
        "session_id": sid or web.sid, "filename": filename, "content_type": mime,
        "data_base64": base64.b64encode(data).decode(),
    }).encode())


def seed_record(web):
    store = web.backend.storage.SQLiteStore()
    snapshot = store.preview(str(web.uid), web.sid, {"record": {"season_info": {"crop_type": "rice"}, "basic_info": {"area_mu": 2}},
        "events": [{"category": "irrigation", "date": "2025-06-02", "operation": "灌水", "water_quantity": {"value": 10, "unit": "mm"}}]},
        context={"plot_name": "东田", "season_label": "2025"})
    return store.commit(str(web.uid), web.sid, snapshot, confirmed=True)


def test_agent_web_optional_includes_pydantic_v2():
    config = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert '"pydantic>=2.0"' in config.split("[project.optional-dependencies]", 1)[1].split("\n[", 1)[0]


def test_read_routes_and_attachment_mutations_require_jwt_and_csrf(web):
    assert "401 Unauthorized" in status(request("/api/agri/capabilities"))
    assert "403 Forbidden" in status(request("/api/attachments", method="POST", body=b"{}", cookie=web.cookie))
    assert not web.backend.storage.SQLiteStore().db_path.exists()


@pytest.mark.parametrize("payload", [b"{", b"[]", b'"text"'])
def test_invalid_json_is_rejected_without_breaking_chat(web, payload):
    response = request("/api/prompt", method="POST", body=payload, cookie=web.cookie, csrf="csrf")
    assert "400 Bad Request" in status(response)
    assert "200 OK" in status(request("/chat"))


@pytest.mark.parametrize("path,method", [("/api/agri/drafts", "POST"), ("/api/agri/drafts/old", "PATCH"),
    ("/api/agri/drafts/old/confirm", "POST"), ("/api/agri/attachments", "POST"), ("/api/agri/attachments/old", "GET")])
def test_old_private_write_and_media_aliases_are_gone(web, path, method):
    response = request(path, method=method, body=b"{}" if method != "GET" else b"", cookie=web.cookie, csrf="csrf")
    assert "404 Not Found" in status(response)


def test_records_context_and_export_use_skill_database_and_owner(web):
    saved = seed_record(web)
    records = response_json(request("/api/agri/records", cookie=web.cookie))["records"]
    assert [item["id"] for item in records] == [saved["id"]]
    assert records[0]["record"]["water_management"]["records"][0]["water_quantity"]["value"] == 10
    context = response_json(request("/api/agri/context", cookie=web.cookie))
    assert context["plots"][0]["name"] == "东田" and context["seasons"][0]["label"] == "2025"
    assert response_json(request("/api/agri/records", cookie=web.visitor_cookie))["records"] == []
    assert "404 Not Found" in status(request(f"/api/agri/records/{saved['id']}", cookie=web.visitor_cookie))
    exported = request(f"/api/agri/records/{saved['id']}/export", cookie=web.cookie)
    assert response_json(exported)["id"] == saved["id"]
    assert b"Content-Disposition: attachment" in exported


def test_capabilities_expose_only_safe_loaded_skill_metadata(web, monkeypatch):
    original = agri_routes.loader.load_skills
    fake = SimpleNamespace(name="agri-demo", description="农业记录 api_key=sk-1234567890abcdefghijkl", prompt="private prompt", file_path="/secret/skill.md")
    monkeypatch.setattr(agri_routes.loader, "load_skills", lambda: [*original(), fake])
    monkeypatch.setattr(agri_routes, "_mcp_connection_status", lambda: {"status": "unknown", "errors_count": 2, "message": "连接状态未知"})
    result = request(f"/api/agri/capabilities?session_id={web.sid}", cookie=web.cookie)
    payload = response_json(result)
    assert any(item["name"] == "agri-demo" for item in payload["skills"]["items"])
    assert b"private prompt" not in result and b"/secret/skill.md" not in result
    assert b"1234567890abcdefghijkl" not in result
    assert payload["mcp_status"]["errors_count"] == 2
    assert next(item for item in payload["capabilities"] if item["id"] == "text_extraction")["available"] is True
    assert "404 Not Found" in status(request(f"/api/agri/capabilities?session_id={web.visitor_sid}", cookie=web.cookie))
    web.session.config.pop("model")
    payload = response_json(request(f"/api/agri/capabilities?session_id={web.sid}", cookie=web.cookie))
    assert next(item for item in payload["capabilities"] if item["id"] == "text_extraction")["available"] is False


@pytest.mark.parametrize("name,mime", [("bad.exe", "application/octet-stream"), ("image.svg", "image/svg+xml"),
    ("page.html", "text/html"), ("script.js", "application/javascript"), ("../note.txt", "text/plain"),
    ("record.wav", "application/octet-stream")])
def test_attachment_validation_rejects_unsafe_names_and_types(web, name, mime):
    assert "400 Bad Request" in status(upload(web, filename=name, mime=mime))


def test_attachment_upload_download_and_metadata_never_expose_storage_path(web):
    uploaded = upload(web, data="田间文字".encode())
    assert "200 OK" in status(uploaded)
    attachment = response_json(uploaded)["attachment"]
    assert attachment["session_id"] == web.sid and attachment["text"] == "田间文字"
    identifier = attachment["id"]
    downloaded = request(f"/api/attachments/{identifier}", cookie=web.cookie)
    assert downloaded.endswith("田间文字".encode()) and b"X-Content-Type-Options: nosniff" in downloaded
    assert str(web.path).encode() not in downloaded + uploaded
    assert "404 Not Found" in status(request(f"/api/attachments/{identifier}", cookie=web.visitor_cookie))
    assert "404 Not Found" in status(upload(web, sid=web.visitor_sid))
    assert "404 Not Found" in status(upload(web, sid=web.sid, cookie=web.visitor_cookie))


def test_media_consent_review_and_attachment_chat_share_owned_session(web, monkeypatch):
    from jjkingcode.voice import qwen_asr
    calls = []
    def recognize(filename, data, config):
        calls.append(config["dashscope_api_key"])
        return {"text": "待校对文字", "status": "transcribed_unreviewed", "processor": "cloud_asr", "complete": True, "segments": []}
    monkeypatch.setattr(qwen_asr, "transcribe", recognize)
    web.session.config["dashscope_api_key"] = "fixture-only"
    attachment = response_json(upload(web, filename="voice.wav", mime="audio/wav", data=b"fixture-audio"))["attachment"]
    path = f"/api/attachments/{attachment['id']}"
    assert "422 Unprocessable Entity" in status(request(path + "/transcribe", method="POST", body=b"{}", cookie=web.cookie, csrf="csrf"))
    assert calls == []
    assert "400 Bad Request" in status(request(path + "/transcribe", method="POST", body=b'{"cloud_consent":"true"}', cookie=web.cookie, csrf="csrf"))
    assert "200 OK" in status(request(path + "/transcribe", method="POST", body=b'{"cloud_consent":true}', cookie=web.cookie, csrf="csrf"))
    assert calls == ["fixture-only"]
    prompt = {"session_id": web.sid, "prompt": "请记录", "attachment_ids": [attachment["id"]]}
    assert "422 Unprocessable Entity" in status(request("/api/prompt", method="POST", body=json.dumps(prompt).encode(), cookie=web.cookie, csrf="csrf"))
    corrected = "农户校对：东田灌水10毫米。"
    assert "200 OK" in status(request(path + "/transcript", method="POST", body=json.dumps({"text": corrected}).encode(), cookie=web.cookie, csrf="csrf"))
    seen, completed = [], threading.Event()
    def run(text):
        seen.append((text, list(web.session.config["_attachment_ids"]), list(web.session.config["_attachment_sources"])))
        completed.set()
        return {"input_tokens": 0, "output_tokens": 0}
    monkeypatch.setattr(web.session, "_run_agent", run)
    accepted = request("/api/prompt", method="POST", body=json.dumps(prompt).encode(), cookie=web.cookie, csrf="csrf")
    assert "200 OK" in status(accepted) and completed.wait(2)
    assert corrected in seen[0][0] and seen[0][1] == [attachment["id"]]
    assert seen[0][2][0]["reviewed"] is True
    assert "待校对文字" not in seen[0][0]


def test_request_body_size_base64_and_content_type_boundaries(web):
    oversized = request("/api/attachments", method="POST", cookie=web.cookie, csrf="csrf", extra_headers="Content-Length: 12582913\r\n")
    assert "413 Payload Too Large" in status(oversized)
    invalid = {"session_id": web.sid, "filename": "a.txt", "content_type": "text/plain", "data_base64": "..."}
    assert "400 Bad Request" in status(request("/api/attachments", method="POST", cookie=web.cookie, csrf="csrf", body=json.dumps(invalid).encode()))
    assert "415 Unsupported Media Type" in status(request("/api/attachments", method="POST", cookie=web.cookie, csrf="csrf", content_type="multipart/form-data", body=b"{}"))
    assert "400 Bad Request" in status(upload(web, data=b""))


def test_user_cannot_submit_to_foreign_session_or_forge_trusted_config(web):
    response = request("/api/prompt", method="POST", body=json.dumps({"session_id": web.visitor_sid, "prompt": "确认保存"}).encode(), cookie=web.cookie, csrf="csrf")
    assert "404 Not Found" in status(response)
    web.session.update_config({"_authenticated_user_id": web.visitor, "_session_id": web.visitor_sid})
    assert web.session.config["_authenticated_user_id"] == web.uid
    assert web.session.config["_session_id"] == web.sid


def test_chat_page_has_single_input_and_native_approval_assets():
    response = request("/chat")
    assert "200 OK" in status(response)
    assert b"/assets/" in response and b'type="module"' in response
    source = Path(__file__).parents[1] / "jjkingcode/web/frontend/src/components/chat"
    composer = (source / "ChatInputArea.tsx").read_text(encoding="utf-8")
    messages = (source / "MessageList.tsx").read_text(encoding="utf-8")
    assert composer.count('id="prompt-input"') == 1
    assert ('<MediaPanel />' in composer or '<ComposerMediaAttachments' in composer) and 'chat.sendPrompt(raw, ids, display)' in composer
    assert '<ApprovalCard' in messages and 'chat.respondPermission' in messages
    assert b'id="mode-record"' not in response and b'id="mode-consult"' not in response
    assert "生成草稿".encode() not in response
    assert b'id="root"' in response
    assert b'type="module"' in response


def test_local_transcription_does_not_silently_fall_back_to_cloud(monkeypatch):
    from jjkingcode.voice import stt
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-local-mode")
    monkeypatch.setattr(stt, "_audio_file_to_pcm", lambda *args: (_ for _ in ()).throw(RuntimeError("decode unavailable")))
    with pytest.raises(RuntimeError, match="Local audio conversion"):
        stt.transcribe_audio_file(b"audio", suffix=".webm", local_files_only=True)


def test_audio_and_decoded_upload_duration_are_bounded():
    from jjkingcode.voice import stt
    with pytest.raises(RuntimeError):
        stt.transcribe_audio_file(b"x" * (8 * 1024 * 1024 + 1), local_files_only=True)
    with pytest.raises(ValueError):
        stt.transcribe_audio_file(b"audio", local_files_only=True, max_duration_seconds=0)
