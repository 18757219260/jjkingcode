"""Download an already owner-checked open file without reopening a host path."""
from urllib.parse import quote

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask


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
