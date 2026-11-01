"""Generic media routes; independent of farming Skill installation."""
from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path
from urllib.parse import unquote

from jjkingcode.tools.registry import clear_tool_cache
from .attachments import MAX_BYTES, AttachmentStore
from .responses import RouteResponse, json_response as _json_response, error as _error, valid_id as _valid_id, failure as _failure


def get_attachments() -> AttachmentStore:
    # Keep historical attachment files and metadata in place; media does not need a Skill installed.
    configured = os.environ.get("JJKINGCODE_AGRI_DIR")
    directory = Path(configured).expanduser() if configured else Path.home() / ".jjkingcode" / "agri"
    return AttachmentStore(directory / "agri.sqlite3")


def route(method: str, path: str, query: str, body: object, uid: int, *, get_session_config) -> RouteResponse:
    """Base64 JSON 上传、用户所属附件读取及明确同意后的处理。"""
    parts = path.rstrip("/").split("/")
    if parts[:3] != ["", "api", "attachments"]:
        return _error(404, "接口不存在")
    tail = [unquote(value) for value in parts[3:]]
    method = method.upper()
    if method in {"POST", "PATCH"} and not isinstance(body, dict):
        return _error(400, "JSON 请求必须是对象")
    store = get_attachments()
    try:
        if not tail and method == "POST":
            if set(body) - {"session_id", "filename", "content_type", "data_base64"}:
                return _error(400, "上传参数包含不支持字段")
            sid, filename, mime, encoded = (body.get(key) for key in ("session_id", "filename", "content_type", "data_base64"))
            if not isinstance(sid, str) or not sid or len(sid) > 160:
                return _error(400, "session_id is required")
            if get_session_config(uid, sid) is None:
                return _error(404, "对话不存在")
            if not isinstance(encoded, str) or not encoded:
                return _error(400, "data_base64 is required")
            if len(encoded) > ((MAX_BYTES + 2) // 3) * 4 + 4:
                return _error(413, "附件超过8MB")
            try:
                data = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                return _error(400, "data_base64 must be valid base64")
            result = store.save(str(uid), sid, filename, mime, data)
            clear_tool_cache()
            return _json_response(result)
        if not tail or not _valid_id(tail[0]):
            return _error(404, "附件不存在")
        aid = tail[0]
        if len(tail) == 1 and method == "GET":
            result = store.read(str(uid), aid)
            return RouteResponse(200, result["attachment"]["content_type"], result["data"], "X-Content-Type-Options: nosniff\r\n")
        if tail[1:] == ["metadata"] and method == "GET":
            return _json_response(store.metadata(str(uid), aid))
        if len(tail) == 2 and method == "POST":
            attachment = store.metadata(str(uid), aid)["attachment"]
            config = get_session_config(uid, attachment["session_id"])
            if config is None:
                return _error(404, "附件所属对话不存在")
            action = tail[1]
            if action in {"transcribe", "extract"}:
                if set(body) - {"cloud_consent"} or not isinstance(body.get("cloud_consent", False), bool):
                    return _error(400, "处理请求只接受明确的 cloud_consent 布尔值")
                process = store.transcribe if action == "transcribe" else store.extract
                result = process(str(uid), aid, config, cloud_consent=body.get("cloud_consent", False))
            elif action == "transcript":
                if set(body) != {"text"}:
                    return _error(400, "请仅提供校对文本 text")
                result = store.set_transcript(str(uid), aid, body["text"])
            else:
                return _error(404, "接口不存在")
            clear_tool_cache()
            return _json_response(result)
        return _error(404, "接口不存在")
    except Exception as exc:
        return _failure(exc)
