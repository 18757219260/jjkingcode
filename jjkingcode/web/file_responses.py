"""Download and Range-stream owner-checked open files without reopening host paths."""
from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

AUDIO_MIME_BY_SUFFIX: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".webm": "audio/webm",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
}

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_byte_range(range_header: str | None, size_bytes: int) -> tuple[int, int] | None:
    """Parse a single HTTP byte range; raise 416 on malformed or unsatisfiable ranges."""
    if not range_header or not range_header.strip():
        return None
    if size_bytes <= 0:
        raise HTTPException(416, "Range is not satisfiable for empty resource",
                            headers={"Content-Range": f"bytes */{max(0, size_bytes)}"})
    spec = range_header.strip()
    match = _RANGE_RE.fullmatch(spec)
    if not match:
        raise HTTPException(416, "Invalid byte range", headers={"Content-Range": f"bytes */{size_bytes}"})
    start_s, end_s = match.group(1), match.group(2)
    if not start_s and not end_s:
        raise HTTPException(416, "Invalid byte range", headers={"Content-Range": f"bytes */{size_bytes}"})
    if not start_s:
        suffix = int(end_s)
        if suffix <= 0:
            raise HTTPException(416, "Invalid byte range", headers={"Content-Range": f"bytes */{size_bytes}"})
        start = max(0, size_bytes - suffix)
        end = size_bytes - 1
        return start, end
    start = int(start_s)
    end = int(end_s) if end_s else size_bytes - 1
    if start >= size_bytes or start > end:
        raise HTTPException(416, "Requested range not satisfiable", headers={"Content-Range": f"bytes */{size_bytes}"})
    end = min(end, size_bytes - 1)
    return start, end


def slice_media_bytes(data: bytes, *, media_type: str, range_header: str | None = None) -> tuple[int, str, bytes]:
    """Slice in-memory media bytes for 200/206 RouteResponse adapters."""
    size_bytes = len(data)
    parsed = parse_byte_range(range_header, size_bytes)
    base_headers = "Accept-Ranges: bytes\r\nCache-Control: private, no-store\r\nX-Content-Type-Options: nosniff\r\n"
    if parsed is None:
        return 200, base_headers, data
    start, end = parsed
    chunk = data[start:end + 1]
    headers = base_headers + f"Content-Range: bytes {start}-{end}/{size_bytes}\r\n"
    return 206, headers, chunk


def stream_media_range(
    source,
    *,
    size_bytes: int,
    media_type: str,
    sha256: str | None = None,
    range_header: str | None = None,
):
    """Stream audio/media with HTTP 206 Partial Content support."""
    try:
        parsed = parse_byte_range(range_header, size_bytes)
    except Exception:
        source.close()
        raise

    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if sha256:
        headers["ETag"] = '"' + sha256 + '"'

    if parsed is None:
        def full_chunks():
            try:
                while data := source.read(256 * 1024):
                    yield data
            finally:
                source.close()

        headers["Content-Length"] = str(size_bytes)
        return StreamingResponse(
            full_chunks(),
            status_code=200,
            media_type=media_type,
            headers=headers,
            background=BackgroundTask(source.close),
        )

    start, end = parsed
    remaining_total = end - start + 1
    try:
        source.seek(start)
    except Exception:
        source.close()
        raise

    def range_chunks():
        left = remaining_total
        try:
            while left > 0:
                piece = source.read(min(256 * 1024, left))
                if not piece:
                    break
                left -= len(piece)
                yield piece
        finally:
            source.close()

    headers["Content-Range"] = f"bytes {start}-{end}/{size_bytes}"
    headers["Content-Length"] = str(remaining_total)
    return StreamingResponse(
        range_chunks(),
        status_code=206,
        media_type=media_type,
        headers=headers,
        background=BackgroundTask(source.close),
    )


def download_file(source, filename: str, size_bytes: int, sha256: str):
    def chunks():
        try:
            while data := source.read(512 * 1024):
                yield data
        finally:
            source.close()

    return StreamingResponse(chunks(), media_type="application/octet-stream",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
                 "Content-Length": str(size_bytes), "Cache-Control": "private, no-store",
                 "ETag": '"' + sha256 + '"', "Accept-Ranges": "none"},
        background=BackgroundTask(source.close))
