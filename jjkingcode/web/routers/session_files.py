"""A logical session/user file browser, never an arbitrary filesystem API."""
from __future__ import annotations

from io import BytesIO
import hashlib
from pathlib import Path as FsPath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.responses import StreamingResponse

from jjkingcode.web.artifact_preview import describe
from jjkingcode.web.attachment_routes import get_attachments
from jjkingcode.web.file_protocol import BrowserDocument, BrowserListing, FileImportReply, ImportFile
from jjkingcode.web.file_responses import AUDIO_MIME_BY_SUFFIX, download_file, stream_media_range
from jjkingcode.web.preview_service import DOCUMENT_BYTES, IMAGE_PREVIEW_BYTES, PreviewService
from jjkingcode.web.security import require_user
from jjkingcode.web.session_files import SessionFiles
from .context import owned_chat

router = APIRouter(tags=["session-files"])
SessionId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,160}$")]
FilePath = Annotated[str, Query(min_length=1, max_length=1024)]
Space = Literal["session", "uploads"]


@router.get("/api/session-files/{sid}", response_model=BrowserListing)
def list_files(sid: SessionId, request: Request, path: str = "", space: Space = "session",
               flat: bool = False, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return SessionFiles().list(uid, sid, space=space, path=path, flat=flat)


@router.get("/api/session-files/{sid}/file", response_model=BrowserDocument)
def read_file(sid: SessionId, path: FilePath, request: Request, space: Space = "session",
              uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return SessionFiles().read(uid, sid, space=space, path=path)


@router.get("/api/session-files/{sid}/content")
def read_content(sid: SessionId, path: FilePath, request: Request, space: Space = "session",
                 uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    files = SessionFiles()
    kind, value = files.resolve(uid, sid, space, path)
    if kind == "history":
        raise HTTPException(415, "此文件不支持图片内联预览，请下载原文件")
    if kind == "attachment":
        attachment = get_attachments().read(str(uid), value["id"])
        data = attachment["data"]
        filename = value["filename"]
        if len(data) > IMAGE_PREVIEW_BYTES:
            raise HTTPException(413, "文件超过安全内容预览上限")
    elif kind == "run":
        result = files.workspace.read_file(uid, value[0], value[1], binary=True, max_bytes=IMAGE_PREVIEW_BYTES)
        data = result["data"]
        filename = value[1].split("/")[-1]
    elif kind == "project":
        _, _, target = value
        if not target.is_file():
            raise HTTPException(415, "此文件不支持图片内联预览，请下载原文件")
        if target.stat().st_size > IMAGE_PREVIEW_BYTES:
            raise HTTPException(413, "文件超过安全内容预览上限")
        data = target.read_bytes()
        filename = target.name
    else:
        with files.open_reference(uid, value) as (metadata, source):
            if metadata["size_bytes"] > IMAGE_PREVIEW_BYTES:
                raise HTTPException(413, "文件超过安全内容预览上限")
            data = source.read(IMAGE_PREVIEW_BYTES + 1)
            filename = metadata["filename"]
        if len(data) > IMAGE_PREVIEW_BYTES:
            raise HTTPException(413, "文件超过安全内容预览上限")
    _, file_kind, _ = describe(filename, data)
    if file_kind != "image":
        raise HTTPException(415, "此文件不支持图片内联预览，请下载原文件")
    from jjkingcode.tools.file import normalize_image
    png = normalize_image(data, allowed_formats={"PNG", "JPEG", "WEBP", "GIF", "BMP"})
    return Response(png, media_type="image/png",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/api/session-files/{sid}/media")
def stream_session_media(sid: SessionId, path: FilePath, request: Request,
                         space: Space = "session", uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    files = SessionFiles()
    kind, value = files.resolve(uid, sid, space, path)
    range_header = request.headers.get("range")
    if kind == "attachment":
        attachment = get_attachments().read(str(uid), value["id"])
        data = attachment["data"]
        suffix = FsPath(value["filename"]).suffix.lower()
        media_type = AUDIO_MIME_BY_SUFFIX.get(suffix) or value["content_type"]
        if not (media_type.startswith("audio/") or suffix in AUDIO_MIME_BY_SUFFIX):
            raise HTTPException(415, "此文件不支持音频播放")
        return stream_media_range(
            BytesIO(data),
            size_bytes=len(data),
            media_type=media_type,
            sha256=hashlib.sha256(data).hexdigest(),
            range_header=range_header,
        )
    if kind == "run":
        filename = value[1].split("/")[-1]
        suffix = FsPath(filename).suffix.lower()
        if suffix not in AUDIO_MIME_BY_SUFFIX:
            raise HTTPException(415, "此文件不支持音频播放")
        result = files.workspace.read_file(uid, value[0], value[1], binary=True, max_bytes=PreviewService.MAX_AUDIO_PREVIEW_BYTES)
        data = result["data"]
        return stream_media_range(
            BytesIO(data),
            size_bytes=len(data),
            media_type=AUDIO_MIME_BY_SUFFIX[suffix],
            sha256=result["sha256"],
            range_header=range_header,
        )
    if kind == "reference":
        if value.kind == "artifact":
            meta, source = PreviewService().open_audio_artifact(uid, value.id, sha256=value.sha256)
        else:
            meta, source = PreviewService().open_audio_data(uid, value.id, sha256=value.sha256)
        return stream_media_range(
            source,
            size_bytes=meta["size_bytes"],
            media_type=meta["media_type"],
            sha256=meta["sha256"],
            range_header=range_header,
        )
    if kind == "project":
        _, _, target = value
        if not target.is_file():
            raise HTTPException(415, "此文件不支持音频播放")
        suffix = target.suffix.lower()
        if suffix not in AUDIO_MIME_BY_SUFFIX:
            raise HTTPException(415, "此文件不支持音频播放")
        size_bytes = target.stat().st_size
        if size_bytes > PreviewService.MAX_AUDIO_PREVIEW_BYTES:
            raise HTTPException(413, "音频文件超过在线播放上限")
        digest = hashlib.sha256()
        with target.open("rb") as fh:
            while chunk := fh.read(65536):
                digest.update(chunk)
        return stream_media_range(
            target.open("rb"),
            size_bytes=size_bytes,
            media_type=AUDIO_MIME_BY_SUFFIX[suffix],
            sha256=digest.hexdigest(),
            range_header=range_header,
        )
    raise HTTPException(415, "此文件不支持音频播放")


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
    if kind == "project":
        _, _, target = value
        if not target.is_file():
            raise HTTPException(400, "暂不支持直接下载目录，请到项目目录查看")
        digest = hashlib.sha256()
        with target.open("rb") as fh:
            while chunk := fh.read(65536):
                digest.update(chunk)
        return download_file(target.open("rb"), target.name, target.stat().st_size, digest.hexdigest())
    metadata, source = files.open_reference_file(uid, value)
    return download_file(source, metadata["filename"], metadata["size_bytes"], metadata["sha256"])


@router.post("/api/session-files/{sid}/import/{rid}", response_model=FileImportReply)
def import_file(sid: SessionId, rid: str, body: ImportFile, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return SessionFiles().import_file(uid, sid, rid, body.reference, body.path)
