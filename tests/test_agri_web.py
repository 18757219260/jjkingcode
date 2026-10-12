from __future__ import annotations

import atexit
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

_TEST_HOME = Path(tempfile.mkdtemp(prefix="agri-web-tests-"))
os.environ["HOME"] = str(_TEST_HOME)
os.environ["USERPROFILE"] = str(_TEST_HOME)
os.environ["CHEETAHCLAWS_WEB_DB"] = str(_TEST_HOME / "web.db")
os.environ["CHEETAHCLAWS_WEB_SECRET"] = secrets.token_urlsafe(40)
os.environ["CHEETAHCLAWS_AGRI_DIR"] = str(_TEST_HOME / "agri")
for _key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(_key, None)
atexit.register(shutil.rmtree, _TEST_HOME, ignore_errors=True)

from cheetahclaws.web import server
from cheetahclaws.web import agri_routes


class FakeAgriService:
    def __init__(self):
        self.calls = []
        self.attachment_path: Path | None = None
        self.attachment_data: bytes | None = None

    def schema(self):
        return {"json_schema": {"type": "object"}, "labels": {}, "units": {}}

    def capabilities(self, config=None):
        return {"capabilities": [{"id": "record", "name": "记农事", "status": "ready",
                                  "description": "保存已确认农事", "available": True}]}

    def context(self, uid):
        self.calls.append(("context", uid))
        return {"plots": [], "seasons": []}

    def create_draft(self, uid, sid, text="", attachment_ids=None, plot_id=None,
                     season_id=None, mode="append", context=None):
        self.calls.append(("create_draft", uid, sid, text, attachment_ids, plot_id,
                           season_id, mode, context))
        return draft(sid)

    def get_draft(self, uid, did):
        self.calls.append(("get_draft", uid, did))
        return draft("session-1", did)

    def list_drafts(self, uid, sid):
        self.calls.append(("list_drafts", uid, sid))
        return {"drafts": [draft(sid)]}

    def parse_draft(self, uid, did, revision, config):
        self.calls.append(("parse_draft", uid, did, revision, config))
        return draft("session-1", did, revision=revision + 1)

    def update_draft(self, uid, did, revision, patch):
        self.calls.append(("update_draft", uid, did, revision, patch))
        return draft("session-1", did, revision=revision + 1)

    def reply_draft(self, uid, did, revision, text, config):
        self.calls.append(("reply_draft", uid, did, revision, text, config))
        return draft("session-1", did, revision=revision + 1)

    def cancel_draft(self, uid, did):
        self.calls.append(("cancel_draft", uid, did))
        return draft("session-1", did, status="cancelled")

    def confirm_draft(self, uid, did, revision, acknowledge_warnings=False,
                      acknowledge_unknown=False, allow_duplicate=False):
        self.calls.append(("confirm_draft", uid, did, revision, acknowledge_warnings,
                           acknowledge_unknown, allow_duplicate))
        return draft("session-1", did, revision=revision, record_id="record-1")

    def list_records(self, uid, plot_id=None, season_id=None):
        self.calls.append(("list_records", uid, plot_id, season_id))
        return {"records": [{"id": "record-1"}]}

    def get_record(self, uid, rid):
        self.calls.append(("get_record", uid, rid))
        return {"id": rid, "data": {}}

    def export_record(self, uid, rid):
        self.calls.append(("export_record", uid, rid))
        return {"id": rid, "data": {}}

    def upload_attachment(self, uid, sid, filename, content_type, data_base64):
        self.calls.append(("upload_attachment", uid, sid, filename, content_type,
                           data_base64))
        return {"attachment": {"id": "attachment-1", "status": "pending"}}

    def get_attachment(self, uid, aid):
        self.calls.append(("get_attachment", uid, aid))
        attachment = {"id": aid, "content_type": "audio/webm", "filename": "voice.webm"}
        if self.attachment_data is not None:
            return {"attachment": attachment, "data": self.attachment_data}
        attachment["file_path"] = str(self.attachment_path)
        return {"attachment": attachment}

    def get_attachment_metadata(self, uid, aid):
        self.calls.append(("get_attachment_metadata", uid, aid))
        return {"attachment": {"id": aid, "session_id": "session-1", "content_type": "audio/webm"}}

    def transcribe_attachment(self, uid, aid, config, *, cloud_consent=False):
        from cheetahclaws.agri import AgriError
        if cloud_consent is not True:
            raise AgriError("请同意云端转写", code="cloud_consent_required", status=422)
        self.calls.append(("transcribe_attachment", uid, aid, config, cloud_consent))
        return {"attachment": {"id": aid, "status": "transcribed_unreviewed", "text": "人工校对前文本"}}

    def set_transcript(self, uid, aid, text):
        self.calls.append(("set_transcript", uid, aid, text))
        return {"attachment": {"id": aid, "status": "transcript_reviewed", "text": text}}


def draft(sid, did="draft-1", revision=1, status="needs_input", record_id=None):
    value = {
        "id": did, "session_id": sid, "revision": revision, "status": status,
        "data": {}, "field_meta": {}, "questions": [], "errors": [],
        "warnings": [], "sources": [], "plot_id": None, "season_id": None,
        "context": {},
    }
    if record_id:
        value["record_id"] = record_id
    return value


def request(path: str, *, method="GET", body=b"", cookie="", csrf="",
            content_type="application/json", extra_headers=""):
    client, worker = socket.socketpair()
    client.settimeout(4)
    thread = threading.Thread(target=server._handle_connection,
                              args=(worker, ("127.0.0.1", 12345)), daemon=True)
    thread.start()
    headers = f"Host: localhost\r\n"
    if cookie:
        headers += f"Cookie: {cookie}\r\n"
    if csrf:
        headers += f"X-CSRF-Token: {csrf}\r\n"
    if body or method in ("POST", "PATCH"):
        headers += f"Content-Type: {content_type}\r\nContent-Length: {len(body)}\r\n"
    headers += extra_headers
    client.sendall(f"{method} {path} HTTP/1.1\r\n{headers}\r\n".encode() + body)
    response = bytearray()
    try:
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            response.extend(chunk)
    finally:
        client.close()
        worker.close()
        thread.join(timeout=4)
    assert not thread.is_alive(), "HTTP handler did not finish"
    return bytes(response)


def status(response: bytes) -> str:
    return response.split(b"\r\n", 1)[0].decode()


def response_json(response: bytes):
    return json.loads(response.split(b"\r\n\r\n", 1)[1])


def setup_authed(monkeypatch, fake):
    monkeypatch.setattr(server, "_server_no_auth", False)
    monkeypatch.setattr(server, "_jwt_user_id", lambda cookie: 27 if "ccjwt=owner" in cookie else None)
    monkeypatch.setattr(agri_routes, "get_service", lambda: fake)
    monkeypatch.setattr(server, "_agri_chat_config", lambda uid, sid: {"model": "test-model"})


def test_agent_web_optional_includes_pydantic_v2():
    config = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    optional = config.split("[project.optional-dependencies]", 1)[1]
    agent_web = optional.split("\n[", 1)[0]
    assert '"pydantic>=2.0"' in agent_web


def test_real_service_preserves_unknown_event_date_and_accepts_ui_answered_metadata(tmp_path):
    from cheetahclaws.agri.service import AgriService

    service = AgriService(base_dir=tmp_path)
    context = {"plot_name": "field-a", "season_label": "2026", "crop_type": "rice"}
    draft_row = service.create_draft("27", "session-a", context=context)
    unknown = service.update_draft("27", draft_row.id, draft_row.revision, {
        "data": {"record": {"basic_info": {"crop_type": "rice", "area_mu": 2}},
                 "events": [{"category": "irrigation", "operation_type": "灌水", "amount_raw": "8毫米",
                             "amount_basis": "per_mu"}]},
        "field_meta": {"events[0].date": {"state": "unknown", "source": "farmer_reported",
                                           "raw": "未知", "precision": "unknown"}},
    })
    assert any(question["field"] == "events[0].date" for question in unknown["questions"])
    with pytest.raises(Exception) as error:
        service.confirm_draft("27", draft_row.id, unknown.revision)
    assert getattr(error.value, "status", None) == 422
    saved = service.confirm_draft("27", draft_row.id, unknown.revision, acknowledge_unknown=True)
    assert saved["field_meta"]["events[0].date"]["state"] == "unknown"
    assert saved["events"][0].get("date") is None

    collection_row = service.create_draft("27", "session-a", context=context)
    collection_update = service.update_draft("27", collection_row.id, collection_row.revision, {
        "data": {"record": {"basic_info": {"crop_type": "rice", "area_mu": 2}}, "events": []},
        "field_meta": {"fertilization_records": {"state": "not_implemented",
            "source": "farmer_reported", "raw": "明确未实施", "precision": "unknown"}},
    })
    collection_record = service.confirm_draft("27", collection_row.id, collection_update.revision,
                                              acknowledge_unknown=True)
    exported_collection = service.export_record("27", collection_record["id"])
    assert exported_collection["field_meta"]["fertilization_records"] == {
        "state": "not_implemented", "source": "farmer_reported", "raw": "明确未实施",
        "precision": "unknown",
    }

    answered_row = service.create_draft("27", "session-a", context=context)
    needs_date = service.update_draft("27", answered_row.id, answered_row.revision, {
        "data": {"record": {"basic_info": {"crop_type": "rice", "area_mu": 2}},
                 "events": [{"category": "irrigation", "operation_type": "灌水", "amount_raw": "8毫米",
                             "amount_basis": "per_mu"}]},
        "field_meta": {"events[0].date": {"state": "unknown", "source": "farmer_reported",
                                           "raw": "未知", "precision": "unknown"}},
    })
    answered = service.update_draft("27", answered_row.id, needs_date.revision, {
        "data": {"record": {"basic_info": {"crop_type": "rice", "area_mu": 2}},
                 "events": [{"category": "irrigation", "date": "2026-06-01", "operation_type": "灌水", "amount_raw": "8毫米",
                             "amount_basis": "per_mu"}]},
        "field_meta": {"events[0].date": {"state": "known", "source": "farmer_reported",
                                           "raw": "2026-06-01", "precision": "day"}},
    })
    assert not any(question["field"] == "events[0].date" for question in answered["questions"])
    assert answered["field_meta"]["events[0].date"]["state"] == "known"
    confirmed = service.confirm_draft("27", answered_row.id, answered.revision)
    assert confirmed["events"][0]["date"] == "2026-06-01"


def test_real_service_manual_structured_json_confirm_and_record_lookup(tmp_path, monkeypatch):
    from cheetahclaws.agri.service import AgriService

    service = AgriService(base_dir=tmp_path)
    draft_row = service.create_draft("27", "session-real", text="", mode="append",
                                     context={"plot_name": "real-plot", "season_label": "2026早稻",
                                              "crop_type": "rice", "area_mu": 2})
    updated = service.update_draft("27", draft_row.id, draft_row.revision, {
        "data": {"record": {"basic_info": {"crop_type": "rice", "area_mu": 2}},
                  "events": []},
        "field_meta": {"date": {"state": "unknown"}},
    })
    assert updated["data"]["record"]["basic_info"]["crop_type"] == "rice"
    saved = service.confirm_draft("27", draft_row.id, updated.revision,
                                  acknowledge_warnings=True, acknowledge_unknown=True)
    assert saved["id"]
    records = service.list_records("27")
    assert any(item["id"] == saved["id"] for item in records["records"])
    assert service.get_record("27", saved["id"])["id"] == saved["id"]

    routed = agri_routes.route("POST", "/api/agri/drafts", "", {
        "session_id": "session-route", "text": "", "mode": "append",
        "attachment_ids": [], "context": {"plot_name": "route-plot",
            "season_label": "route-season", "crop_type": "rice", "area_mu": 3},
    }, 27, get_session_config=lambda uid, sid: {"model": "unused"}, service=service)
    assert routed.status == 200
    routed_draft = json.loads(routed.body)
    manual = agri_routes.route("PATCH", f"/api/agri/drafts/{routed_draft['id']}", "", {
        "revision": routed_draft["revision"],
        "patch": {"data": {"record": {"basic_info": {"crop_type": "rice", "area_mu": 3}},
                            "events": []}},
    }, 27, get_session_config=lambda uid, sid: {"model": "unused"}, service=service)
    assert routed.status == manual.status == 200
    routed_data = json.loads(manual.body)
    confirmed = agri_routes.route("POST", f"/api/agri/drafts/{routed_draft['id']}/confirm", "", {
        "revision": routed_data["revision"], "acknowledge_warnings": True,
        "acknowledge_unknown": True, "allow_duplicate": False,
    }, 27, get_session_config=lambda uid, sid: {"model": "unused"}, service=service)
    assert confirmed.status == 200
    saved_via_route = json.loads(confirmed.body)
    assert saved_via_route["record"]["basic_info"]["crop_type"] == "rice"
    assert service.get_record("27", saved_via_route["id"])["id"] == saved_via_route["id"]

    uploaded = service.save_attachment("27", "voice.mp3", b"audio-bytes",
                                      media_type="audio/mpeg", session_id="session-real")
    attachment_id = uploaded["attachment"]["id"]
    downloaded = service.get_attachment("27", attachment_id)
    assert downloaded["data"] == b"audio-bytes"
    routed_download = agri_routes.route("GET", f"/api/agri/attachments/{attachment_id}", "", {},
        27, get_session_config=lambda uid, sid: None, service=service)
    assert routed_download.status == 200
    assert routed_download.body == b"audio-bytes"
    routed_transcription = agri_routes.route("POST",
        f"/api/agri/attachments/{attachment_id}/transcribe", "", {}, 27,
        get_session_config=lambda uid, sid: None, service=service)
    assert routed_transcription.status == 404
    assert json.loads(routed_transcription.body)["error"] == "附件所属对话不存在"
    with pytest.raises(Exception) as error:
        service.transcribe_attachment("27", attachment_id, {})
    assert getattr(error.value, "code", None) == "cloud_consent_required"
    assert getattr(error.value, "status", None) == 422
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    unconfigured = agri_routes.route("POST", f"/api/agri/attachments/{attachment_id}/transcribe", "",
        {"cloud_consent": True}, 27, get_session_config=lambda uid, sid: {}, service=service)
    assert unconfigured.status == 503
    assert json.loads(unconfigured.body)["code"] == "cloud_not_configured"


def test_capabilities_expose_only_safe_business_skill_metadata(monkeypatch):
    from types import SimpleNamespace
    from cheetahclaws.skill import loader

    fake = FakeAgriService()
    fake.capabilities = lambda config=None: {"capabilities": [
        {"id": "record", "name": "记农事", "status": "ready", "available": True},
        {"id": "text_extraction", "name": "自然语言提取", "status": "ready",
         "description": "模型辅助提取", "available": True},
    ]}
    monkeypatch.setattr(agri_routes, "get_service", lambda: fake)
    monkeypatch.setattr(loader, "load_skills", lambda: [SimpleNamespace(
        name="agri-demo", description="农业记录校验能力 api_key=sk-1234567890abcdefghijkl",
        prompt="private prompt", file_path="/secret/skill.md")])
    monkeypatch.setattr(agri_routes, "_mcp_connection_status", lambda: {
        "status": "unknown", "errors_count": 2,
        "message": "连接状态未知；缓存连接错误 2 项。"})
    response = agri_routes.route("GET", "/api/agri/capabilities", "", {}, 27,
                                 get_session_config=lambda uid, sid: None)
    payload = json.loads(response.body)
    skills = payload["skills"]["items"]
    assert any(item["name"] == "agri-demo" for item in skills)
    assert "/secret/skill.md" not in response.body.decode()
    assert "private prompt" not in response.body.decode()
    assert "1234567890abcdefghijkl" not in response.body.decode()
    assert payload["mcp_status"]["errors_count"] == 2
    extraction = next(item for item in payload["capabilities"]
                      if item["id"] == "text_extraction")
    assert extraction["status"] == "not_ready"
    assert extraction["available"] is False
    assert "结构化表单或 JSON 手工保存" in extraction["description"]

    configured = agri_routes.route(
        "GET", "/api/agri/capabilities", "session_id=session-1", {}, 27,
        get_session_config=lambda uid, sid: {
            "model": "private-model", "api_key": "secret-value"}, service=fake)
    configured_payload = json.loads(configured.body)
    configured_extraction = next(item for item in configured_payload["capabilities"]
                                 if item["id"] == "text_extraction")
    assert configured_extraction["status"] == "ready"
    assert configured_extraction["available"] is True
    assert "private-model" not in configured.body.decode()
    assert "secret-value" not in configured.body.decode()


def test_agri_routes_require_jwt_and_csrf(monkeypatch):
    fake = FakeAgriService()
    setup_authed(monkeypatch, fake)
    assert status(request("/api/agri/capabilities")) == "HTTP/1.1 401 Unauthorized"
    assert status(request("/api/agri/attachments", method="POST", body=b"{}",
                          cookie="ccjwt=owner; ccsrf=t")) == "HTTP/1.1 403 Forbidden"
    assert fake.calls == []


def test_invalid_json_returns_400_without_breaking_legacy_chat(monkeypatch):
    fake = FakeAgriService()
    setup_authed(monkeypatch, fake)
    response = request("/api/prompt", method="POST", body=b"{",
                       cookie="ccjwt=owner; ccsrf=csrf", csrf="csrf")
    assert status(response) == "HTTP/1.1 400 Bad Request"
    assert response_json(response)["error"] == "invalid JSON body"


def test_agri_capabilities_and_drafts_use_owner_and_contract(monkeypatch):
    fake = FakeAgriService()
    setup_authed(monkeypatch, fake)
    auth = "ccjwt=owner; ccsrf=csrf"
    caps = request("/api/agri/capabilities", cookie=auth)
    assert status(caps) == "HTTP/1.1 200 OK"
    assert response_json(caps)["capabilities"][0]["id"] == "record"

    body = json.dumps({"session_id": "session-1", "text": "今早追肥两斤",
                       "attachment_ids": ["a-1"], "mode": "append",
                       "context": {"plot_name": "东田", "season_label": "本季",
                                   "crop_type": "水稻", "area_mu": 2}}).encode()
    created = request("/api/agri/drafts", method="POST", cookie=auth,
                      csrf="csrf", body=body)
    assert status(created) == "HTTP/1.1 200 OK"
    assert response_json(created)["session_id"] == "session-1"
    assert ("create_draft", 27, "session-1", "今早追肥两斤", ["a-1"], None,
            None, "append", {"plot_name": "东田", "season_label": "本季",
                              "crop_type": "水稻", "area_mu": 2}) in fake.calls

    update = json.dumps({"revision": 1, "patch": {
        "data": {"fertilization.topdressing.n_kg_mu": 0.8},
        "context": {"plot_name": "东田"},
        "field_meta": {"date": {"status": "unknown", "precision": "unknown"}},
    }}).encode()
    changed = request("/api/agri/drafts/draft-1", method="PATCH", cookie=auth,
                      csrf="csrf", body=update)
    assert status(changed) == "HTTP/1.1 200 OK"
    call = next(c for c in fake.calls if c[0] == "update_draft")
    assert call[1:] == (27, "draft-1", 1, json.loads(update)["patch"])

    parsed = request("/api/agri/drafts/draft-1/parse", method="POST", cookie=auth,
                     csrf="csrf", body=json.dumps({"revision": 2}).encode())
    assert status(parsed) == "HTTP/1.1 200 OK"
    assert ("parse_draft", 27, "draft-1", 2, {"model": "test-model"}) in fake.calls
    replied = request("/api/agri/drafts/draft-1/replies", method="POST", cookie=auth,
                      csrf="csrf", body=json.dumps({"revision": 2, "text": "补充说明"}).encode())
    assert status(replied) == "HTTP/1.1 200 OK"
    assert ("reply_draft", 27, "draft-1", 2, "补充说明", {"model": "test-model"}) in fake.calls
    listed = request("/api/agri/drafts?session_id=session-1", cookie=auth)
    assert status(listed) == "HTTP/1.1 200 OK"
    fetched = request("/api/agri/drafts/draft-1", cookie=auth)
    assert status(fetched) == "HTTP/1.1 200 OK"
    cancelled = request("/api/agri/drafts/draft-1/cancel", method="POST", cookie=auth,
                        csrf="csrf", body=b"{}")
    assert status(cancelled) == "HTTP/1.1 200 OK"
    records = request("/api/agri/records", cookie=auth)
    assert status(records) == "HTTP/1.1 200 OK"


def test_attachment_validation_and_file_download_never_exposes_path(monkeypatch, tmp_path):
    fake = FakeAgriService()
    setup_authed(monkeypatch, fake)
    auth = "ccjwt=owner; ccsrf=csrf"
    bad_type = json.dumps({"session_id": "session-1", "filename": "bad.exe",
                           "content_type": "application/octet-stream",
                           "data_base64": "QQ=="}).encode()
    denied = request("/api/agri/attachments", method="POST", cookie=auth,
                     csrf="csrf", body=bad_type)
    assert status(denied) == "HTTP/1.1 400 Bad Request"
    assert fake.calls == []

    valid = json.dumps({"session_id": "session-1", "filename": "note.txt",
                        "content_type": "text/plain", "data_base64": "5L2g5aW9"}).encode()
    uploaded = request("/api/agri/attachments", method="POST", cookie=auth,
                       csrf="csrf", body=valid)
    assert status(uploaded) == "HTTP/1.1 200 OK"

    path = tmp_path / "voice.webm"
    path.write_bytes(b"audio-test")
    fake.attachment_path = path
    downloaded = request("/api/agri/attachments/attachment-1", cookie=auth)
    assert status(downloaded) == "HTTP/1.1 200 OK"
    assert downloaded.endswith(b"audio-test")
    assert str(path).encode() not in downloaded

    fake.attachment_data = b"service-returned-bytes"
    binary = request("/api/agri/attachments/attachment-1", cookie=auth)
    assert status(binary) == "HTTP/1.1 200 OK"
    assert binary.endswith(b"service-returned-bytes")


def test_draft_confirm_transcribe_transcript_and_records_are_authenticated(monkeypatch, tmp_path):
    fake = FakeAgriService()
    setup_authed(monkeypatch, fake)
    auth = "ccjwt=owner; ccsrf=csrf"
    confirm = json.dumps({"revision": 3, "acknowledge_warnings": True,
                          "acknowledge_unknown": False, "allow_duplicate": False}).encode()
    result = request("/api/agri/drafts/draft-1/confirm", method="POST", cookie=auth,
                     csrf="csrf", body=confirm)
    assert status(result) == "HTTP/1.1 200 OK"
    assert response_json(result)["record_id"] == "record-1"
    assert ("confirm_draft", 27, "draft-1", 3, True, False, False) in fake.calls

    transcript = json.dumps({"text": "已校对的农事描述"}).encode()
    revised = request("/api/agri/attachments/attachment-1/transcript", method="POST",
                      cookie=auth, csrf="csrf", body=transcript)
    assert status(revised) == "HTTP/1.1 200 OK"
    assert ("set_transcript", 27, "attachment-1", "已校对的农事描述") in fake.calls
    denied = request("/api/agri/attachments/attachment-1/transcribe", method="POST",
                     cookie=auth, csrf="csrf", body=b"{}")
    assert status(denied) == "HTTP/1.1 422 Unprocessable Entity"
    assert response_json(denied)["code"] == "cloud_consent_required"
    malformed = request("/api/agri/attachments/attachment-1/transcribe", method="POST",
                        cookie=auth, csrf="csrf", body=b'{"cloud_consent":"true"}')
    assert status(malformed) == "HTTP/1.1 400 Bad Request"
    transcribed = request("/api/agri/attachments/attachment-1/transcribe", method="POST",
                          cookie=auth, csrf="csrf", body=b'{"cloud_consent":true}')
    assert status(transcribed) == "HTTP/1.1 200 OK"
    assert ("transcribe_attachment", 27, "attachment-1", {"model": "test-model"}, True) in fake.calls

    exported = request("/api/agri/records/record-1/export", cookie=auth)
    assert status(exported) == "HTTP/1.1 200 OK"
    assert response_json(exported)["id"] == "record-1"


def test_agri_rejects_oversized_http_request_before_reading_body(monkeypatch):
    fake = FakeAgriService()
    setup_authed(monkeypatch, fake)
    headers = ("Host: localhost\r\nCookie: ccjwt=owner; ccsrf=csrf\r\n"
               "X-CSRF-Token: csrf\r\nContent-Type: application/json\r\n"
               "Content-Length: 12582913\r\n")
    response = request("/api/agri/attachments", method="POST",
                       cookie="ccjwt=owner; ccsrf=csrf", csrf="csrf",
                       body=b"", extra_headers="Content-Length: 12582913\r\n")
    assert status(response) == "HTTP/1.1 413 Payload Too Large"
    assert fake.calls == []


def test_chat_page_loads_farmer_business_modules():
    page = request("/chat")
    assert status(page) == "HTTP/1.1 200 OK"
    for asset in (b"/static/js/agri.js", b"/static/js/media.js",
                  b"/static/js/sidebar.js"):
        assert asset in page
    assert "记农事".encode() in page
    assert "咨询".encode() in page


def test_business_modules_bind_on_dom_ready_after_actual_bootstrap(tmp_path):
    root = Path(__file__).parents[1]
    assets = [root / "cheetahclaws/web/static/js" / name for name in
              ("agri.js", "media.js", "init.js")]
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const files = JSON.parse(process.argv[1]);
const callbacks = [];
const eventCounts = new Map();
const queryResults = new Map();
const nodes = new Map();
function makeNode(id) {
  return {
    id, tagName: String(id).toUpperCase(), style: {}, dataset: {}, hidden: false,
    textContent: '', placeholder: '', children: [], parentNode: null, listeners: {},
    addEventListener(event, callback) {
      const key = `${id}:${event}`;
      eventCounts.set(key, (eventCounts.get(key) || 0) + 1);
      (this.listeners[event] ||= []).push(callback);
    },
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    append(...children) { children.forEach((child) => this.appendChild(child)); },
    prepend(child) { this.children.unshift(child); child.parentNode = this; return child; },
    remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((item) => item !== this); },
    querySelector(selector) {
      if (selector === '[data-agri-draft]') return this.children.find((item) => item.dataset.agriDraft) || null;
      return null;
    },
    querySelectorAll(selector) { return queryResults.get(selector) || []; },
    replaceChildren(...children) { this.children = []; this.append(...children); },
    setAttribute() {},
    click() {},
  };
}
const document = {
  addEventListener(name, callback) { if (name === 'DOMContentLoaded') callbacks.push(callback); },
  createElement(tag) { return makeNode(tag); },
  getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, makeNode(id));
    return nodes.get(id);
  },
  querySelectorAll(selector) { return queryResults.get(selector) || []; },
};
class ChatApp {
  constructor() { this.sessionId = null; }
  initTheme() {}
  bootstrap() {}
  _showWelcome() {}
}
const context = {document, window: {}, ChatApp, console, setTimeout, clearTimeout};
vm.createContext(context);
for (const file of files) vm.runInContext(fs.readFileSync(file, 'utf8'), context, {filename: file});
assert.ok(context.window.app, 'init.js publishes the initialized app for HTML and mixins');
for (const callback of callbacks) callback();
for (const key of ['mode-record:click', 'mode-consult:click', 'media-record-btn:click',
                   'media-file-input:change']) {
  assert.ok(eventCounts.get(key), `expected runtime listener ${key}`);
}
assert.equal(context.window.app._agriComposerMode, 'record');
const app = context.window.app;
assert.equal(app._mediaStatusText('text_extracted'), '文本已提取，尚未进入草稿');
assert.equal(app._mediaStatusText('uploaded_pending'), '已上传，等待处理');
assert.equal(app._mediaStatusText('transcript_reviewed'), '校对文本已保存');
app.sessionId = 'session-7';
const pdfCard = app._mediaAddCard({id: 'pdf-1', status: 'uploaded_pending'}, 'report.pdf',
  'application/pdf', 'session-7');
const imageCard = app._mediaAddCard({id: 'image-1', status: 'uploaded_pending'}, 'photo.png',
  'image/png', 'session-7');
const cardText = (card) => {
  const text = [];
  const visit = (item) => { text.push(item.textContent); (item.children || []).forEach(visit); };
  visit(card);
  return text.join(' ');
};
const eventCases = [
  {category: 'fertilization', fields: ['date', 'fertilizer_type', 'period', 'application_method', 'amount_raw', 'amount_basis', 'raw'], values: {
    fertilizer_type: '复合肥', period: 'topdress', application_method: '撒施', amount_raw: '2斤/亩', amount_basis: 'per_mu',
  }},
  {category: 'irrigation', fields: ['date', 'operation_type', 'method', 'amount_raw', 'amount_basis', 'raw'], values: {
    operation_type: '灌水', method: '沟灌', amount_raw: '8毫米', amount_basis: 'per_mu',
  }},
  {category: 'protection', fields: ['date', 'target', 'pesticide_name', 'dosage', 'application_method', 'raw'], values: {
    target: '稻飞虱', pesticide_name: '农药甲', dosage: '20毫升/亩，1500倍液', application_method: '喷施',
  }},
];
const eventCardNodes = [];
const renderedEventCards = [];
const eventCards = eventCases.map((spec) => {
  const card = app._agriEventCard({category: spec.category}, 'entry');
  renderedEventCards.push(card);
  const controls = [];
  const visit = (item) => {
    if (item.dataset && item.dataset.eventField) controls.push(item);
    (item.children || []).forEach(visit);
  };
  visit(card);
  const categoryControl = controls.find((item) => item.dataset.eventField === 'category');
  assert.deepEqual(categoryControl.children.map((item) => item.value),
    ['fertilization', 'irrigation', 'protection']);
  const periodControl = controls.find((item) => item.dataset.eventField === 'period');
  if (periodControl) {
    assert.deepEqual(periodControl.children.map((item) => item.value), ['', 'base', 'topdress']);
    assert.equal(periodControl.value, '', 'an unselected fertilizer period stays blank, not an unsupported enum');
  }
  const basisControl = controls.find((item) => item.dataset.eventField === 'amount_basis');
  if (basisControl) {
    assert.deepEqual(basisControl.children.map((item) => item.value), ['', 'per_mu', 'total']);
    assert.equal(basisControl.value, '', 'an unspecified quantity basis is not defaulted to unknown');
  }
  spec.fields.forEach((field) => {
    const control = controls.find((item) => item.dataset.eventField === field);
    assert.ok(control, `${spec.category} should render ${field}`);
    control.value = field === 'category' ? spec.category : (spec.values[field] || (field === 'date' ? '2026-06-01' : '说明'));
  });
  const eventCard = {querySelectorAll: () => controls};
  eventCardNodes.push(eventCard);
  const root = {querySelectorAll: (selector) => selector.includes('[data-agri-event]') ? [eventCard] : []};
  const [collected] = app._agriCollectEvents(root);
  assert.deepEqual(Object.keys(collected).sort(), ['category', ...spec.fields].sort());
  if (spec.values.amount_raw) {
    assert.equal(collected.amount_raw, spec.values.amount_raw);
    assert.equal(collected.amount_basis, 'per_mu');
  }
  if (spec.category === 'protection') {
    assert.equal(collected.dosage, '20毫升/亩，1500倍液');
    assert.equal('amount_raw' in collected, false,
      'protection dosage must not be duplicated into conflicting aliases');
  }
  assert.equal('product_name' in collected, false);
  return collected;
});
const renderedDateControls = [];
const collectStateControls = (item) => {
  if (item.dataset && item.dataset.fieldState) renderedDateControls.push(item);
  (item.children || []).forEach(collectStateControls);
};
collectStateControls(renderedEventCards[0]);
const unknownEventDate = renderedDateControls.find((item) => item.dataset.fieldState.endsWith('.date'));
assert.equal(unknownEventDate.dataset.fieldState, 'events[0].date',
  'event field metadata uses the server canonical list-index path');
const eventDateInput = renderedEventCards[0].children[1].children[0].children[0];
eventDateInput.value = '';
unknownEventDate.value = 'unknown';
const [unknownDateEvent] = app._agriCollectEvents({querySelectorAll: () => [eventCardNodes[0]]});
assert.equal('date' in unknownDateEvent, false, 'blank event dates are omitted from the UI payload');
let eventMeta = app._agriCollectFieldMeta({querySelectorAll: () => [unknownEventDate]}, {});
const collectedUnknownEventMeta = JSON.parse(JSON.stringify(eventMeta));
assert.deepEqual(JSON.parse(JSON.stringify(eventMeta)), {
  'events[0].date': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
});
const unknownPeriodState = {dataset: {fieldState: 'events[0].period'}, value: 'unknown'};
const periodOnlyCard = {dataset: {eventIndex: '0'}, querySelectorAll(selector) {
  if (selector === '[data-event-field]') return [{dataset: {eventField: 'category'}, value: 'fertilization'}];
  if (selector === '[data-field-state]') return [unknownPeriodState];
  return [];
}};
assert.deepEqual(JSON.parse(JSON.stringify(app._agriCollectEvents({querySelectorAll: () => [periodOnlyCard]}))),
  [{category: 'fertilization'}], 'an event with only an explicitly unknown period remains collectable');
eventDateInput.value = '2026-06-01';
eventDateInput.listeners.input.forEach((callback) => callback());
assert.equal(unknownEventDate.value, '', 'entering an answered date resets the stale unknown selector');
eventMeta = app._agriCollectFieldMeta({querySelectorAll: () => [unknownEventDate]}, eventMeta);
assert.deepEqual(JSON.parse(JSON.stringify(eventMeta)), {
  'events[0].date': {state: 'known', source: 'farmer_reported', raw: '2026-06-01', precision: 'day'},
}, 'answering an unknown event date converts its field metadata to known');
const formRoot = {
  querySelectorAll(selector) {
    if (selector === '[data-farm-field]') return [
      {dataset: {farmField: 'crop_type'}, value: 'rice'},
      {dataset: {farmField: 'area_mu'}, value: '2.5'},
      {dataset: {farmField: 'plot_name'}, value: '东田'},
    ];
    if (selector.includes('[data-agri-event]')) return eventCardNodes;
    return [];
  },
};
const form = app._agriCollectStructuredForm(formRoot);
assert.equal(form.data.record.basic_info.area_mu, 2.5);
assert.deepEqual(form.data.events.map((event) => event.category), ['fertilization', 'irrigation', 'protection']);
assert.equal(form.hasData, true);
const surveyInputs = [
  {dataset: {surveyField: 'contact.name'}, type: 'text', value: '张三'},
  {dataset: {surveyField: 'contact.phone'}, type: 'tel', value: '13800000000'},
  {dataset: {surveyField: 'contact.longitude'}, type: 'number', value: '120.1'},
  {dataset: {surveyField: 'contact.latitude'}, type: 'number', value: '33.2'},
  {dataset: {surveyField: 'basic_info.field_location'}, type: 'text', value: '江苏盐城'},
  {dataset: {surveyField: 'tillage_info.tillage_method'}, type: 'text', value: '旋耕'},
  {dataset: {surveyField: 'sowing_info.sowing_date'}, type: 'date', value: '2026-05-20'},
  {dataset: {surveyField: 'sowing_info.seed_rate_kg_per_mu'}, type: 'number', value: '15'},
  {dataset: {surveyField: 'sowing_info.base_seedlings_wan_per_mu'}, type: 'number', value: '2.5'},
  {dataset: {surveyField: 'scouting_and_phenology.heading_date'}, type: 'date', value: '2026-08-10'},
  {dataset: {surveyField: 'harvest_info.harvest_date'}, type: 'date', value: '2026-10-01'},
  {dataset: {surveyField: 'harvest_info.yield_kg_per_mu'}, type: 'number', value: '650'},
  {dataset: {surveyField: 'harvest_info.moisture_content_pct'}, type: 'number', value: '20'},
  {dataset: {surveyField: 'cost_and_economics.fertilizer_cost_per_mu'}, type: 'number', value: '120.5'},
  {dataset: {surveyField: 'drip_tape'}, type: 'select-one', value: '播种时铺设'},
  {dataset: {surveyField: 'sowing_technology'}, type: 'text', value: '机械条播；滴灌'},
];
const nutrientInputs = [
  {dataset: {nutrientField: 'period'}, type: 'select-one', value: 'topdress'},
  {dataset: {nutrientField: 'date'}, type: 'date', value: '2026-06-01'},
  {dataset: {nutrientField: 'n'}, type: 'number', value: '15'},
  {dataset: {nutrientField: 'p2o5'}, type: 'number', value: '15'},
  {dataset: {nutrientField: 'k2o'}, type: 'number', value: '15'},
  {dataset: {nutrientField: 'product_name'}, type: 'text', value: '复合肥'},
  {dataset: {nutrientField: 'product_amount_raw'}, type: 'text', value: '2斤/亩'},
  {dataset: {nutrientField: 'product_amount_basis'}, type: 'select-one', value: 'per_mu'},
];
const nutrientCard = {querySelectorAll: () => nutrientInputs};
const scoutingInputs = [
  {dataset: {scoutingField: 'date'}, value: '2026-06-01'},
  {dataset: {scoutingField: 'growth_stage_or_leaf_age'}, value: '分蘖盛期'},
  {dataset: {scoutingField: 'observation_notes'}, value: '长势均匀'},
];
const scoutingCard = {querySelectorAll: () => scoutingInputs};
const surveyState = {dataset: {fieldState: 'record.sowing_info.sowing_date', fieldStateRaw: '2026年5月'}, value: 'unknown'};
const surveyRoot = {
  querySelectorAll(selector) {
    if (selector === '[data-farm-field]') return [];
    if (selector === '[data-survey-field]') return surveyInputs;
    if (selector === '[data-fertilizer-nutrient]') return [nutrientCard];
    if (selector === '[data-scouting-record]') return [scoutingCard];
    if (selector === '[data-field-state]') return [surveyState];
    if (selector.includes('[data-agri-event]')) return eventCardNodes;
    return [];
  },
};
const surveyForm = app._agriCollectStructuredForm(surveyRoot);
assert.deepEqual(JSON.parse(JSON.stringify(surveyForm.data.record)), {
  basic_info: {field_location: '江苏盐城'},
  contact: {name: '张三', phone: '13800000000', longitude: 120.1, latitude: 33.2},
  tillage_info: {tillage_method: '旋耕'},
  sowing_info: {seed_rate_kg_per_mu: 15, base_seedlings_wan_per_mu: 2.5},
  scouting_and_phenology: {heading_date: '2026-08-10', scouting_records: [
    {date: '2026-06-01', growth_stage_or_leaf_age: '分蘖盛期', observation_notes: '长势均匀'},
  ]},
  harvest_info: {harvest_date: '2026-10-01', yield_kg_per_mu: 650, moisture_content_pct: 20},
  cost_and_economics: {fertilizer_cost_per_mu: 120.5},
  drip_tape: '播种时铺设', sowing_technology: ['机械条播', '滴灌'],
});
assert.deepEqual(JSON.parse(JSON.stringify(surveyForm.field_meta)), {
  'sowing_info.sowing_date': {state: 'unknown', source: 'farmer_reported', raw: '2026年5月', precision: 'month'},
});
assert.deepEqual(JSON.parse(JSON.stringify(surveyForm.data.events[0])), {
  category: 'fertilization', date: '2026-06-01', period: 'topdress', fertilizer_type: '复合肥',
  amount_raw: '2斤/亩', amount_basis: 'per_mu', application_method: '撒施', raw: '说明',
  product_name: '复合肥', n: 15, p2o5: 15, k2o: 15,
});
assert.equal(surveyForm.data.events.length, 3, 'matching NPK and event cards merge into one fertilization event');
assert.equal('fertilizer_nutrients' in surveyForm.data.record, false);
assert.equal('fertilizer_nutrients' in surveyForm.data, false,
  'NPK must be part of the canonical record object');
assert.equal('tillage_methods' in surveyForm.data.record.tillage_info, false,
  'do not send unsupported Once schema fields');
const surveyUI = makeNode('survey-ui');
const previousSurveySchema = app._agriSchema;
app._agriSchema = {json_schema: {record: {properties: {
  fertilization_records: {items: {$ref: '#/$defs/FertilizationItem'}},
  irrigation_records: {items: {$ref: '#/$defs/IrrigationItem'}},
  plant_protection_records: {items: {$ref: '#/$defs/PlantProtectionItem'}},
}, $defs: {
  FertilizationItem: {properties: {date: {type: 'string'}, amount_kg_per_mu: {type: 'number'}}},
  IrrigationItem: {properties: {date: {type: 'string'}, amount_mm: {type: 'number'}}},
  PlantProtectionItem: {properties: {date: {type: 'string'}, pesticide_name: {type: 'string'}}},
}}}};
app._agriRenderSurveyEditor(surveyUI);
const uiNodes = [];
const visitUI = (item) => { uiNodes.push(item); (item.children || []).forEach(visitUI); };
visitUI(surveyUI);
for (const path of ['sowing_info.sowing_date', 'sowing_info.seed_rate_kg_per_mu',
  'sowing_info.base_seedlings_wan_per_mu', 'harvest_info.harvest_date',
  'harvest_info.yield_kg_per_mu', 'harvest_info.moisture_content_pct',
  'cost_and_economics.fertilizer_cost_per_mu', 'scouting_and_phenology.heading_date',
  'drip_tape', 'sowing_technology']) {
  assert.ok(uiNodes.some((item) => item.dataset.surveyField === path), `farmer survey form exposes ${path}`);
}
assert.ok(uiNodes.some((item) => item.dataset.fieldState === 'sowing_info.sowing_date'),
  'field metadata uses canonical record-body paths without a record prefix');
const collectionPaths = ['fertilization_records', 'irrigation_records', 'plant_protection_records'];
const collectionControls = uiNodes.filter((item) => item.dataset.surveyCollectionState);
collectionPaths.forEach((path) => {
  const control = collectionControls.find((item) => item.dataset.surveyCollectionState === path);
  assert.ok(control, `complete survey exposes collection status for ${path}`);
  assert.deepEqual(control.children.map((item) => item.value),
    ['', 'known', 'not_implemented', 'unrecorded', 'unknown']);
  const arrayList = uiNodes.find((item) => item.dataset.recordArrayList === path);
  assert.ok(arrayList, `complete survey lets farmers add ${path} events`);
  const addButton = uiNodes.find((item) => item.textContent === `添加${path === 'fertilization_records'
    ? '施肥记录' : (path === 'irrigation_records' ? '灌溉记录' : '植保记录')}`);
  assert.ok(addButton, `complete survey exposes an add-event action for ${path}`);
});
app._agriSchema = previousSurveySchema;
const collectionStates = collectionPaths.map((path, index) => ({
  dataset: {surveyCollectionState: path},
  value: ['known', 'unrecorded', 'unknown'][index],
}));
const collectionLists = collectionPaths.map((path) => ({
  dataset: {recordArrayList: path}, children: [],
}));
const collectionRoot = {querySelectorAll(selector) {
  if (selector === '[data-survey-collection-state]') return collectionStates;
  if (selector === '[data-record-array-list]') return collectionLists;
  return [];
}};
app._agriRecordMode = 'initial';
const collectionForm = app._agriCollectStructuredForm(collectionRoot);
assert.deepEqual(JSON.parse(JSON.stringify(collectionForm.field_meta)), {
  fertilization_records: {state: 'known', source: 'farmer_reported', raw: '有记录', precision: 'unknown'},
  irrigation_records: {state: 'unrecorded', source: 'farmer_reported', raw: '未记录', precision: 'unknown'},
  plant_protection_records: {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
}, 'collection status maps to canonical top-level field metadata');
assert.equal('fertilization_records' in collectionForm.data.record, false,
  'declaring records never generates an empty or synthetic event row');
assert.ok(collectionForm.collection_errors.some((error) => error.includes('施肥')),
  'an initial survey declaring records must add at least one event');
collectionLists[0].children.push({dataset: {recordArrayCard: 'fertilization_records'},
  querySelectorAll: () => [{dataset: {recordArrayField: 'date'}, value: '2026-05-01'}]});
assert.deepEqual(app._agriCollectStructuredForm(collectionRoot).collection_errors, [],
  'a declared record collection is valid once an event is entered');
app._agriRecordMode = 'append';
collectionStates.forEach((control) => { control.value = ''; });
assert.deepEqual(app._agriCollectStructuredForm(collectionRoot).collection_errors, [],
  'daily append does not require statuses for unrelated record categories');
const indexedMeta = {
  'events[0].date': {state: 'unknown', source: 'farmer_reported', raw: '5月', precision: 'month'},
  'events[1].date': {state: 'unknown', source: 'farmer_reported', raw: '10月', precision: 'month'},
};
const indexedContainer = makeNode('indexed-event-container');
const indexedList = app._agriRenderEventEditor(indexedContainer, [
  {category: 'irrigation', date: '', operation_type: '第一次灌水'},
  {category: 'irrigation', date: '', operation_type: '第二次灌水'},
], 'draft', indexedMeta);
const visitIndexedCards = (item) => {
  if (item.dataset && item.dataset.agriEvent === 'true') {
    item.querySelectorAll = (selector) => {
      const descendants = [];
      const visit = (child) => { descendants.push(child); (child.children || []).forEach(visit); };
      (item.children || []).forEach(visit);
      return selector === '[data-field-state]' ? descendants.filter((child) => child.dataset.fieldState) : [];
    };
  }
  (item.children || []).forEach(visitIndexedCards);
};
visitIndexedCards(indexedList);
const firstIndexedCard = indexedList.children.find((item) => item.dataset.agriEvent === 'true');
const visitDeleteButton = (item, buttonText = '删除这笔操作') => {
  if (item.textContent === buttonText) return item;
  for (const child of item.children || []) {
    const match = visitDeleteButton(child, buttonText);
    if (match) return match;
  }
  return null;
};
visitDeleteButton(firstIndexedCard).listeners.click[0]();
const remainingIndexedCard = indexedList.children.find((item) => item.dataset.agriEvent === 'true');
const remainingDateState = remainingIndexedCard.querySelectorAll('[data-field-state]')
  .find((item) => item.dataset.fieldState.endsWith('.date'));
assert.equal(remainingDateState.dataset.fieldState, 'events[0].date');
assert.equal(remainingDateState.dataset.fieldStateRaw, '10月');
const indexedRoot = {querySelectorAll(selector) {
  if (selector === '[data-agri-event-list]') return [indexedList];
  if (selector === '[data-field-state]') return remainingIndexedCard.querySelectorAll(selector);
  return [];
}};
const reindexedMeta = app._agriCollectFieldMeta(indexedRoot, indexedMeta);
assert.deepEqual(JSON.parse(JSON.stringify(reindexedMeta)), {
  'events[0].date': {state: 'unknown', source: 'farmer_reported', raw: '10月', precision: 'month'},
}, 'removing event zero moves remaining unknown-date metadata to the surviving event');
const reindexRecordArray = (path, cardFactory, listDataset, fieldPrefix) => {
  const list = makeNode('indexed-array-list');
  Object.assign(list.dataset, listDataset);
  const arrayMeta = {
    [`${fieldPrefix}[0].date`]: {state: 'unknown', source: 'farmer_reported', raw: '5月', precision: 'month'},
    [`${fieldPrefix}[1].date`]: {state: 'unknown', source: 'farmer_reported', raw: '10月', precision: 'month'},
  };
  const cards = [cardFactory(0, arrayMeta), cardFactory(1, arrayMeta)];
  cards.forEach((card) => {
    card.querySelectorAll = (selector) => {
      const descendants = [];
      const visit = (child) => { descendants.push(child); (child.children || []).forEach(visit); };
      (card.children || []).forEach(visit);
      return selector === '[data-field-state]' ? descendants.filter((child) => child.dataset.fieldState) : [];
    };
    list.appendChild(card);
  });
  const removeText = path ? '删除这条记录' : '删除这次巡田';
  visitDeleteButton(cards[0], removeText).listeners.click[0]();
  const remaining = list.children[0];
  const dateState = remaining.querySelectorAll('[data-field-state]')
    .find((item) => item.dataset.fieldState.endsWith('.date'));
  assert.equal(dateState.dataset.fieldState, `${fieldPrefix}[0].date`);
  const root = {querySelectorAll(selector) {
    if (selector === '[data-record-array-list]' && path) return [list];
    if (selector === '[data-scouting-list]' && !path) return [list];
    if (selector === '[data-field-state]') return remaining.querySelectorAll(selector);
    return [];
  }};
  const metadata = app._agriCollectFieldMeta(root, arrayMeta);
  assert.deepEqual(JSON.parse(JSON.stringify(metadata)), {
    [`${fieldPrefix}[0].date`]: {state: 'unknown', source: 'farmer_reported', raw: '10月', precision: 'month'},
  });
};
reindexRecordArray('fertilization_records', (index, meta) =>
  app._agriRecordArrayCard('fertilization_records', index, {date: ''}, {date: {type: 'string'}}, meta),
{recordArrayList: 'fertilization_records'}, 'fertilization_records');
reindexRecordArray('', (index, meta) => app._agriScoutingCard({date: ''}, index, meta),
{scoutingList: 'true'}, 'scouting_and_phenology.scouting_records');
const nutrientUI = app._agriNutrientCard({}, 0);
const nutrientKeys = [];
const visitNutrient = (item) => { if (item.dataset.nutrientField) nutrientKeys.push(item.dataset.nutrientField); (item.children || []).forEach(visitNutrient); };
visitNutrient(nutrientUI);
assert.ok(['n', 'p2o5', 'k2o', 'product_amount_raw', 'product_amount_basis'].every((key) => nutrientKeys.includes(key)));
const nutrientPeriod = [];
const collectNutrientPeriod = (item) => {
  if (item.dataset && item.dataset.nutrientField === 'period') nutrientPeriod.push(item);
  (item.children || []).forEach(collectNutrientPeriod);
};
collectNutrientPeriod(nutrientUI);
assert.deepEqual(nutrientPeriod[0].children.map((item) => item.value), ['', 'base', 'topdress']);
const nutrientState = [];
const scoutingState = [];
const arrayState = [];
const collectState = (item, target) => {
  if (item.dataset && item.dataset.fieldState) target.push(item.dataset.fieldState);
  (item.children || []).forEach((child) => collectState(child, target));
};
collectState(nutrientUI, nutrientState);
collectState(app._agriScoutingCard({date: '2026-05-01'}, 0), scoutingState);
collectState(app._agriRecordArrayCard('fertilization_records', 0, {date: '2026-05-01'},
  {date: {type: 'string'}}, {}), arrayState);
assert.ok(nutrientState.includes('fertilizer_nutrients[0].n'));
assert.ok(scoutingState.includes('scouting_and_phenology.scouting_records[0].date'));
assert.ok(arrayState.includes('fertilization_records[0].date'));
(async () => {
  const app = context.window.app;
  const unknownContextControls = [
    {dataset: {fieldState: 'context.plot_name', fieldStateRaw: '未知'}, value: 'unknown'},
    {dataset: {fieldState: 'context.season_label', fieldStateRaw: '未知'}, value: 'unknown'},
    {dataset: {fieldState: 'record.basic_info.crop_type', fieldStateRaw: '未知'}, value: 'unknown'},
    {dataset: {fieldState: 'record.basic_info.area_mu', fieldStateRaw: '未知'}, value: 'unknown'},
  ];
  const unknownContextRoot = {querySelectorAll(selector) {
    if (selector === '[data-farm-field]') return [
      {dataset: {farmField: 'plot_name'}, value: ''},
      {dataset: {farmField: 'season_label'}, value: ''},
      {dataset: {farmField: 'crop_type'}, value: ''},
      {dataset: {farmField: 'area_mu'}, value: ''},
    ];
    if (selector === '[data-field-state]') return unknownContextControls;
    return [];
  }};
  const unknownContextForm = app._agriCollectStructuredForm(unknownContextRoot);
  assert.deepEqual(JSON.parse(JSON.stringify(unknownContextForm.field_meta)), {
    'context.plot_name': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
    'context.season_label': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
    'basic_info.crop_type': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
    'basic_info.area_mu': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
  });
  assert.equal(unknownContextForm.context.plot_name, undefined);
  assert.equal(unknownContextForm.context.season_label, undefined,
    'unknown season is not converted into a made-up context label');
  assert.equal(unknownContextForm.context.crop_type, undefined);
  assert.equal(unknownContextForm.data.record.basic_info.area_mu, null);
  app._agriSelectedContext = {};
  app._agriSchema = {json_schema: {}, labels: {}, units: {}};
  app._agriRequest = async (path) => path === '/context' ? {plots: [], seasons: []} : {};
  const submitWorkspace = makeNode('submit-workspace');
  await app._agriRenderRecordWorkspace(submitWorkspace);
  const submitNodes = [];
  const visitSubmit = (item) => { submitNodes.push(item); (item.children || []).forEach(visitSubmit); };
  visitSubmit(submitWorkspace);
  const submitFarmFields = submitNodes.filter((item) => item.dataset.farmField);
  const submitFieldStates = submitNodes.filter((item) => item.dataset.fieldState);
  ['context.plot_name', 'context.season_label', 'basic_info.crop_type', 'basic_info.area_mu']
    .forEach((path) => {
      const control = submitFieldStates.find((item) => item.dataset.fieldState === path);
      assert.ok(control, `initial context form exposes ${path} field state`);
      control.value = 'unknown';
      control.dataset.fieldStateRaw = '未知';
    });
  queryResults.set('[data-farm-field]', submitFarmFields);
  queryResults.set('[data-field-state]', submitFieldStates);
  queryResults.set('[data-survey-field]', []);
  queryResults.set('[data-agri-event][data-event-scope="entry"]', []);
  let submittedToCreate = false;
  const originalCreateAgriDraft = app.createAgriDraft;
  app.createAgriDraft = async () => { submittedToCreate = true; };
  const submitButton = submitNodes.find((item) => item.textContent === '建立农事草稿');
  submitButton.listeners.click[0]();
  assert.equal(submittedToCreate, true,
    'the form submit gate accepts explicitly unknown plot/season/crop/area values in daily append');
  let collectionPrompt = '';
  app._agriMessage = (message) => { collectionPrompt = message; };
  app._agriRecordMode = 'initial';
  submitButton.listeners.click[0]();
  assert.equal(submittedToCreate, true,
    'initial full survey blocks creation until each empty record collection has an explicit state');
  assert.match(collectionPrompt, /完整建档请确认施肥记录状态/);
  app._agriRecordMode = 'append';
  app._agriMessage = () => {};
  app.createAgriDraft = originalCreateAgriDraft;
  const collectStructuredForm = app._agriCollectStructuredForm;
  app._agriCollectStructuredForm = () => collectStructuredForm.call(app, unknownContextRoot);
  app._agriEnsureSession = async () => 'session-area';
  app.sessionId = 'session-area';
  app._agriSessionGeneration = 0;
  app._agriSelectedContext = {};
  app._agriPendingAttachments = [];
  app._agriRecordMode = 'append';
  app._agriSourceBuffer = '';
  app._agriRenderDraft = () => {};
  app.openAgriView = async () => {};
  app._agriMessage = () => {};
  const areaDraftCalls = [];
  app._agriRequest = async (path, options) => {
    const payload = JSON.parse(options.body);
    areaDraftCalls.push([path, payload]);
    if (path === '/drafts') return {id: 'draft-area', revision: 1,
      plot_id: 'default-plot', season_id: 'default-season', context: payload.context};
    return {id: 'draft-area', revision: 2, data: payload.patch.data,
      field_meta: payload.patch.field_meta};
  };
  await app.createAgriDraft('确认上下文未知');
  assert.equal(areaDraftCalls[0][0], '/drafts',
    'unknown plot, season, crop, and area states pass preflight without real names');
  assert.deepEqual(areaDraftCalls[0][1].context, {},
    'unknown context values stay absent so the service can assign stable default containers');
  assert.equal(areaDraftCalls[1][1].patch.data.record.basic_info.area_mu, null,
    'unknown canonical area is null, never zero');
  assert.deepEqual(JSON.parse(JSON.stringify(areaDraftCalls[1][1].patch.field_meta)), {
    'context.plot_name': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
    'context.season_label': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
    'basic_info.crop_type': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
    'basic_info.area_mu': {state: 'unknown', source: 'farmer_reported', raw: '未知', precision: 'unknown'},
  });
  const saveDraft = {id: 'draft-save', session_id: 'session-7', revision: 8,
    data: {record: {basic_info: {area_mu: 2, crop_type: 'rice'},
      harvest_info: {yield_kg_per_mu: 600}, scouting_and_phenology: {heading_date: '2026-08-10',
        scouting_records: [{date: '2026-05-01', observation_notes: '旧记录'}]}}, events: []},
    field_meta: {}, errors: [], warnings: [], context: {plot_name: '东田'}};
  app._agriDraft = saveDraft;
  app._agriRenderDraft = () => {};
  const changedScalar = {dataset: {fieldPath: 'record.harvest_info.yield_kg_per_mu'},
    value: '620', type: 'number'};
  queryResults.set('#agri-content [data-field-path]', [changedScalar]);
  queryResults.set('[data-fertilizer-nutrient]', [nutrientCard]);
  queryResults.set('[data-scouting-record]', [scoutingCard]);
  queryResults.set('[data-field-state]', [{dataset: {fieldState: 'harvest_info.yield_kg_per_mu'}, value: 'unrecorded'}]);
  queryResults.set('[data-agri-event][data-event-scope="draft"]', []);
  let savedPatch;
  app._agriRequest = async (_path, options) => {
    savedPatch = JSON.parse(options.body).patch;
    return Object.assign({}, saveDraft, {revision: 9, data: savedPatch.data});
  };
  await app._agriSaveDraftFields();
  assert.deepEqual(JSON.parse(JSON.stringify(savedPatch.field_meta)), {
    'harvest_info.yield_kg_per_mu': {state: 'unrecorded', source: 'farmer_reported', raw: '未记录', precision: 'unknown'},
  }, 'per-field unknown/unrecorded state uses the canonical domain contract');
  assert.equal(savedPatch.data.record.basic_info.area_mu, 2, 'partial edits retain unrelated context-bound fields');
  assert.equal(savedPatch.data.record.basic_info.crop_type, 'rice');
  assert.equal(savedPatch.data.record.harvest_info.yield_kg_per_mu, null,
    'an explicitly unrecorded scalar is not persisted as a known value');
  assert.deepEqual(JSON.parse(JSON.stringify(savedPatch.data.events)), [{
    category: 'fertilization', period: 'topdress', date: '2026-06-01',
    product_name: '复合肥', n: 15, p2o5: 15, k2o: 15,
    amount_raw: '2斤/亩', amount_basis: 'per_mu',
  }]);
  assert.equal('fertilizer_nutrients' in savedPatch.data.record, false);
  assert.deepEqual(JSON.parse(JSON.stringify(savedPatch.data.record.scouting_and_phenology)), {
    heading_date: '2026-08-10', scouting_records: [
      {date: '2026-06-01', growth_stage_or_leaf_age: '分蘖盛期', observation_notes: '长势均匀'},
    ],
  });

  app._agriDraft = {id: 'draft-7', session_id: 'session-7', revision: 4,
    data: {record: {basic_info: {area_mu: 2}}, events: []},
    field_meta: {}, errors: [], warnings: [], context: {plot_name: '东田'}};
  app._agriSaveDraftFields = async () => app._agriDraft;
  app._agriRequest = async () => ({id: 'record-9', record: {basic_info: {area_mu: 2}},
    data: {record: {basic_info: {area_mu: 2}}, events: []}});
  let rendered;
  app._agriRenderDraft = (value) => { rendered = value; };
  app._agriMessage = () => {};
  await app._agriConfirmDraft(true, true, false);
  assert.equal(rendered.status, 'confirmed');
  assert.equal(rendered.record_id, 'record-9');
  assert.equal(rendered.revision, 4, 'record response must not replace draft revision');
  app._agriRenderDraft = Object.getPrototypeOf(app)._agriRenderDraft;
  app._agriRenderDraft(rendered);
  const draftCard = nodes.get('agri-content').children.find((item) => item.dataset.agriDraft);
  assert.ok(draftCard, 'confirmed receipt has a draft card');
  const renderedText = [];
  const visitText = (item) => {
    renderedText.push(item.textContent);
    (item.children || []).forEach(visitText);
  };
  visitText(draftCard);
  assert.ok(renderedText.includes('查看正式记录'), 'confirmed receipt links to the formal record');
  assert.equal(renderedText.includes('保存修改'), false,
    'confirmed result must not expose draft editing or confirmation actions');

  app._agriSchema = {labels: {'sowing_info.sowing_date': '播种日期'}};
  app._agriRenderDraft({id: 'draft-11', session_id: 'session-7', revision: 2,
    status: 'needs_input', data: {record: {basic_info: {area_mu: 2},
      sowing_info: {sowing_date: '2026-05-20'},
      scouting_and_phenology: {scouting_records: [{date: '2026-05-01', observation_notes: '长势正常'}]}},
      events: [{category: 'fertilization', period: 'base', date: '2026-05-01',
        n: 15, p2o5: 15, k2o: 10, product_name: '复合肥', amount_raw: '2斤/亩',
        amount_basis: 'per_mu'}]},
    field_meta: {}, errors: [{field: 'basic_info.area_mu', message: '面积需核实'}],
    warnings: [{field: 'events[0].date', message: '请核对日期'}],
    questions: [{field: 'events[0].date', message: '请补充必要日期'}],
    context: {plot_name: '东田', area_mu: 2}});
  const renderedNodes = [];
  const visit = (item) => { renderedNodes.push(item); (item.children || []).forEach(visit); };
  visit(nodes.get('agri-content'));
  assert.equal(renderedNodes.some((item) => item.dataset.contextPath), false,
    'draft context must not render editable PATCH-bound inputs');
  assert.equal(renderedNodes.filter((item) => item.dataset.fieldPath === 'record.sowing_info.sowing_date').length, 0,
    'standard survey paths must not also render generic textareas');
  assert.equal(renderedNodes.filter((item) => item.dataset.surveyField === 'sowing_info.sowing_date').length, 1,
    'each standard business path has exactly one structured editor');
  const surveyDetails = renderedNodes.find((item) => item.tagName === 'DETAILS'
    && (item.children || []).some((child) => child.tagName === 'SUMMARY'
      && child.textContent === '完整调查标准字段（可选）'));
  assert.ok(surveyDetails, 'the full survey editor is grouped behind a disclosure section');
  assert.equal(surveyDetails.open, true, 'provided survey fields reveal their editor for review');
  const completeSurveyDisclosure = renderedNodes.find((item) => item.tagName === 'DETAILS'
    && (item.children || []).some((child) => child.tagName === 'SUMMARY'
      && child.textContent === '补充/修改完整调查字段（可选）'));
  assert.ok(completeSurveyDisclosure, 'draft survey editors are grouped behind an optional disclosure');
  assert.equal(completeSurveyDisclosure.open, false,
    'draft confirmation keeps the complete survey closed by default');
  const isInside = (ancestor, target) => ancestor === target || (ancestor.children || []).some((child) => isInside(child, target));
  const visibleQuestion = renderedNodes.find((item) => item.textContent === 'events[0].date：请补充必要日期');
  const visibleError = renderedNodes.find((item) => item.textContent === 'basic_info.area_mu：面积需核实');
  const visibleWarning = renderedNodes.find((item) => item.textContent === 'events[0].date：请核对日期');
  const visibleConfirm = renderedNodes.find((item) => item.textContent === '确认并正式保存');
  [visibleQuestion, visibleError, visibleWarning, visibleConfirm].forEach((item) => {
    assert.ok(item, 'draft questions, errors, warnings, and confirmation stay visible');
    assert.equal(isInside(completeSurveyDisclosure, item), false,
      'initial questions and confirmation controls remain outside the optional survey disclosure');
  });
  const draftSurveyInput = renderedNodes.find((item) => item.dataset.surveyField === 'sowing_info.sowing_date');
  draftSurveyInput.value = '2026-05-21';
  const draftFieldStates = renderedNodes.filter((item) => item.dataset.fieldState);
  queryResults.set('#agri-content [data-field-path]', renderedNodes.filter((item) => item.dataset.fieldPath));
  queryResults.set('[data-survey-field]', renderedNodes.filter((item) => item.dataset.surveyField));
  queryResults.set('[data-field-state]', draftFieldStates);
  queryResults.set('[data-fertilizer-nutrient]', renderedNodes.filter((item) => item.dataset.fertilizerNutrient));
  queryResults.set('[data-scouting-record]', renderedNodes.filter((item) => item.dataset.scoutingRecord));
  queryResults.set('[data-agri-event][data-event-scope="draft"]', renderedNodes.filter((item) => item.dataset.agriEvent));
  nodes.get('agri-content').querySelectorAll = (selector) => selector === '[data-survey-field]'
    ? [draftSurveyInput] : (queryResults.get(selector) || []);
  app._agriSaveDraftFields = Object.getPrototypeOf(app)._agriSaveDraftFields;
  app._agriDraft = {id: 'draft-11', session_id: 'session-7', revision: 2,
    status: 'needs_input', data: {record: {basic_info: {area_mu: 2},
      sowing_info: {sowing_date: '2026-05-20'},
      scouting_and_phenology: {scouting_records: [{date: '2026-05-01', observation_notes: '长势正常'}]}},
      events: [{category: 'fertilization', period: 'base', date: '2026-05-01',
        n: 15, p2o5: 15, k2o: 10, product_name: '复合肥', amount_raw: '2斤/亩',
        amount_basis: 'per_mu'}]}, field_meta: {}, errors: [], warnings: [],
    context: {plot_name: '东田', area_mu: 2}};
  app._agriRequest = async (_path, options) => {
    surveySavePatch = JSON.parse(options.body).patch;
    return Object.assign({}, app._agriDraft, {revision: 3, data: surveySavePatch.data});
  };
  app._agriMessage = () => {};
  assert.equal(queryResults.get('[data-survey-field]').includes(draftSurveyInput), true);
  assert.equal(draftSurveyInput.value, '2026-05-21');
  await app._agriSaveDraftFields();
  assert.ok(surveySavePatch, 'editing a typed survey field sends a PATCH');
  assert.equal(surveySavePatch.data.record.sowing_info.sowing_date, '2026-05-21',
    'saving the single survey editor preserves the user edit without stale generic controls');
  assert.ok(renderedNodes.some((item) => item.dataset.nutrientField === 'product_amount_basis'),
    'draft nutrients render editable structured fields rather than a JSON textarea');
  assert.ok(renderedNodes.some((item) => item.dataset.scoutingField === 'observation_notes'),
    'draft scouting records render editable structured fields');
  assert.equal(renderedNodes.some((item) => item.dataset.fieldPath === 'fertilizer_nutrients'), false,
    'fertilizer nutrients are excluded from generic JSON field editing');
  const areaInput = renderedNodes.find((item) => item.dataset.fieldPath === 'record.basic_info.area_mu');
  assert.equal(areaInput.readOnly, true, 'record area remains aligned with its creation context');

  const rawPrecisionDraft = {id: 'draft-raw-precision', session_id: 'session-7', revision: 9,
    status: 'needs_input', data: {record: {basic_info: {area_mu: 2},
      sowing_info: {sowing_date: ''}, harvest_info: {yield_kg_per_mu: 600}}, events: [{category: 'irrigation', date: '',
        amount_raw: '8毫米', amount_basis: 'per_mu'}]}, field_meta: {
      'sowing_info.sowing_date': {state: 'unknown', source: 'farmer_reported', raw: '2026年5月', precision: 'month'},
      'events[0].date': {state: 'unknown', source: 'farmer_reported', raw: '10月', precision: 'month'},
    }, errors: [], warnings: [], context: {plot_name: '东田'}};
  app._agriDraft = rawPrecisionDraft;
  app._agriRenderDraft(rawPrecisionDraft);
  const rawPrecisionNodes = [];
  const visitRawPrecision = (item) => { rawPrecisionNodes.push(item); (item.children || []).forEach(visitRawPrecision); };
  visitRawPrecision(nodes.get('agri-content'));
  const rawPrecisionStates = rawPrecisionNodes.filter((item) => item.dataset.fieldState);
  const rawPrecisionSurvey = rawPrecisionNodes.filter((item) => item.dataset.surveyField);
  const yieldInput = rawPrecisionSurvey.find((item) => item.dataset.surveyField === 'harvest_info.yield_kg_per_mu');
  yieldInput.value = '610';
  const rawPrecisionEventCards = rawPrecisionNodes.filter((item) => item.dataset.agriEvent
    && item.dataset.eventScope === 'draft');
  queryResults.set('[data-field-state]', rawPrecisionStates);
  queryResults.set('[data-survey-field]', rawPrecisionSurvey);
  nodes.get('agri-content').querySelectorAll = (selector) => queryResults.get(selector) || [];
  queryResults.set('[data-fertilizer-nutrient]', []);
  queryResults.set('[data-scouting-record]', []);
  queryResults.set('[data-agri-event][data-event-scope="draft"]', rawPrecisionEventCards);
  queryResults.set('#agri-content [data-field-path]', rawPrecisionNodes.filter((item) => item.dataset.fieldPath));
  const precisionPatchRequests = [];
  app._agriRequest = async (_path, options) => {
    const patch = JSON.parse(options.body).patch;
    precisionPatchRequests.push(patch);
    return Object.assign({}, rawPrecisionDraft, {revision: 10, data: patch.data || rawPrecisionDraft.data,
      field_meta: patch.field_meta || rawPrecisionDraft.field_meta});
  };
  const rawPrecisionSaved = await app._agriSaveDraftFields();
  assert.equal(precisionPatchRequests[0].data.record.harvest_info.yield_kg_per_mu, 610,
    'an unrelated field edit sends a draft PATCH while preserving unknown date values');
  assert.deepEqual(JSON.parse(JSON.stringify(rawPrecisionSaved.field_meta)), {
    'sowing_info.sowing_date': {state: 'unknown', source: 'farmer_reported', raw: '2026年5月', precision: 'month'},
    'events[0].date': {state: 'unknown', source: 'farmer_reported', raw: '10月', precision: 'month'},
  }, 'draft PATCH preserves raw precision for blank ordinary and event date fields');

  app.sessionId = 'session-create';
  app._agriSessionGeneration = 0;
  app._agriEnsureSession = async () => 'session-create';
  app._agriSelectedContext = {plot_id: 'plot-3', season_id: 'season-4',
    context: {plot_name: '东田', season_label: '2026早稻', crop_type: 'rice', area_mu: 2.5}};
  app._agriPendingAttachments = [];
  app._agriCollectStructuredForm = () => ({
    data: {record: {basic_info: {management_zone: '东田', crop_type: 'rice', area_mu: 2.5}}, events: []},
    context: {plot_name: '东田', crop_type: 'rice', area_mu: 2.5}, hasData: true,
  });
  const calls = [];
  app._agriRequest = async (path, options) => {
    calls.push([path, JSON.parse(options.body)]);
    if (path === '/drafts') return {id: 'draft-10', session_id: 'session-create', revision: 1,
      plot_id: 'plot-server', season_id: 'season-server',
      context: {plot_name: '服务器地块', season_label: '服务器作季', area_mu: 2.5}};
    return {id: 'draft-10', session_id: 'session-create', revision: 2,
      data: calls[0][1].context ? calls[1][1].patch.data : {}};
  };
  app.openAgriView = async () => {};
  app._agriRenderDraft = () => {};
  app._agriMessage = () => {};
  await app.createAgriDraft('记农事');
  assert.equal(calls[0][1].plot_id, 'plot-3');
  assert.equal(calls[0][1].season_id, 'season-4');
  assert.equal(calls[0][1].context.area_mu, 2.5);
  assert.equal(calls[1][1].patch.data.record.basic_info.area_mu, 2.5,
    'record area must match immutable creation context');
  assert.equal(app._agriSelectedContext.plot_id, 'plot-server');
  assert.equal(app._agriSelectedContext.context.plot_name, '服务器地块',
    'server context must become the authoritative post-create selection');
  console.log(`FIELD_META:${JSON.stringify(collectedUnknownEventMeta)}`);
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(["node", "-e", harness, json.dumps([str(path) for path in assets])],
                           capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr + result.stdout
    meta_line = next(line for line in result.stdout.splitlines() if line.startswith("FIELD_META:"))
    collected_field_meta = json.loads(meta_line.removeprefix("FIELD_META:"))
    assert collected_field_meta["events[0].date"]["source"] == "farmer_reported"
    from cheetahclaws.agri.service import AgriService

    service = AgriService(base_dir=tmp_path / "agri-meta-contract")
    draft_row = service.create_draft("27", "session-meta", context={
        "plot_name": "meta-plot", "season_label": "2026", "crop_type": "rice"})
    updated = service.update_draft("27", draft_row.id, draft_row.revision, {
        "data": {"record": {"basic_info": {"crop_type": "rice", "area_mu": 2}},
                 "events": [{"category": "irrigation", "amount_raw": "8毫米",
                             "amount_basis": "per_mu"}]},
        "field_meta": collected_field_meta,
    })
    assert updated["field_meta"]["events[0].date"]["source"] == "farmer_reported"


def test_local_transcription_never_falls_back_to_cloud(monkeypatch):
    from cheetahclaws.voice import stt

    monkeypatch.setenv("OPENAI_API_KEY", "test-only-not-used")
    monkeypatch.setattr(stt, "_audio_file_to_pcm",
                        lambda *_: (_ for _ in ()).throw(FileNotFoundError("ffmpeg missing")))
    monkeypatch.setattr(stt, "_transcribe_openai_api",
                        lambda *_: pytest.fail("cloud STT must not be called"))
    with pytest.raises(RuntimeError, match="Local audio conversion is unavailable"):
        stt.transcribe_audio_file(b"audio", local_files_only=True)


def test_audio_duration_and_upload_decoded_size_are_bounded(monkeypatch):
    from cheetahclaws.voice import stt

    monkeypatch.setattr(stt, "_audio_file_to_pcm", lambda *_: b"\0" * (16_000 * 2 * 901))
    with pytest.raises(RuntimeError, match="duration exceeds"):
        stt.transcribe_audio_file(b"audio", local_files_only=True)

    fake = FakeAgriService()
    setup_authed(monkeypatch, fake)
    oversized = json.dumps({"session_id": "session-1", "filename": "note.txt",
                            "content_type": "text/plain",
                            "data_base64": "A" * (((8 * 1024 * 1024 + 2) // 3) * 4 + 4)}).encode()
    result = request("/api/agri/attachments", method="POST",
                     cookie="ccjwt=owner; ccsrf=csrf", csrf="csrf", body=oversized)
    assert status(result) == "HTTP/1.1 413 Payload Too Large"
    assert not any(call[0] == "upload_attachment" for call in fake.calls)


def test_upload_is_bound_to_an_owned_chat_session(monkeypatch):
    fake = FakeAgriService()
    setup_authed(monkeypatch, fake)
    monkeypatch.setattr(server, "_agri_chat_config", lambda uid, sid: None)
    body = json.dumps({"session_id": "someone-elses-session", "filename": "note.txt",
                       "content_type": "text/plain", "data_base64": "QQ=="}).encode()
    result = request("/api/agri/attachments", method="POST",
                     cookie="ccjwt=owner; ccsrf=csrf", csrf="csrf", body=body)
    assert status(result) == "HTTP/1.1 404 Not Found"
    assert not any(call[0] == "upload_attachment" for call in fake.calls)
