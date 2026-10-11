"""Safe local media storage and optional capability status."""
from __future__ import annotations

import os
import stat
from pathlib import Path

from .models import AgriError


class MediaManager:
    def __init__(self, attachments_dir: str | os.PathLike[str], max_bytes: int = 8 * 1024 * 1024):
        self.directory = Path(attachments_dir)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.max_bytes = max_bytes

    def write(self, storage_name: str, data: bytes) -> Path:
        if Path(storage_name).name != storage_name or storage_name in ("", ".", ".."):
            raise AgriError("无效附件存储名", code="invalid_attachment", status=400)
        if len(data) > self.max_bytes:
            raise AgriError("附件解码后超过 8MB 限制", code="attachment_too_large", status=413)
        path = self.directory / storage_name
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             stat.S_IRUSR | stat.S_IWUSR)
        try:
            with os.fdopen(descriptor, "wb") as target:
                target.write(data)
                target.flush()
                os.fsync(target.fileno())
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return path

    def read(self, storage_name: str) -> bytes:
        if Path(storage_name).name != storage_name:
            raise AgriError("无效附件存储名", code="invalid_attachment", status=400)
        path = self.directory / storage_name
        try:
            return path.read_bytes()
        except OSError as exc:
            raise AgriError("附件文件不可用", code="attachment_unavailable", status=410) from exc

    @staticmethod
    def extract_text(filename: str, data: bytes) -> str | None:
        if Path(filename).suffix.lower() not in (".txt", ".csv", ".json"):
            return None
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return None

    @staticmethod
    def transcription_status(content_type: str) -> tuple[bool, str]:
        if content_type.startswith("audio/"):
            return False, "本地 ASR 尚未配置；未调用云端转写"
        return False, "该附件不是可转写的音频"
