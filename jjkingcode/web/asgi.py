"""Single-process FastAPI host for the native Agent runtime and built workbench."""
from __future__ import annotations

import asyncio
import copy
import errno
import logging
import os
import secrets
import socket
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from jjkingcode.common.bootstrap import bootstrap
from jjkingcode.common.config import load_config
from jjkingcode.common.media import MediaError
from jjkingcode.web import api, db
from jjkingcode.web.routers import auth, chat, interactions, maps, platform, previews, session_files, sessions, speech, uploads
from jjkingcode.web.uploads import reap_uploads
from jjkingcode.web.security import SecurityMiddleware
from jjkingcode.web.gis_service import GisService
from jjkingcode.web.raster_service import RasterService

logger = logging.getLogger("jjkingcode.web.asgi")
WEB_DIR = Path(__file__).resolve().parent
DEFAULT_PORT = 8080


def shutdown_runtime():
    with api._chat_lock:
        chats = list(api._chat_sessions.values())
    for session in chats:
        session.request_stop()
    deadline = time.monotonic() + 15
    for session in chats:
        thread = getattr(session, "_agent_thread", None)
        if thread and thread.is_alive():
            thread.join(timeout=max(0, deadline - time.monotonic()))
        if session.is_idle():
            session.cleanup()
        else:
            # Startup recovery will mark it interrupted, not replay its effects.
            logger.warning("runtime stop not confirmed", extra={"session_id": session.session_id})


@asynccontextmanager
async def lifespan(app: FastAPI):
    from jjkingcode.web.logging_setup import setup_logging
    setup_logging()
    config = app.state.base_config
    if config is None:
        config = await asyncio.to_thread(load_config)
    app.state.base_config = copy.deepcopy(config)
    await asyncio.to_thread(bootstrap, config)
    await asyncio.to_thread(db.init_db)
    app.state.raster = RasterService()
    await asyncio.to_thread(api.initialize_web_tools)
    if app.state.no_auth and await asyncio.to_thread(db.repo.user_count) == 0:
        from jjkingcode.web.auth import hash_password
        password_hash = await asyncio.to_thread(hash_password, secrets.token_urlsafe(48))
        await asyncio.to_thread(db.repo.create_user, "local", password_hash, True)
    async def reaper():
        while True:
            await asyncio.sleep(10)
            await asyncio.to_thread(api.reap_stale_chat_sessions)
            await asyncio.to_thread(reap_uploads)
            await asyncio.to_thread(app.state.gis.reap)

    task = asyncio.create_task(reaper())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.to_thread(app.state.speech_runtime.close)
        app.state.gis.clear()
        if app.state.raster is not None:
            app.state.raster.close()
            app.state.raster = None
        await asyncio.to_thread(shutdown_runtime)


def create_app(*, base_config: dict | None = None, no_auth: bool = False,
               allowed_origins: tuple[str, ...] = (),
               dist_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="JjKingCode Web", version="1.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
    app.state.base_config = copy.deepcopy(base_config)
    app.state.no_auth = no_auth
    app.state.allowed_origins = allowed_origins
    app.state.speech_runtime = speech.SpeechRuntime()
    app.state.gis = GisService()
    app.state.raster = None
    app.add_middleware(SecurityMiddleware)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        payload = exc.detail if isinstance(exc.detail, dict) else {"error": str(exc.detail)}
        return JSONResponse(payload, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # Never echo raw passwords, attachment text or configuration values.
        errors = [{"field": list(item["loc"]), "type": item["type"]} for item in exc.errors()]
        return JSONResponse({"error": "invalid request", "details": errors}, status_code=400)

    @app.exception_handler(MediaError)
    async def business_error(request: Request, exc: MediaError):
        return JSONResponse({"error": exc.message, "code": exc.code,
                             "details": getattr(exc, "details", {})}, status_code=exc.status)

    @app.get("/health")
    def health():
        from jjkingcode.web.logging_setup import uptime_seconds
        try:
            db.repo.user_count()
            ok = True
        except Exception:
            ok = False
        return JSONResponse({"ok": ok, "db": "ok" if ok else "error",
                             "uptime_s": round(uptime_seconds(), 1)}, status_code=200 if ok else 503)

    @app.get("/metrics")
    def metrics():
        from jjkingcode.web.logging_setup import snapshot, uptime_seconds
        counters = snapshot()
        try:
            counters = {**counters, "users_total": db.repo.user_count()}
        except Exception:
            pass
        lines = ["# TYPE jjkingcode_uptime_seconds gauge",
                 f"jjkingcode_uptime_seconds {round(uptime_seconds(), 3)}"]
        for name, value in counters.items():
            lines.extend([f"# TYPE jjkingcode_{name} counter", f"jjkingcode_{name} {value}"])
        return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")

    for router in (auth.router, sessions.router, session_files.router, chat.router, interactions.router, maps.router, speech.router, uploads.router, previews.router, platform.router):
        app.include_router(router)

    dist = Path(dist_dir) if dist_dir is not None else WEB_DIR / "dist"
    app.state.dist_dir = dist
    if (WEB_DIR / "static").is_dir():
        app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="local-assets")
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets", check_dir=False), name="workbench-assets")

    def fixed_file(path: Path):
        def endpoint():
            return FileResponse(path)
        return endpoint

    for filename in ("favicon.ico", "favicon.png"):
        path = WEB_DIR / filename
        if path.is_file():
            app.add_api_route("/" + filename, fixed_file(path), methods=["GET"], include_in_schema=False)

    @app.get("/build-info.json", include_in_schema=False)
    def frontend_build_info():
        metadata = dist / "build-info.json"
        if not metadata.is_file():
            raise HTTPException(404, "frontend build metadata not found")
        return FileResponse(metadata, media_type="application/json", headers={"Cache-Control": "no-cache"})

    @app.get("/", include_in_schema=False)
    @app.get("/chat", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    def frontend():
        index = dist / "index.html"
        if not index.is_file():
            return JSONResponse({"error": "工作台尚未构建，请先构建 React 前端。"}, status_code=503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()


def start_server(port: int | None = None, host: str = "127.0.0.1", no_auth: bool = False) -> None:
    import uvicorn
    previous = os.environ.get("JJKINGCODE_WEB_SERVER")
    if previous == "1":
        raise RuntimeError("recursive Web server launch")
    os.environ["JJKINGCODE_WEB_SERVER"] = "1"
    listener = None
    try:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            listener = socket.create_server((host, DEFAULT_PORT if port is None else port), family=family)
        except OSError as exc:
            if port is not None or exc.errno != errno.EADDRINUSE:
                raise
            listener = socket.create_server((host, 0), family=family)
        run_port = listener.getsockname()[1]
        application = create_app(no_auth=no_auth)
        config = uvicorn.Config(application, host=host, port=run_port, workers=1,
            ws_max_size=256 * 1024, timeout_graceful_shutdown=20)
        display_host = f"[{host}]" if ":" in host else host
        print(f"农业科研 Agent 工作台：http://{display_host}:{run_port}/chat", flush=True)
        uvicorn.Server(config).run(sockets=[listener])
    finally:
        if listener is not None:
            listener.close()
        if previous is None:
            os.environ.pop("JJKINGCODE_WEB_SERVER", None)
        else:
            os.environ["JJKINGCODE_WEB_SERVER"] = previous
