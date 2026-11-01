"""A logical session/user file browser, never an arbitrary filesystem API."""
from __future__ import annotations

from io import BytesIO
import hashlib
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import StreamingResponse

from jjkingcode.web.attachment_routes import get_attachments
from jjkingcode.web.file_protocol import BrowserDocument, BrowserListing, FileImportReply, ImportFile
from jjkingcode.web.file_responses import download_file
from jjkingcode.web.security import require_user
from jjkingcode.web.session_files import SessionFiles
from .context import owned_chat

router = APIRouter(tags=["session-files"])
SessionId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,160}$")]
FilePath = Annotated[str, Query(min_length=1, max_length=1024)]
Space = Literal["session", "uploads"]


@router.get("/api/session-files/{sid}", response_model=BrowserListing)
def list_files(sid: SessionId, request: Request, path: str = "", space: Space = "session",
               uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return SessionFiles().list(uid, sid, space=space, path=path)


@router.get("/api/session-files/{sid}/file", response_model=BrowserDocument)
def read_file(sid: SessionId, path: FilePath, request: Request, space: Space = "session",
              uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return SessionFiles().read(uid, sid, space=space, path=path)


@router.get("/api/session-files/{sid}/download")
def download(sid: SessionId, path: FilePath, request: Request, space: Space = "session",
             uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    files = SessionFiles()
    kind, value = files.resolve(uid, sid, space, path)
    if request.headers.get("range"):
        raise HTTPException(416, "Range download is not supported by this endpoint")
    if kind == "history":
        return StreamingResponse(files.history(uid, sid), media_type="application/x-ndjson",
            headers={"Content-Disposition": 'attachment; filename="messages.jsonl"', "Cache-Control": "private, no-store"})
    if kind == "attachment":
        attachment = get_attachments().read(str(uid), value["id"])
        return download_file(BytesIO(attachment["data"]), value["filename"], len(attachment["data"]), hashlib.sha256(attachment["data"]).hexdigest())
    if kind == "run":
        result = files.workspace.read_file(uid, value[0], value[1], binary=True)
        return download_file(BytesIO(result["data"]), value[1].split("/")[-1], result["size_bytes"], result["sha256"])
    metadata, source = files.open_reference_file(uid, value)
    return download_file(source, metadata["filename"], metadata["size_bytes"], metadata["sha256"])


@router.post("/api/session-files/{sid}/import/{rid}", response_model=FileImportReply)
def import_file(sid: SessionId, rid: str, body: ImportFile, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return SessionFiles().import_file(uid, sid, rid, body.reference, body.path)
