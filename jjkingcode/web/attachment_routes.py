"""Generic media routes; independent of farming Skill installation."""
from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path
from urllib.parse import unquote

from fastapi import HTTPException

from jjkingcode.tools.registry import clear_tool_cache
from .attachments import MAX_BYTES, AttachmentStore, attachment_size_limit
from .file_responses import slice_media_bytes
from .responses import RouteResponse, json_response as _json_response, error as _error, valid_id as _valid_id, failure as _failure


def get_attachments() -> AttachmentStore:
    # Keep historical attachment files and metadata in place; media does not need a Skill installed.
    configured = os.environ.get("JJKINGCODE_AGRI_DIR")
    directory = Path(configured).expanduser() if configured else Path.home() / ".jjkingcode" / "agri"
    return AttachmentStore(directory / "agri.sqlite3")


def route(method: str, path: str, query: str, body: object, uid: int, *,
          get_session_config, range_header: str | None = None) -> RouteResponse:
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
            limit = attachment_size_limit(filename, mime) if isinstance(filename, str) and isinstance(mime, str) else MAX_BYTES
            if len(encoded) > ((limit + 2) // 3) * 4 + 4:
                return _error(413, f"附件超过{limit // (1024 * 1024)}MB")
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
            content_type = result["attachment"]["content_type"]
            try:
                status_code, headers, chunk = slice_media_bytes(
                    result["data"], media_type=content_type, range_header=range_header,
                )
            except HTTPException as exc:
                extra = "".join(f"{k}: {v}\r\n" for k, v in (exc.headers or {}).items())
                return RouteResponse(exc.status_code, "text/plain; charset=utf-8", str(exc.detail).encode(), extra)
            return RouteResponse(status_code, content_type, chunk, headers)
        if tail[1:] == ["metadata"] and method == "GET":
            return _json_response(store.metadata(str(uid), aid))
        if tail[1:] == ["image-options"] and method == "GET":
            from jjkingcode.tools.file import vision_readiness

            attachment = store.metadata(str(uid), aid)["attachment"]
            config = get_session_config(uid, attachment["session_id"])
            if config is None or not attachment["content_type"].startswith("image/"):
                return _error(404, "图片不存在")
            options = vision_readiness(config)
            return _json_response({"target": options["target"] if options["available"] else None})
        if len(tail) == 2 and method == "POST":
            attachment = store.metadata(str(uid), aid)["attachment"]
            config = get_session_config(uid, attachment["session_id"])
            if config is None:
                return _error(404, "附件所属对话不存在")
            action = tail[1]
            if action in {"transcribe", "extract"}:
                allowed = {"cloud_consent", "vision_target"} if action == "extract" else {"cloud_consent", "backend"}
                target = body.get("vision_target")
                backend = body.get("backend")
                if (set(body) - allowed or type(body.get("cloud_consent", False)) is not bool
                        or target is not None and (not isinstance(target, str) or len(target) > 2048)
                        or backend is not None and (not isinstance(backend, str) or len(backend) > 160)):
                    return _error(400, "处理参数无效")
                options = {"vision_target": target} if action == "extract" else {"backend_id": backend}
                process = store.transcribe if action == "transcribe" else store.extract
                result = process(str(uid), aid, config, cloud_consent=body.get("cloud_consent", False), **options)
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
