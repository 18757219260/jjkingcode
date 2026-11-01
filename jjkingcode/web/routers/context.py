"""Request-scoped access to the native runtime, never client-supplied ownership."""
from __future__ import annotations

from fastapi import HTTPException
from starlette.requests import HTTPConnection

from jjkingcode.common.config import load_config
from jjkingcode.web.api import get_chat_session


def base_config(connection: HTTPConnection) -> dict:
    configured = getattr(connection.app.state, "base_config", None)
    return configured if configured is not None else load_config()


def owned_chat(sid: str, uid: int, connection: HTTPConnection):
    chat = get_chat_session(sid, uid, base_config(connection)) if sid else None
    if chat is None:
        raise HTTPException(404, "session not found")
    return chat
