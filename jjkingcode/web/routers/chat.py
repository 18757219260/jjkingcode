"""HTTP and WebSocket adapters for the existing synchronous chat runtime."""
from __future__ import annotations

import asyncio
import json
import logging
import time

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from pydantic import Field, JsonValue, ValidationError

from jjkingcode.common.media import MediaError
from jjkingcode.web.api import create_chat_session, get_available_models
from jjkingcode.web.asgi_bridge import ChatSessionBridge
from jjkingcode.web.protocol import (
    GatewayCatalogue, GatewayRefreshRequest,
    CLIENT_COMMAND, ClientSubscribeCmd, FileReference, Identifier, MapContextRef, PublicModel, RequestKey,
)
from jjkingcode.web.security import (
    allowed_origin, cookie_value, get_jwt_user_id, require_user, same_token,
)
from .context import base_config, owned_chat

logger = logging.getLogger("jjkingcode.web.chat")
router = APIRouter(tags=["chat"])


class PromptReq(PublicModel):
    prompt: str = Field(default="", max_length=32768)
    session_id: str = ""
    attachment_ids: list[Identifier] = Field(default_factory=list, max_length=5)
    file_refs: list[FileReference] = Field(default_factory=list, max_length=10)
    map_context: MapContextRef | None = None
    skill_name: str | None = Field(default=None, min_length=1, max_length=160)
    request_key: RequestKey | None = None


class StopReq(PublicModel):
    session_id: Identifier
    run_id: Identifier | None = None


class ApproveReq(PublicModel):
    session_id: Identifier
    granted: bool
    request_id: Identifier
    run_id: Identifier | None = None


class ConfigUpdateReq(PublicModel):
    session_id: Identifier
    config: dict[str, JsonValue]


def slash_events(bridge: ChatSessionBridge, snapshot: dict, completed_cursor: int | None):
    try:
        yield "data: " + json.dumps(snapshot, ensure_ascii=False) + "\n\n"
        while completed_cursor is None or bridge.cursor < completed_cursor:
            event = bridge.poll()
            if event is None:
                yield ": keepalive\n\n"
                continue
            yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
            if event["type"] == "status" and event["data"]["state"] == "idle":
                break
        yield 'data: {"type":"done"}\n\n'
    finally:
        bridge.unsubscribe()


@router.post("/api/prompt")
def post_prompt(body: PromptReq, request: Request, uid: int = Depends(require_user)):
    chat = owned_chat(body.session_id, uid, request) if body.session_id else create_chat_session(base_config(request), uid)
    if body.prompt.startswith("/") and body.skill_name is None:
        if body.attachment_ids or body.file_refs or body.map_context is not None:
            raise HTTPException(400, "附件、资料和地图请随普通聊天消息发送，不与斜杠命令混用")
        if not chat.is_idle():
            raise HTTPException(409, "agent is busy")
        bridge = ChatSessionBridge(chat)
        snapshot = bridge.attach()
        streaming = False
        try:
            if not chat.submit_prompt(body.prompt, request_key=body.request_key):
                raise HTTPException(409, "agent is busy")
            with chat._sub_lock:
                response_cursor = chat._event_cursor
                completed_cursor = response_cursor if chat.is_idle() else None
            if "text/event-stream" in request.headers.get("accept", ""):
                streaming = True
                return StreamingResponse(slash_events(bridge, snapshot, completed_cursor),
                    media_type="text/event-stream", headers={"Cache-Control": "private, no-cache"},
                    background=BackgroundTask(bridge.unsubscribe))
            events = [snapshot]
            while bridge.cursor < response_cursor and bridge.has_pending():
                event = bridge.poll()
                if event is not None:
                    events.append(event)
            return {"session_id": chat.session_id, "events": events}
        finally:
            if not streaming:
                bridge.unsubscribe()
    has_input = bool(body.prompt or body.attachment_ids or body.file_refs or body.map_context or body.skill_name)
    if has_input and not chat.submit_prompt(body.prompt, body.attachment_ids,
                                           body.skill_name, body.request_key,
                                           **({"file_refs": body.file_refs} if body.file_refs else {}),
                                           **({"map_context": body.map_context} if body.map_context is not None else {})):
        raise HTTPException(409, {"error": "agent is busy", "session_id": chat.session_id})
    return {"session_id": chat.session_id,
            "run_id": chat.accepted_run_id(body.request_key) if has_input else None}


@router.post("/api/stop")
def post_stop(body: StopReq, request: Request, uid: int = Depends(require_user)):
    session = owned_chat(body.session_id, uid, request)
    with session._turn_lock:
        active = getattr(session, "_active_run", None)
        actual = active["id"] if active else None
        if "run_id" in body.model_fields_set and body.run_id != actual:
            return {"stopping": False}
        return {"stopping": session.request_stop(run_id=body.run_id)}


@router.post("/api/approve")
def post_approve(body: ApproveReq, request: Request, uid: int = Depends(require_user)):
    chat = owned_chat(body.session_id, uid, request)
    with chat._turn_lock:
        pending = getattr(chat, "_pending_permission", None)
        if "run_id" in body.model_fields_set and (not pending or pending.get("run_id") != body.run_id):
            raise HTTPException(409, "approval request expired or changed")
        if not chat.approve_permission(body.granted, body.request_id):
            raise HTTPException(409, "approval request expired or changed")
    return {"ok": True}


@router.get("/api/config")
def get_config(request: Request, sid: str | None = None, session_id: str | None = None, uid: int = Depends(require_user)):
    if sid and session_id and sid != session_id:
        raise HTTPException(400, "conflicting session identifiers")
    return owned_chat(sid or session_id or "", uid, request).get_safe_config()


@router.patch("/api/config")
def patch_config(body: ConfigUpdateReq, request: Request, uid: int = Depends(require_user)):
    try:
        return owned_chat(body.session_id, uid, request).update_config(body.config)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/models")
def get_models(uid: int = Depends(require_user)):
    return {"providers": get_available_models(user_id=uid)}


@router.post('/api/models/refresh')
def refresh_models(body: GatewayRefreshRequest, request: Request, uid: int = Depends(require_user)):
    from jjkingcode.core.gateway_models import refresh
    chat = owned_chat(body.session_id, uid, request)
    try:
        return GatewayCatalogue.model_validate(refresh(uid, body.provider, dict(chat.config))).model_dump(mode='json')
    except MediaError as exc:
        raise HTTPException(exc.status, exc.message) from None


@router.websocket("/ws")
async def websocket_chat(websocket: WebSocket):
    if not allowed_origin(websocket.scope, websocket.headers.get("origin")):
        await websocket.close(code=1008)
        return
    cookie = websocket.headers.get("cookie", "")
    no_auth = getattr(websocket.app.state, "no_auth", False)
    uid = 1 if no_auth else await asyncio.to_thread(get_jwt_user_id, cookie)
    if uid is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    bridge = None
    tasks = []
    send_lock = asyncio.Lock()
    close_code = 1000

    async def send(event):
        async with send_lock:
            await asyncio.wait_for(websocket.send_json(event), timeout=10)

    async def receive_text():
        text = await websocket.receive_text()
        if len(text.encode("utf-8")) > 256 * 1024:
            raise ValueError("WebSocket message too large")
        return text

    try:
        first = await asyncio.wait_for(receive_text(), timeout=10)
        command = ClientSubscribeCmd.model_validate_json(first)
        if not same_token(cookie_value(cookie, "ccsrf"), command.csrf_token):
            close_code = 1008
            return
        chat = await asyncio.to_thread(owned_chat, command.session_id, uid, websocket)
        bridge = ChatSessionBridge(chat)
        snapshot = await asyncio.to_thread(bridge.subscribe_snapshot, command)
        await send(snapshot)

        async def event_sender():
            last_sent = time.monotonic()
            while True:
                event = await asyncio.to_thread(bridge.poll)
                if event is not None:
                    await send(event)
                    last_sent = time.monotonic()
                elif time.monotonic() - last_sent >= 15:
                    await send(bridge.watermark())
                    last_sent = time.monotonic()

        async def command_receiver():
            while True:
                client = CLIENT_COMMAND.validate_json(await receive_text())
                current_uid = 1 if no_auth else await asyncio.to_thread(get_jwt_user_id, cookie)
                if current_uid != uid:
                    raise PermissionError("authentication expired")
                reply = await asyncio.to_thread(bridge.handle_command, client)
                await send(reply)

        tasks = [asyncio.create_task(event_sender()), asyncio.create_task(command_receiver())]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        # Cancelling the connection is not cancelling its native Agent run.
        close_code = 1001
    except (ValidationError, ValueError, asyncio.TimeoutError, UnicodeError):
        close_code = 1008
    except PermissionError:
        close_code = 4401
    except HTTPException:
        close_code = 4404
    except MediaError as exc:
        close_code = 1013 if exc.code == "session_instance_changed" else 4404
    except Exception as exc:
        close_code = 1013
        logger.warning("chat transport requires resynchronization", extra={"category": type(exc).__name__})
    finally:
        # AnyIO cancellation is level-triggered: protect the actual unsubscribe,
        # not just creation of its worker, before returning the ASGI connection.
        with anyio.CancelScope(shield=True):
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if bridge is not None:
                await asyncio.to_thread(bridge.unsubscribe)
            try:
                await websocket.close(code=close_code)
            except (RuntimeError, WebSocketDisconnect):
                pass
