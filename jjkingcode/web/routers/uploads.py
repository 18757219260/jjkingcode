"""Resumable transport and private data downloads, using existing ownership."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request
from starlette.concurrency import run_in_threadpool

from jjkingcode.web import db
from jjkingcode.web.protocol import EmptyData
from jjkingcode.web.file_responses import download_file
from jjkingcode.web.security import require_user
from jjkingcode.web.upload_protocol import (
    DataAssetIndex, DataAssetInfo, UploadCreate, UploadIndex, UploadLimits, UploadReply,
)
from jjkingcode.web.attachments import MAX_BYTES
from jjkingcode.web.uploads import ACTIVE_UPLOADS, CHUNK_BYTES, MEDIA_TEMP_BYTES, UPLOAD_TTL, UploadService
from .context import owned_chat

router = APIRouter(tags=["uploads"])
UploadId = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
ChunkHash = Annotated[str, Header(alias="X-Chunk-SHA256", pattern=r"^[a-f0-9]{64}$")]


@router.post("/api/uploads", response_model=UploadReply)
def create_upload(body: UploadCreate, request: Request, uid: int = Depends(require_user)):
    owned_chat(body.session_id, uid, request)
    return UploadService().create(uid, body)


@router.get("/api/uploads", response_model=UploadIndex)
def list_uploads(request: Request, session_id: str | None = None, uid: int = Depends(require_user)):
    if session_id is not None:
        owned_chat(session_id, uid, request)
    return UploadIndex(uploads=UploadService().list(uid, session_id))


@router.get("/api/uploads/limits", response_model=UploadLimits)
def upload_limits(uid: int = Depends(require_user)):
    service = UploadService()
    return UploadLimits(media_max_bytes=MAX_BYTES, data_max_bytes=service.max_data_bytes,
        chunk_bytes=CHUNK_BYTES, active_intents=ACTIVE_UPLOADS, media_temp_bytes=MEDIA_TEMP_BYTES,
        data_temp_bytes=service.data_temp_bytes, user_data_bytes=service.user_asset_bytes, ttl_seconds=UPLOAD_TTL)


@router.get("/api/uploads/{identifier}", response_model=UploadReply)
def upload_status(identifier: UploadId, uid: int = Depends(require_user)):
    return UploadService().status(uid, identifier)


@router.put("/api/uploads/{identifier}/chunks/{number}", response_model=UploadReply)
async def put_chunk(identifier: UploadId, number: Annotated[int, Path(ge=0, le=1023)],
                    checksum: ChunkHash, request: Request, uid: int = Depends(require_user)):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/octet-stream":
        raise HTTPException(415, "application/octet-stream required")
    service = UploadService()
    intent = await run_in_threadpool(service._owned, uid, identifier)
    await run_in_threadpool(owned_chat, intent["session_id"], uid, request)
    data = await request.body()
    if len(data) > CHUNK_BYTES:
        raise HTTPException(413, "upload chunk exceeds 750 KiB")
    return await run_in_threadpool(service.put_part, uid, identifier, number, data, checksum)


@router.post("/api/uploads/{identifier}/finalize", response_model=UploadReply)
def finalize_upload(identifier: UploadId, body: EmptyData, request: Request, uid: int = Depends(require_user)):
    service = UploadService()
    intent = service._owned(uid, identifier)
    owned_chat(intent["session_id"], uid, request)
    return service.finalize(uid, identifier)


@router.delete("/api/uploads/{identifier}", response_model=UploadReply)
def cancel_upload(identifier: UploadId, uid: int = Depends(require_user)):
    # Cancellation remains possible even if the source session was deleted.
    return UploadService().cancel(uid, identifier)


@router.get("/api/data-assets", response_model=DataAssetIndex)
def list_assets(request: Request, session_id: str | None = None, uid: int = Depends(require_user)):
    if session_id is not None:
        owned_chat(session_id, uid, request)
    return DataAssetIndex(assets=[UploadService.public_asset(row) for row in db.repo.list_data_assets(uid, session_id)])


@router.get("/api/data-assets/{identifier}", response_model=DataAssetInfo)
def asset_metadata(identifier: UploadId, uid: int = Depends(require_user)):
    return UploadService().asset(uid, identifier)


@router.delete("/api/data-assets/{identifier}")
def delete_asset(identifier: UploadId, uid: int = Depends(require_user)):
    return UploadService().delete_asset(uid, identifier)


@router.get("/api/data-assets/{identifier}/download")
def download_asset(identifier: UploadId, request: Request, uid: int = Depends(require_user)):
    service = UploadService()
    if request.headers.get("range"):
        service.asset(uid, identifier)
        raise HTTPException(416, "Range download is not supported by this endpoint")
    asset, source = service.open_asset(uid, identifier)

    return download_file(source, asset.filename, asset.size_bytes, asset.sha256)
