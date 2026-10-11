from __future__ import annotations

import base64
import binascii
import json
import mimetypes
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote

MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
_ALLOWED_TYPES = {
    ".txt": {"text/plain"},
    ".csv": {"text/csv", "application/vnd.ms-excel"},
    ".json": {"application/json"},
    ".pdf": {"application/pdf"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
    ".png": {"image/png"},
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".webm": {"audio/webm"},
    ".ogg": {"audio/ogg", "audio/opus"},
    ".wav": {"audio/wav", "audio/x-wav"},
    ".mp3": {"audio/mpeg"},
    ".m4a": {"audio/mp4", "audio/x-m4a"},
    ".mp4": {"audio/mp4", "video/mp4"},
}
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,160}$")


@dataclass(frozen=True)
class RouteResponse:
    status: int
    content_type: str
    body: bytes
    headers: str = ""


def get_service():
    """Build the agri adapter lazily so missing optional code is a clear 503."""
    from cheetahclaws.agri.service import AgriService

    base_dir = os.environ.get("CHEETAHCLAWS_AGRI_DIR")
    return AgriService(base_dir=base_dir)


def _json_response(payload: dict, status: int = 200, headers: str = "") -> RouteResponse:
    return RouteResponse(status, "application/json; charset=utf-8",
                         json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers)


def _error(status: int, message: str, **details) -> RouteResponse:
    body = {"error": message}
    if details:
        body["details"] = details
    return _json_response(body, status)


def _body_object(body: object) -> dict | None:
    return body if isinstance(body, dict) else None


def _valid_id(raw: str) -> str | None:
    value = unquote(raw)
    return value if _SAFE_ID.fullmatch(value) else None


def _safe_skill_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"https?://\S+|(?:/home/|/Users/|[A-Za-z]:\\)\S+", "", value)
    text = re.sub(r"(?i)(api[-_ ]?key|token|secret)\s*[:=]\s*\S+", r"\1: [已隐藏]", text)
    text = re.sub(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{12,}\b|\bAIza[A-Za-z0-9_-]{20,}", "[已隐藏]", text)
    return " ".join(text.split())[:limit]


def _skill_summaries() -> dict:
    items: dict[str, dict[str, str]] = {}
    try:
        from cheetahclaws.skill.loader import load_skills
        skills = load_skills()
    except Exception:
        skills = []
    for skill in skills:
        name = _safe_skill_text(getattr(skill, "name", ""), 80)
        description = _safe_skill_text(getattr(skill, "description", ""), 240)
        if name and description and re.search(r"agri|农事|农业|水稻|小麦|施肥|灌溉", name + " " + description, re.I):
            items[name] = {"name": name, "description": description, "status": "guidance_only"}

    root = Path(__file__).resolve().parents[2]
    for folder in ("agri_skills_once", "agri_skills_progressive"):
        skill_file = root / folder / "SKILL.md"
        try:
            lines = skill_file.read_text(encoding="utf-8")[:4096].splitlines()
            if not lines or lines[0].strip() != "---":
                continue
            metadata = {}
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                key, sep, value = line.partition(":")
                if sep and key.strip() in {"name", "description"}:
                    metadata[key.strip()] = value.strip()
            name = _safe_skill_text(metadata.get("name", ""), 80)
            description = _safe_skill_text(metadata.get("description", ""), 240)
            if name and description:
                items[name] = {"name": name, "description": description,
                               "status": "guidance_only"}
        except OSError:
            continue
    values = list(items.values())
    return {"status": "available" if values else "not_ready", "items": values}


def _mcp_connection_status() -> dict:
    # Importing this module starts a background MCP initializer; only inspect a
    # cache if another part of the application has already loaded it.
    module = sys.modules.get("cheetahclaws.mcp_client.tools")
    getter = getattr(module, "get_connect_errors", None) if module else None
    if not callable(getter):
        return {"status": "unknown", "errors_count": None,
                "message": "未发现可安全读取的缓存状态；本页面不会初始化或连接 MCP。"}
    try:
        errors = getter()
        count = sum(bool(value) for value in errors.values()) if isinstance(errors, dict) else 0
    except Exception:
        return {"status": "unknown", "errors_count": None,
                "message": "缓存状态读取失败；本页面不会初始化或连接 MCP。"}
    return {"status": "unknown", "errors_count": count,
            "message": f"连接状态未知；缓存连接错误 {count} 项，不代表已连接。"}


def _validated_upload(body: dict):
    sid = body.get("session_id")
    filename = body.get("filename")
    content_type = body.get("content_type")
    encoded = body.get("data_base64")
    if not isinstance(sid, str) or not sid or len(sid) > 160:
        return None, _error(400, "session_id is required")
    if not isinstance(filename, str) or not filename or len(filename) > 240:
        return None, _error(400, "filename is required")
    # The original name is metadata only; paths and control characters are rejected.
    if Path(filename).name != filename or any(ord(ch) < 32 or ord(ch) == 127 for ch in filename):
        return None, _error(400, "invalid filename")
    if not isinstance(content_type, str) or len(content_type) > 100:
        return None, _error(400, "content_type is required")
    suffix = Path(filename).suffix.lower()
    allowed = _ALLOWED_TYPES.get(suffix)
    if not allowed or content_type.lower() not in allowed:
        return None, _error(400, "unsupported attachment type")
    if not isinstance(encoded, str) or not encoded:
        return None, _error(400, "data_base64 is required")
    # Reject grossly oversized strings before allocating decoded data.
    if len(encoded) > ((MAX_ATTACHMENT_BYTES + 2) // 3) * 4 + 4:
        return None, _error(413, "attachment exceeds 8 MB")
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return None, _error(400, "data_base64 must be valid base64")
    if not decoded:
        return None, _error(400, "attachment is empty")
    if len(decoded) > MAX_ATTACHMENT_BYTES:
        return None, _error(413, "attachment exceeds 8 MB")
    return (sid, filename, content_type.lower(), encoded), None


def _service_error(exc: Exception) -> RouteResponse:
    try:
        from cheetahclaws.agri.service import AgriError
    except ImportError:
        AgriError = ()
    if AgriError and isinstance(exc, AgriError):
        details = getattr(exc, "details", None)
        payload = {"error": str(getattr(exc, "message", "农事服务请求失败")),
                   "code": str(getattr(exc, "code", "agri_error"))}
        if details is not None:
            payload["details"] = details
        return _json_response(payload, int(getattr(exc, "status", 400)))
    return _error(503, "农事服务暂时不可用")


def route(method: str, path: str, query: str, body: object, uid: int,
          *, get_session_config, service=None) -> RouteResponse:
    """Dispatch one authenticated /api/agri request through AgriService."""
    try:
        service = service if service is not None else get_service()
    except (ImportError, ModuleNotFoundError):
        return _error(503, "农事服务尚未安装或配置")

    method = method.upper()
    body_obj = _body_object(body)
    if method in {"POST", "PATCH"} and body_obj is None:
        return _error(400, "JSON 请求必须是对象")
    segments = [unquote(part) for part in path.rstrip("/").split("/")]
    if segments[:3] != ["", "api", "agri"]:
        return _error(404, "接口不存在")
    tail = segments[3:]
    query_values = parse_qs(query, keep_blank_values=False)
    try:
        if tail == ["capabilities"] and method == "GET":
            session_values = query_values.get("session_id", [])
            session_id = session_values[0] if session_values else None
            config = get_session_config(uid, session_id) if session_id else None
            result = service.capabilities(config)
            payload = dict(result) if isinstance(result, dict) else {"capabilities": []}
            model_ready = isinstance(config, dict) and bool(config.get("model"))
            for capability in payload.get("capabilities", []):
                if isinstance(capability, dict) and capability.get("id") == "text_extraction":
                    capability["status"] = "ready" if model_ready else "not_ready"
                    capability["available"] = model_ready
                    if not model_ready:
                        capability["description"] = "当前对话未配置模型；仍可使用结构化表单或 JSON 手工保存。"
            payload["skills"] = _skill_summaries()
            payload["mcp_status"] = _mcp_connection_status()
            return _json_response(payload)
        if tail == ["schema"] and method == "GET":
            return _json_response(service.schema())
        if tail == ["context"] and method == "GET":
            return _json_response(service.context(uid))

        if tail == ["attachments"] and method == "POST":
            values, error = _validated_upload(body_obj)
            if error:
                return error
            sid, filename, content_type, encoded = values
            if get_session_config(uid, sid) is None:
                return _error(404, "对话不存在")
            return _json_response(service.upload_attachment(
                uid, sid, filename, content_type, encoded))

        if len(tail) == 2 and tail[0] == "attachments" and method == "GET":
            aid = _valid_id(tail[1])
            if not aid:
                return _error(404, "附件不存在")
            result = service.get_attachment(uid, aid)
            attachment = result.get("attachment", {})
            payload = result.get("data")
            if isinstance(payload, bytes):
                if not payload or len(payload) > MAX_ATTACHMENT_BYTES:
                    return _error(413, "附件文件大小无效")
            else:
                file_path = attachment.get("file_path")
                if not isinstance(file_path, str) or not file_path:
                    return _error(404, "附件文件不存在")
                try:
                    path_obj = Path(file_path)
                    if path_obj.is_symlink() or not path_obj.is_file():
                        return _error(404, "附件文件不存在")
                    size = path_obj.stat().st_size
                    if size <= 0 or size > MAX_ATTACHMENT_BYTES:
                        return _error(413, "附件文件大小无效")
                    payload = path_obj.read_bytes()
                except OSError:
                    return _error(404, "附件文件不存在")
            content_type = attachment.get("content_type")
            if not isinstance(content_type, str) or content_type not in {
                    item for values in _ALLOWED_TYPES.values() for item in values}:
                content_type = mimetypes.guess_type(attachment.get("filename", ""))[0]
            if not content_type:
                content_type = "application/octet-stream"
            return RouteResponse(200, content_type, payload,
                                 "X-Content-Type-Options: nosniff\r\n")

        if len(tail) == 3 and tail[0] == "attachments" and tail[2] == "metadata" and method == "GET":
            aid = _valid_id(tail[1])
            return (_json_response(service.get_attachment_metadata(uid, aid)) if aid
                    else _error(404, "附件不存在"))

        if len(tail) == 3 and tail[0] == "attachments" and method == "POST":
            aid = _valid_id(tail[1])
            if not aid:
                return _error(404, "附件不存在")
            if tail[2] in {"transcribe", "extract"}:
                if set(body_obj) - {"cloud_consent"} or ("cloud_consent" in body_obj and not isinstance(body_obj["cloud_consent"], bool)):
                    return _error(400, "处理请求只接受明确的cloud_consent布尔值")
                metadata = service.get_attachment_metadata(uid, aid)["attachment"]
                config = get_session_config(uid, metadata["session_id"])
                if config is None:
                    return _error(404, "附件所属对话不存在")
                consent = body_obj.get("cloud_consent", False)
                process = service.transcribe_attachment if tail[2] == "transcribe" else service.extract_attachment
                return _json_response(process(uid, aid, config, cloud_consent=consent))
            if tail[2] == "transcript":
                text = body_obj.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 100_000:
                    return _error(400, "请提供需要保存的校对文本")
                return _json_response(service.set_transcript(uid, aid, text.strip()))

        if tail == ["drafts"] and method == "POST":
            sid = body_obj.get("session_id")
            if not isinstance(sid, str) or not sid or len(sid) > 160:
                return _error(400, "session_id is required")
            if get_session_config(uid, sid) is None:
                return _error(404, "对话不存在")
            text = body_obj.get("text", "")
            attachment_ids = body_obj.get("attachment_ids", [])
            context = body_obj.get("context")
            mode = body_obj.get("mode", "append")
            if not isinstance(text, str) or len(text) > 100_000:
                return _error(400, "text must be a string")
            if (not isinstance(attachment_ids, list)
                    or any(not isinstance(item, str) or not item for item in attachment_ids)):
                return _error(400, "attachment_ids must be a list of IDs")
            if mode not in {"append", "initial"}:
                return _error(400, "mode must be append or initial")
            if context is not None:
                allowed_context = {"plot_name", "season_label", "crop_type", "area_mu"}
                if not isinstance(context, dict) or set(context) - allowed_context:
                    return _error(400, "context contains unsupported fields")
            return _json_response(service.create_draft(
                uid, sid, text=text, attachment_ids=attachment_ids,
                plot_id=body_obj.get("plot_id"), season_id=body_obj.get("season_id"),
                mode=mode, context=context))

        if tail == ["drafts"] and method == "GET":
            sid = query_values.get("session_id", [None])[0]
            if not sid:
                return _error(400, "session_id is required")
            if get_session_config(uid, sid) is None:
                return _error(404, "对话不存在")
            return _json_response(service.list_drafts(uid, sid))

        if len(tail) == 2 and tail[0] == "drafts" and method == "GET":
            did = _valid_id(tail[1])
            return (_json_response(service.get_draft(uid, did)) if did
                    else _error(404, "草稿不存在"))

        if len(tail) == 3 and tail[0] == "drafts" and tail[2] == "parse" and method == "POST":
            did = _valid_id(tail[1])
            revision = body_obj.get("revision")
            if not did:
                return _error(404, "草稿不存在")
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
                return _error(400, "revision must be a positive integer")
            draft = service.get_draft(uid, did)
            config = get_session_config(uid, draft.get("session_id", ""))
            if config is None:
                return _error(404, "对话不存在")
            return _json_response(service.parse_draft(uid, did, revision, config))

        if len(tail) == 2 and tail[0] == "drafts" and method == "PATCH":
            did = _valid_id(tail[1])
            revision = body_obj.get("revision")
            patch = body_obj.get("patch")
            if not did:
                return _error(404, "草稿不存在")
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
                return _error(400, "revision must be a positive integer")
            if not isinstance(patch, dict) or set(patch) - {"data", "context", "field_meta"}:
                return _error(400, "patch must contain data, context, or field_meta")
            if any(key in patch and not isinstance(patch[key], dict)
                   for key in ("data", "context", "field_meta")):
                return _error(400, "patch values must be objects")
            context = patch.get("context", {})
            if set(context) - {"plot_name", "season_label", "crop_type", "area_mu"}:
                return _error(400, "context contains unsupported fields")
            return _json_response(service.update_draft(uid, did, revision, patch))

        if len(tail) == 3 and tail[0] == "drafts" and tail[2] == "replies" and method == "POST":
            did = _valid_id(tail[1])
            revision = body_obj.get("revision")
            text = body_obj.get("text")
            if not did:
                return _error(404, "草稿不存在")
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
                return _error(400, "revision must be a positive integer")
            if not isinstance(text, str) or not text.strip():
                return _error(400, "请填写补充信息")
            draft = service.get_draft(uid, did)
            config = get_session_config(uid, draft.get("session_id", ""))
            if config is None:
                return _error(404, "对话不存在")
            return _json_response(service.reply_draft(uid, did, revision, text.strip(), config))

        if len(tail) == 3 and tail[0] == "drafts" and tail[2] == "cancel" and method == "POST":
            did = _valid_id(tail[1])
            return (_json_response(service.cancel_draft(uid, did)) if did
                    else _error(404, "草稿不存在"))

        if len(tail) == 3 and tail[0] == "drafts" and tail[2] == "confirm" and method == "POST":
            did = _valid_id(tail[1])
            if not did:
                return _error(404, "草稿不存在")
            revision = body_obj.get("revision")
            flags = ("acknowledge_warnings", "acknowledge_unknown", "allow_duplicate")
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
                return _error(400, "revision must be a positive integer")
            if any(key in body_obj and not isinstance(body_obj[key], bool) for key in flags):
                return _error(400, "confirmation flags must be boolean")
            return _json_response(service.confirm_draft(
                uid, did, revision,
                acknowledge_warnings=body_obj.get("acknowledge_warnings", False),
                acknowledge_unknown=body_obj.get("acknowledge_unknown", False),
                allow_duplicate=body_obj.get("allow_duplicate", False)))

        if tail == ["records"] and method == "GET":
            return _json_response(service.list_records(
                uid, plot_id=query_values.get("plot_id", [None])[0],
                season_id=query_values.get("season_id", [None])[0]))

        if len(tail) == 2 and tail[0] == "records" and method == "GET":
            rid = _valid_id(tail[1])
            return (_json_response(service.get_record(uid, rid)) if rid
                    else _error(404, "记录不存在"))

        if len(tail) == 3 and tail[0] == "records" and tail[2] == "export" and method == "GET":
            rid = _valid_id(tail[1])
            if not rid:
                return _error(404, "记录不存在")
            result = service.export_record(uid, rid)
            filename = f"agri-record-{rid}.json"
            return _json_response(result, headers=(
                f"Content-Disposition: attachment; filename=\"{filename}\"\r\n"))

        return _error(404, "接口不存在")
    except Exception as exc:  # All domain errors cross the same HTTP adapter.
        return _service_error(exc)
