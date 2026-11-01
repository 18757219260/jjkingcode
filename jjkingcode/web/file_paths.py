"""Server-selected asset locations; filenames never select a host directory."""
from __future__ import annotations

import re

from jjkingcode.common.media import MediaError


def safe_filename(name: str) -> str:
    return re.sub(r"[^\w.\-]", "_", name)[-100:] or "input"


def asset_parts(uid: int, sid: str, scope: str) -> tuple[str, ...]:
    if scope == "upload":
        return ("data_assets", str(uid))
    if scope == "input":
        return ("sessions", str(uid), sid, "skill_inputs")
    raise MediaError("资料存储类型无效", code="data_asset_unavailable", status=409)


def asset_name(identifier: str, filename: str, scope: str) -> str:
    return identifier + ("_" + safe_filename(filename) if scope == "input" else ".bin")
