"""Authenticated live speech transport; it never submits a chat prompt."""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import time
import uuid

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from jjkingcode.voice.qwen_asr import api_key
from jjkingcode.voice.streaming_asr import (
    AudioBudget, ERROR_MESSAGES, MAX_SECONDS, MAX_SEGMENTS, MAX_TEXT_CHARS,
    SpeechFailure, SpeechLeases, StreamingRecognizer,
)
from jjkingcode.web.security import allowed_origin, cookie_value, get_jwt_user_id, require_user, same_token
from jjkingcode.web.speech_protocol import (
    SPEECH_COMMAND, SpeechStart, SpeechReady, SpeechResult, SpeechError, SpeechEnd,
)
from .context import owned_chat

router = APIRouter(tags=["speech"])
logger = logging.getLogger("jjkingcode.web.speech")
START_TIMEOUT = 10
STOP_TIMEOUT = 10
IDLE_TIMEOUT = 15


class SpeechRuntime:
    def __init__(self):
        self.leases = SpeechLeases()
        self.workers = {}
        self.factory = StreamingRecognizer

    def close(self):
        for worker, (uid, speech_id) in tuple(self.workers.items()):
            try:
                worker.close()
            except Exception:
                logger.error("speech process termination not confirmed")
                continue
            self.workers.pop(worker, None)
            self.leases.release(uid, speech_id)


def _has_sdk() -> bool:
    return importlib.util.find_spec("dashscope") is not None


@router.get("/api/speech/capabilities")
def capabilities(request: Request, session_id: str, uid: int = Depends(require_user)):
    chat = owned_chat(session_id, uid, request)
    return {"configured": bool(api_key(chat.config)), "sdk_available": _has_sdk(),
            "sample_rate": 16000, "channels": 1, "format": "pcm_s16le",
            "max_seconds": MAX_SECONDS, "cloud_consent_required": True,
            "audio_saved": False, "connection_verified": False}


@router.websocket("/ws/speech")
async def websocket_speech(websocket: WebSocket):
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
    runtime = websocket.app.state.speech_runtime
    speech_id = uuid.uuid4().hex
    sid = "unknown"
    worker = None
    leased = False
    pending_receive = None
    starting = None
    close_code = 1000

    async def send(event):
        await asyncio.wait_for(websocket.send_json(event.model_dump()), timeout=3)

    async def finish_worker():
        nonlocal leased
        if worker is not None:
            await asyncio.to_thread(worker.close)
            runtime.workers.pop(worker, None)
        if leased:
            runtime.leases.release(uid, speech_id)
            leased = False

    try:
        first = await asyncio.wait_for(websocket.receive_text(), timeout=10)
        if len(first.encode("utf-8")) > 4096:
            raise SpeechFailure("invalid_message")
        start = SpeechStart.model_validate_json(first)
        sid = start.session_id
        if not same_token(cookie_value(cookie, "ccsrf"), start.csrf_token):
            close_code = 1008
            raise SpeechFailure("invalid_message")
        chat = await asyncio.to_thread(owned_chat, sid, uid, websocket)
        key = api_key(chat.config)
        if not key:
            raise SpeechFailure("not_configured")
        if len(key) > 8192:
            raise SpeechFailure("service_unavailable")
        if not _has_sdk():
            raise SpeechFailure("not_supported")
        runtime.leases.acquire(uid, speech_id)
        leased = True
        worker = runtime.factory()
        runtime.workers[worker] = (uid, speech_id)
        starting = asyncio.create_task(asyncio.to_thread(worker.start, key))
        await asyncio.shield(starting)
        key = None
        began = time.monotonic()
        ready = False
        budget = None
        stopped_at = None
        last_frame = began
        next_auth = began
        last_event = began
        segments = {}
        completed = set()
        pending_receive = asyncio.create_task(websocket.receive())
        while True:
            now = time.monotonic()
            if now >= next_auth:
                current_uid = 1 if no_auth else await asyncio.to_thread(get_jwt_user_id, cookie)
                if current_uid != uid:
                    close_code = 4401
                    raise SpeechFailure("authentication_expired")
                current_chat = await asyncio.to_thread(owned_chat, sid, uid, websocket)
                if current_chat is not chat:
                    raise SpeechFailure("session_unavailable")
                chat.last_active = now
                next_auth = now + 5
            for _ in range(32):
                event = worker.poll()
                if event is None:
                    break
                last_event = time.monotonic()
                kind = event.get("type")
                if kind == "ready":
                    if ready:
                        raise SpeechFailure("provider_error")
                    ready = True
                    budget = AudioBudget()
                    last_frame = time.monotonic()
                    await send(SpeechReady(session_id=sid, speech_id=speech_id))
                elif kind == "result":
                    result = SpeechResult(session_id=sid, speech_id=speech_id,
                                          segment_id=event["segment_id"], text=event["text"], final=event["final"])
                    if result.segment_id in completed:
                        continue
                    segments[result.segment_id] = result.text
                    if len(segments) > MAX_SEGMENTS or sum(map(len, segments.values())) > MAX_TEXT_CHARS:
                        raise SpeechFailure("backpressure")
                    if result.final:
                        completed.add(result.segment_id)
                    await send(result)
                elif kind == "error":
                    raise SpeechFailure(event.get("code") if event.get("code") in ERROR_MESSAGES else "provider_error")
                elif kind in {"end", "complete"}:
                    await finish_worker()
                    await send(SpeechEnd(session_id=sid, speech_id=speech_id,
                                         reason="stopped" if stopped_at is not None else "completed"))
                    return
            if not ready and now - began > START_TIMEOUT:
                raise SpeechFailure("timeout")
            if stopped_at is not None and now - stopped_at > STOP_TIMEOUT:
                raise SpeechFailure("timeout")
            if ready and stopped_at is None and (now - last_frame > IDLE_TIMEOUT or now - began > MAX_SECONDS + START_TIMEOUT):
                raise SpeechFailure("timeout")
            if not worker.is_alive() and now - last_event > .25:
                raise SpeechFailure("provider_error")
            done, _ = await asyncio.wait({pending_receive}, timeout=.02)
            if not done:
                continue
            message = pending_receive.result()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("bytes") is not None:
                if not ready or stopped_at is not None or budget is None:
                    raise SpeechFailure("invalid_audio")
                frame = message["bytes"]
                budget.accept(frame)
                worker.send_audio(frame)
                last_frame = time.monotonic()
            elif message.get("text") is not None:
                text = message["text"]
                if len(text.encode("utf-8")) > 1024:
                    raise SpeechFailure("invalid_message")
                command = SPEECH_COMMAND.validate_json(text)
                if command.speech_id != speech_id:
                    raise SpeechFailure("invalid_message")
                if command.type == "cancel":
                    await finish_worker()
                    await send(SpeechEnd(session_id=sid, speech_id=speech_id, reason="cancelled"))
                    return
                if stopped_at is None:
                    stopped_at = time.monotonic()
                    worker.finish()
            else:
                raise SpeechFailure("invalid_message")
            pending_receive = asyncio.create_task(websocket.receive())
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        close_code = 1001
    except (SpeechFailure, ValidationError, HTTPException, ValueError, asyncio.TimeoutError) as exc:
        code = exc.code if isinstance(exc, SpeechFailure) else (
            "session_unavailable" if isinstance(exc, HTTPException) else
            "timeout" if isinstance(exc, asyncio.TimeoutError) else "invalid_message")
        close_code = close_code if close_code != 1000 else 1008 if code == "invalid_message" else 1013
        try:
            await send(SpeechError(session_id=sid, speech_id=speech_id, code=code, message=ERROR_MESSAGES[code]))
            await send(SpeechEnd(session_id=sid, speech_id=speech_id, reason="failed"))
        except (RuntimeError, WebSocketDisconnect, asyncio.TimeoutError):
            pass
    except Exception:
        close_code = 1013
        try:
            await send(SpeechError(session_id=sid, speech_id=speech_id, code="service_unavailable",
                                   message=ERROR_MESSAGES["service_unavailable"]))
        except (RuntimeError, WebSocketDisconnect, asyncio.TimeoutError):
            pass
    finally:
        with anyio.CancelScope(shield=True):
            if starting is not None:
                await asyncio.gather(starting, return_exceptions=True)
            if pending_receive is not None:
                pending_receive.cancel()
                await asyncio.gather(pending_receive, return_exceptions=True)
            cleaned = True
            if worker is not None:
                try:
                    await asyncio.to_thread(worker.close)
                except Exception:
                    cleaned = False
                    close_code = 1011
                    logger.error("speech process termination not confirmed")
                else:
                    runtime.workers.pop(worker, None)
            if leased and cleaned:
                runtime.leases.release(uid, speech_id)
            try:
                await websocket.close(code=close_code)
            except (RuntimeError, WebSocketDisconnect):
                pass
