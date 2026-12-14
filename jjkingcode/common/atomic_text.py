"""Atomic UTF-8 file replacement for local state."""
from __future__ import annotations

import os
import tempfile
from collections.abc import Iterable
from pathlib import Path


def atomic_write_text(
    path: Path,
    content: str | Iterable[str],
    *,
    preserve_mtime: tuple[int, int] | None = None,
) -> None:
    """Write UTF-8 text via temp file + fsync + os.replace so partial writes never corrupt state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    try:
        existing_mode = path.stat().st_mode & 0o777
    except OSError:
        existing_mode = None

    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            if isinstance(content, str):
                tmp.write(content)
            else:
                tmp.writelines(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        if existing_mode is not None:
            os.chmod(tmp_path, existing_mode)
        if preserve_mtime is not None:
            os.utime(tmp_path, ns=preserve_mtime)
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise
