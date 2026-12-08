"""通用附件字节存取与可展示的媒体错误，不包含农事业务。"""
from __future__ import annotations

import os
import stat
from pathlib import Path


IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})


class MediaError(RuntimeError):
    def __init__(self, message: str, *, code: str = "invalid_media", status: int = 422, details: dict | None = None):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status
        self.details = details or {}


class MediaManager:
    def __init__(self, directory: str | os.PathLike, max_bytes: int = 8 * 1024 * 1024):
        self.directory = Path(directory)
        self.max_bytes = max_bytes

    def _path(self, name: str) -> Path:
        if not isinstance(name, str) or name in ("", ".", "..") or Path(name).name != name or "\\" in name:
            raise MediaError("无效附件存储名", code="invalid_attachment", status=400)
        return self.directory / name

    def write(self, name: str, data: bytes, *, directory_fd: int | None = None) -> Path:
        path = self._path(name)
        if not isinstance(data, bytes) or not data or len(data) > self.max_bytes:
            raise MediaError("文件为空或超过配置的大小限制", code="attachment_too_large", status=413)
        owned = directory_fd is None
        if owned:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory_fd = os.open(self.directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                                   | getattr(os, "O_NOFOLLOW", 0))
            os.fchmod(directory_fd, 0o700)
        try:
            descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=directory_fd)
            try:
                with os.fdopen(descriptor, "wb") as target:
                    target.write(data)
                    target.flush()
                    os.fsync(target.fileno())
            except Exception:
                os.unlink(name, dir_fd=directory_fd)
                raise
        finally:
            if owned:
                os.close(directory_fd)
        return path

    def read(self, name: str, *, directory_fd: int | None = None) -> bytes:
        self._path(name)
        owned = directory_fd is None
        try:
            if owned:
                directory_fd = os.open(self.directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                                       | getattr(os, "O_NOFOLLOW", 0))
            descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                 | getattr(os, "O_NONBLOCK", 0), dir_fd=directory_fd)
            with os.fdopen(descriptor, "rb") as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= self.max_bytes:
                    raise MediaError("附件文件大小或类型无效", code="invalid_attachment", status=413)
                data = source.read(self.max_bytes + 1)
                if not data or len(data) > self.max_bytes:
                    raise MediaError("附件大小超限", code="attachment_too_large", status=413)
                return data
        except OSError as exc:
            raise MediaError("附件文件不可用", code="attachment_unavailable", status=410) from exc
        finally:
            if owned and directory_fd is not None:
                os.close(directory_fd)

    @staticmethod
    def extract_text(filename: str, data: bytes) -> str | None:
        if Path(filename).suffix.lower() not in {".txt", ".csv", ".json", ".log"}:
            return None
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return None
