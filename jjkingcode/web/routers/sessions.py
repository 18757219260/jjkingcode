"""Project-scoped session and folder routes for the local workbench."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field

from jjkingcode.web import api, db
from jjkingcode.web.asgi_bridge import ChatSessionBridge
from jjkingcode.web.protocol import Identifier, PublicModel, RequestKey
from jjkingcode.web.security import require_user
from .context import base_config, owned_chat

router = APIRouter(tags=["sessions"])


class NameReq(PublicModel):
    name: str = Field(min_length=1, max_length=120)
    project_id: str | None = Field(default=None, max_length=64)


class SessionCreateReq(PublicModel):
    title: str = Field(default="New chat", max_length=200)
    project_id: str | None = Field(default=None, max_length=64)


class SessionRenameReq(PublicModel):
    title: str = Field(min_length=1, max_length=200)


class FolderMoveReq(PublicModel):
    folder_id: int | None = Field(default=None, ge=1)


class BatchIdsReq(PublicModel):
    ids: list[Identifier] = Field(max_length=1000)


class RollbackReq(PublicModel):
    message_id: int = Field(ge=1)
    revert_files: bool = True
    revert_agri: bool = True
    force_file_conflicts: bool = False


def markdown_response(content: str, filename: str):
    return Response(content.encode("utf-8"), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/api/folders")
def get_folders(project_id: str | None = None, uid: int = Depends(require_user)):
    return {"folders": api.list_folders(uid, project_id=project_id)}


@router.post("/api/folders")
def post_folder(body: NameReq, uid: int = Depends(require_user)):
    if not body.name.strip():
        raise HTTPException(400, "name required")
    if body.project_id is not None and db.repo.get_project(body.project_id) is None:
        raise HTTPException(404, "project not found")
    folder = api.create_folder(uid, body.name.strip(), project_id=body.project_id)
    if folder is None:
        raise HTTPException(409, "folder name already exists")
    return folder


@router.patch("/api/folders/{fid}")
def patch_folder(fid: int, body: NameReq, uid: int = Depends(require_user)):
    if not body.name.strip():
        raise HTTPException(400, "name required")
    if not api.rename_folder(fid, uid, body.name.strip()):
        raise HTTPException(404, "not found or duplicate name")
    return {"ok": True, "name": body.name.strip()}


@router.delete("/api/folders/{fid}")
def delete_folder(fid: int, uid: int = Depends(require_user)):
    return {"ok": api.remove_folder(fid, uid)}


@router.get("/api/sessions")
def get_sessions(project_id: str | None = None, uid: int = Depends(require_user)):
    return {"sessions": api.list_chat_sessions(uid, project_id=project_id)}


@router.post("/api/sessions")
def post_session(request: Request, body: SessionCreateReq, uid: int = Depends(require_user)):
    if body.project_id is not None and db.repo.get_project(body.project_id) is None:
        raise HTTPException(404, "project not found")
    session = api.create_chat_session(base_config(request), uid, project_id=body.project_id)
    if body.title.strip() and body.title != "New chat":
        api.rename_chat_session(session.session_id, uid, body.title.strip())
    return {
        "session": {
            "id": session.session_id,
            "project_id": session.project_id,
            "project_path": session.project_path,
            "title": session.title,
            "created_at": session.created_at,
        }
    }


@router.post("/api/sessions/batch_delete")
def post_batch_delete(body: BatchIdsReq, request: Request, uid: int = Depends(require_user)):
    result = api.batch_remove_chat_sessions(body.ids, uid)
    unique_ids = set(body.ids)
    still_present = db.repo.existing_session_ids(unique_ids, uid)
    for sid in unique_ids - still_present:
        request.app.state.gis.clear(uid=uid, sid=sid)
    return result


@router.post("/api/sessions/batch_export")
def post_batch_export(body: BatchIdsReq, uid: int = Depends(require_user)):
    if not body.ids:
        raise HTTPException(400, "ids must be a non-empty list")
    content = api.batch_export_chat_sessions_markdown(body.ids, uid)
    if content is None:
        raise HTTPException(404, "no sessions found")
    return markdown_response(content, f"chats-{len(body.ids)}-sessions.md")


@router.get("/api/sessions/{sid}")
def get_session_detail(sid: Identifier, request: Request, uid: int = Depends(require_user)):
    session = owned_chat(sid, uid, request)
    return {"id": session.session_id, "project_id": session.project_id,
            "project_path": session.project_path, "title": session.title,
            "messages": session.get_messages(), "config": session.get_safe_config(),
            **session.active_run_state()}


@router.get("/api/sessions/{sid}/snapshot")
def get_snapshot(sid: Identifier, request: Request, uid: int = Depends(require_user),
                 pending_request_keys: list[RequestKey] = Query(default_factory=list, max_length=128)):
    return ChatSessionBridge(owned_chat(sid, uid, request)).get_snapshot(pending_request_keys)


@router.patch("/api/sessions/{sid}")
def patch_session(sid: Identifier, body: SessionRenameReq, uid: int = Depends(require_user)):
    if not body.title.strip():
        raise HTTPException(400, "title required")
    if not api.rename_chat_session(sid, uid, body.title.strip()):
        raise HTTPException(404, "not found")
    return {"ok": True, "title": body.title.strip()}


@router.delete("/api/sessions/{sid}")
def delete_session(sid: Identifier, request: Request, uid: int = Depends(require_user)):
    deleted = api.remove_chat_session(sid, uid)
    if deleted:
        request.app.state.gis.clear(uid=uid, sid=sid)
    return {"ok": deleted}


@router.patch("/api/sessions/{sid}/folder")
def move_session(sid: Identifier, body: FolderMoveReq, uid: int = Depends(require_user)):
    if not api.move_session_to_folder(sid, uid, body.folder_id):
        raise HTTPException(404, "session or folder not found")
    return {"ok": True, "folder_id": body.folder_id}


@router.get("/api/sessions/{sid}/export")
def export_session(sid: Identifier, uid: int = Depends(require_user)):
    content = api.export_chat_session_markdown(sid, uid)
    if content is None:
        raise HTTPException(404, "session not found")
    return markdown_response(content, f"chat-{sid}.md")


@router.get("/api/sessions/{sid}/rollback/preview")
def preview_session_rollback(
    sid: Identifier,
    request: Request,
    message_id: int = Query(ge=1),
    uid: int = Depends(require_user),
):
    return owned_chat(sid, uid, request).preview_rollback(message_id)


@router.post("/api/sessions/{sid}/rollback")
def rollback_session(
    sid: Identifier,
    body: RollbackReq,
    request: Request,
    uid: int = Depends(require_user),
):
    return owned_chat(sid, uid, request).rollback_to_message(
        body.message_id,
        revert_files=body.revert_files,
        revert_agri=body.revert_agri,
        force_file_conflicts=body.force_file_conflicts,
    )


MAX_PLAN_PREVIEW_BYTES = 512 * 1024


@router.get("/api/sessions/{sid}/plan")
def get_session_plan(sid: Identifier, request: Request, uid: int = Depends(require_user)):
    from jjkingcode.common.plan import get_plan_path

    chat = owned_chat(sid, uid, request)
    cfg = {**(chat.config or {}), "_session_id": sid, "_worktree_cwd": chat.project_path}
    plan_path = get_plan_path(cfg)
    active = (chat.config or {}).get("permission_mode") == "plan"
    content = ""
    exists = False
    updated_at = None
    try:
        root = Path(chat.project_path).resolve()
        if plan_path.exists() and not plan_path.is_symlink():
            resolved = plan_path.resolve()
            if root in resolved.parents and resolved.is_file():
                st = resolved.stat()
                if st.st_size > 0:
                    raw = resolved.read_bytes()[:MAX_PLAN_PREVIEW_BYTES]
                    content = raw.decode("utf-8", errors="replace").strip()
                    if content:
                        exists = True
                        updated_at = st.st_mtime
    except OSError:
        pass
    return {
        "exists": exists,
        "active": active,
        "content": content,
        "updated_at": updated_at,
    }
