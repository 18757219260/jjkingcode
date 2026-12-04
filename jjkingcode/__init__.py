"""JjKingCode: the native Agent runtime and Web workbench."""
from __future__ import annotations

from pathlib import Path


def _read_version() -> str:
    try:
        project = Path(__file__).resolve().parent.parent / "pyproject.toml"
        for line in project.read_text(encoding="utf-8").splitlines():
            if line.startswith("version"):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except (OSError, ValueError):
        pass
    try:
        from importlib.metadata import version
        return version("agri-structured-note")
    except Exception:
        return "0.0.0"


VERSION = __version__ = _read_version()
