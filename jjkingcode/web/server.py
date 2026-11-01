"""Stable CLI entry point for the single FastAPI/Uvicorn Web runtime.

HTTP, chat WebSocket and speech transports live in the ASGI application. This
module deliberately contains no second server, socket framing or HTML renderer.
"""
from __future__ import annotations


def start_web_server(port: int | None = None, host: str = "127.0.0.1",
                     no_auth: bool = False) -> None:
    from jjkingcode.web.asgi import start_server
    start_server(port=port, host=host, no_auth=no_auth)
