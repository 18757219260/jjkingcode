"""Adapt the existing owner-scoped domain routes without duplicating business logic."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from jjkingcode.common.config import load_config
from jjkingcode.common.media import MediaError
from jjkingcode.web import agri_routes, attachment_routes, platform_routes
from jjkingcode.web.api import get_chat_session
from jjkingcode.web.file_responses import download_file
from jjkingcode.web.responses import RouteResponse
from jjkingcode.web.security import require_user
from jjkingcode.web.workspace import Workspace

router = APIRouter(tags=["platform"])


def to_fastapi_response(result: RouteResponse) -> Response:
    response = Response(content=result.body, status_code=result.status, media_type=result.content_type)
    for line in result.headers.splitlines():
        if line:
            name, value = line.split(":", 1)
            response.raw_headers.append((name.strip().lower().encode("ascii"), value.strip().encode("latin-1")))
    return response


def dispatch(method: str, path: str, query: str, body: dict, uid: int, base_config: dict,
             *, range_header: str | None = None):
    def owned_config(owner, sid):
        chat = get_chat_session(sid, owner, base_config)
        return chat.config if chat else None

    def cancel_owned_run(owner, sid, rid):
        chat = get_chat_session(sid, owner, base_config)
        return bool(chat and chat.request_stop(run_id=rid))

    def owned_run_action(owner, sid, rid, action, payload):
        chat = get_chat_session(sid, owner, base_config)
        if chat is None:
            raise MediaError("会话不存在", status=404)
        if action == 'review':
            return chat.submit_workbook_revision(rid, payload)
        return chat.submit_file_run(rid, payload) if action == "execute" else chat.retry_run(rid, payload)

    if path == "/api/skills" or any(path == prefix or path.startswith(prefix + "/")
            for prefix in ("/api/platform", "/api/runs", "/api/artifacts")):
        return platform_routes.route(method, path, query, body, uid,
            get_session_config=owned_config, base_config=base_config,
            cancel_run=cancel_owned_run, run_action=owned_run_action)
    if path == "/api/attachments" or path.startswith("/api/attachments/"):
        return attachment_routes.route(method, path, query, body, uid,
                                       get_session_config=owned_config, range_header=range_header)
    if path == "/api/agri" or path.startswith("/api/agri/"):
        return agri_routes.route(method, path, query, body, uid, get_session_config=owned_config)
    from jjkingcode.web.responses import error as _error
    return _error(404, "接口不存在")


async def endpoint(request: Request, uid: int = Depends(require_user)):
    body = {}
    if request.method in {"POST", "PUT", "PATCH"}:
        if "application/json" not in request.headers.get("content-type", "").lower():
            raise HTTPException(415, "application/json required")
        try:
            body = await request.json()
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(400, "invalid JSON body") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON request must be an object")
    base = getattr(request.app.state, "base_config", None)
    if base is None:
        base = await run_in_threadpool(load_config)
    result = await run_in_threadpool(dispatch, request.method, request.url.path,
                                    request.url.query, body, uid, base,
                                    range_header=request.headers.get("range"))
    return to_fastapi_response(result)


@router.get("/api/artifacts/{aid}/download")
def download_artifact(aid: str, uid: int = Depends(require_user)):
    valid = platform_routes.valid_id(aid)
    if not valid:
        raise HTTPException(404, "工件不存在")
    metadata, source = Workspace().open_artifact(uid, valid)
    try:
        return download_file(source, metadata["filename"], metadata["size_bytes"], metadata["sha256"])
    except Exception:
        source.close()
        raise


for prefix in ("/api/skills", "/api/platform", "/api/runs", "/api/artifacts", "/api/attachments", "/api/agri"):
    router.add_api_route(prefix, endpoint, methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                         name=prefix.removeprefix("/api/") + "_root")
    if prefix != "/api/skills":
        router.add_api_route(prefix + "/{subpath:path}", endpoint,
                             methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                             name=prefix.removeprefix("/api/") + "_paths")
