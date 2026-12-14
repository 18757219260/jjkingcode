"""Authenticated live speech transport & credential/hotword management; never submits a chat prompt."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
import uuid

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from jjkingcode.voice import xasr
from jjkingcode.voice.asr_backends import (
    BACKENDS,
    LOCAL_BACKEND_ID,
    RECORDING_SETTING,
    SPEECH_SETTING,
    active_backend,
    choices,
    selected,
)
from jjkingcode.voice.keyterms import KEYTERM_PACKS, keyterm_packs_meta, resolve_speech_keyterms, sanitize_keyterms
from jjkingcode.voice.pcm import CHANNELS, SAMPLE_RATE
from jjkingcode.voice.ws_adapters import build_dashscope_url
from jjkingcode.voice.streaming_asr import (
    AudioBudget,
    ERROR_MESSAGES,
    MAX_SECONDS,
    MAX_SEGMENT_CHARS,
    MAX_SEGMENTS,
    MAX_TEXT_CHARS,
    SpeechFailure,
    SpeechLeases,
)
from jjkingcode.web import api, db
from jjkingcode.web.protocol import Identifier, PublicModel
from jjkingcode.web.security import LOCAL_OWNER_ID, allowed_host, allowed_origin, cookie_value, require_user, same_token
from jjkingcode.web.speech_protocol import (
    SPEECH_COMMAND,
    SpeechEnd,
    SpeechError,
    SpeechReady,
    SpeechResult,
    SpeechStart,
    SpeechTargetFingerprint,
)
from .context import owned_chat

router = APIRouter(tags=["speech"])
logger = logging.getLogger("jjkingcode.web.speech")
START_TIMEOUT = 10
STOP_TIMEOUT = 10
IDLE_TIMEOUT = 15


class SpeechCredentialReq(PublicModel):
    session_id: Identifier
    credentials: dict[str, str]
    activate: bool = True
    confirm_cloud_target: bool = False
    target_fingerprint: SpeechTargetFingerprint | None = None


class SpeechRuntime:
    def __init__(self):
        self.leases = SpeechLeases()
        self.local_model = xasr.LiveModel()
        self.workers = {}
        self.factory = None  # Optional test/embedding override; production uses the selected adapter.

    def local_worker(self):
        return xasr.LiveSession(self.local_model)

    def prewarm(self, config):
        backend = active_backend(config, mode='live')
        if self.factory is None and backend and backend.live_factory is xasr.XasrWorker:
            try:
                self.local_model.prewarm()
            except Exception:
                logger.warning('Local ASR warmup unavailable; will retry on demand')

    def close(self):
        self.local_model.close()
        for worker, (uid, speech_id) in tuple(self.workers.items()):
            try:
                worker.close()
            except Exception:
                logger.error("speech process termination not confirmed")
                continue
            self.workers.pop(worker, None)
            self.leases.release(uid, speech_id)


def _hydrate_speech_credentials(chat, uid: int) -> None:
    try:
        speech_creds = api.refresh_user_speech_credentials(uid)
        chat.config["_speech_credentials"] = speech_creds
    except Exception:
        pass


def _capabilities_payload(config: dict) -> dict:
    active = active_backend(config, mode="live")
    rec_active = selected(config, RECORDING_SETTING)
    all_items = choices(SPEECH_SETTING)
    all_backends = [item.public(config) for item in all_items]
    by_id = {item["id"]: item for item in all_backends}
    live = {
        "selected": active.id if active else None,
        "backends": [by_id[item.id] for item in all_items if item.live_factory is not None],
    }
    rec = {
        "selected": rec_active.id if rec_active else None,
        "backends": [
            (item.public(config, mode="recording") if item.recording_probe is not None else by_id[item.id])
            for item in all_items if item.transcribe is not None
        ],
    }
    active_pub = by_id.get(active.id) if active else None
    local_rec_pub = next((item for item in rec["backends"] if item["id"] == LOCAL_BACKEND_ID), None)

    raw_packs = config.get("speech_keyterm_packs")
    selected_packs = (
        [p for p in raw_packs if isinstance(p, str) and p in KEYTERM_PACKS]
        if isinstance(raw_packs, list)
        else ["agri", "rs_gis", "crop_model"]
    )
    custom_terms = sanitize_keyterms(config.get("speech_custom_keyterms") or [], max_terms=200)
    send_custom = config.get("speech_send_custom_keyterms_to_cloud") is not False
    effective = (resolve_speech_keyterms(config, cloud=True, limit=active.hotword_limit)
                 if active and active.cloud and active.hotword_mode != "none" else [])
    return {
        "selected": active.id if active else None,
        "backends": all_backends,
        "local_file_engine": (local_rec_pub or {}).get("file_engine") or "none",
        "hotwords": {
            "packs": keyterm_packs_meta(),
            "selected_packs": selected_packs,
            "custom_terms": custom_terms,
            "custom_count": len(custom_terms),
            "send_custom_to_cloud": send_custom,
            "effective_count": len(effective),
        },
        "configured": bool(active_pub and active_pub["configured"]),
        "sdk_available": bool(active_pub and active_pub["sdk_available"]),
        "recording": rec,
        "live": live,
        "sample_rate": SAMPLE_RATE,
        "channels": CHANNELS,
        "format": "pcm_s16le",
        "max_seconds": MAX_SECONDS,
        "cloud_consent_required": bool(
            active and active.cloud and not (active_pub and active_pub.get("cloud_consent_granted"))
        ),
        "audio_saved": False,
        "connection_verified": False,
    }


def _start_worker(worker, creds: dict, legacy_key: str, keyterms: list[str], config: dict):
    sig = inspect.signature(worker.start)
    params = sig.parameters
    if "keyterms" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        kwargs: dict = {"keyterms": keyterms}
        if "config" in params:
            kwargs["config"] = config
        return worker.start(creds, **kwargs)
    return worker.start(legacy_key)


@router.get("/api/speech/capabilities")
def capabilities(request: Request, session_id: str, uid: int = Depends(require_user)):
    chat = owned_chat(session_id, uid, request)
    _hydrate_speech_credentials(chat, uid)
    return _capabilities_payload(dict(chat.config))


@router.put("/api/speech/credentials/{backend_id}")
def put_speech_credentials(
    backend_id: str,
    body: SpeechCredentialReq,
    request: Request,
    uid: int = Depends(require_user),
):
    backend = BACKENDS.get(backend_id)
    if backend is None:
        raise HTTPException(404, "语音引擎不存在")
    if not backend.cloud:
        raise HTTPException(400, "本地引擎不需要配置云端凭据")
    chat = owned_chat(body.session_id, uid, request)
    allowed_fields = {f.name for f in backend.credential_fields}
    if set(body.credentials) - allowed_fields:
        raise HTTPException(400, "包含未知凭据字段")
    for field_name, val in body.credentials.items():
        if not isinstance(val, str) or len(val) > MAX_SEGMENT_CHARS or any(c in val for c in ("\n", "\r", "\x00")):
            raise HTTPException(400, f"凭据字段 {field_name} 必须是有界的单行文本")

    _hydrate_speech_credentials(chat, uid)
    existing = dict(chat.config.get("_speech_credentials", {}).get(backend_id, {}))
    for field_name, val in body.credentials.items():
        stripped = val.strip()
        if stripped:
            existing[field_name] = stripped
        else:
            existing.pop(field_name, None)

    if backend_id == "dashscope":
        try:
            build_dashscope_url(existing.get("workspace_id", ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    provider_key = f"speech:{backend_id}"
    if existing:
        db.repo.set_credential(uid, provider_key, json.dumps(existing, ensure_ascii=False))
    else:
        db.repo.delete_credential(uid, provider_key)

    _hydrate_speech_credentials(chat, uid)
    pub = backend.public(dict(chat.config))
    cfg_updates: dict = {}
    if body.activate and pub["configured"]:
        cfg_updates[SPEECH_SETTING] = backend_id
    fingerprint = pub.get("target_fingerprint")
    if pub["configured"] and fingerprint:
        cfg_updates["speech_cloud_consent_target"] = fingerprint
    if cfg_updates:
        chat.update_config(cfg_updates)
    return _capabilities_payload(dict(chat.config))


@router.delete("/api/speech/credentials/{backend_id}")
def delete_speech_credentials(
    backend_id: str,
    session_id: str,
    request: Request,
    uid: int = Depends(require_user),
):
    backend = BACKENDS.get(backend_id)
    if backend is None:
        raise HTTPException(404, "语音引擎不存在")
    if not backend.cloud:
        raise HTTPException(400, "本地引擎不需要配置云端凭据")
    chat = owned_chat(session_id, uid, request)
    db.repo.delete_credential(uid, f"speech:{backend_id}")
    _hydrate_speech_credentials(chat, uid)
    api.clear_speech_default_for_backend(uid, backend_id, dict(chat.config))
    current = active_backend(dict(chat.config), mode="live")
    cfg_updates: dict = {}
    if current and current.id == backend_id and not backend.public(dict(chat.config))["configured"]:
        cfg_updates[SPEECH_SETTING] = LOCAL_BACKEND_ID
    if str(chat.config.get("speech_cloud_consent_target") or "").startswith(f"{backend_id}|"):
        cfg_updates["speech_cloud_consent_target"] = ""
    if cfg_updates:
        chat.update_config(cfg_updates)
    return _capabilities_payload(dict(chat.config))


@router.websocket("/ws/speech")
async def websocket_speech(websocket: WebSocket):
    if not allowed_host(websocket.scope, websocket.headers.get("host")) \
            or not allowed_origin(websocket.scope, websocket.headers.get("origin")):
        await websocket.close(code=1008)
        return
    cookie = websocket.headers.get("cookie", "")
    uid = LOCAL_OWNER_ID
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
        nonlocal worker, leased
        current = worker
        cleaned = True
        try:
            if current is not None:
                await asyncio.to_thread(current.close)
        except Exception:
            cleaned = False
            raise
        else:
            worker = None
            if current is not None:
                runtime.workers.pop(current, None)
        finally:
            if leased and cleaned:
                runtime.leases.release(uid, speech_id)
                leased = False

    try:
        first = await asyncio.wait_for(websocket.receive_text(), timeout=10)
        startup_requested = time.monotonic()
        if len(first.encode("utf-8")) > 4096:
            raise SpeechFailure("invalid_message")
        start = SpeechStart.model_validate_json(first)
        sid = start.session_id
        if not same_token(cookie_value(cookie, "ccsrf"), start.csrf_token):
            close_code = 1008
            raise SpeechFailure("invalid_message")
        chat = await asyncio.to_thread(owned_chat, sid, uid, websocket)
        await asyncio.to_thread(_hydrate_speech_credentials, chat, uid)
        config = dict(chat.config)
        backend = active_backend(config, mode="live")
        if backend is None or backend.id != start.backend:
            raise SpeechFailure("not_configured")
        if backend.cloud:
            if start.cloud_consent is not True:
                raise SpeechFailure("invalid_message")
            creds, _ = backend.resolve_credentials(config)
            pub = backend.public(config)
            if not pub["configured"]:
                raise SpeechFailure("not_configured")
            if not pub["sdk_available"]:
                raise SpeechFailure("not_supported")
            if not pub["cloud_consent_granted"] or start.target_fingerprint != pub["target_fingerprint"]:
                raise SpeechFailure("target_confirmation_required")
            legacy_key = (
                creds.get("api_key")
                or creds.get("access_key")
                or creds.get("access_key_secret")
                or creds.get("client_secret")
                or ""
            )
            if len(legacy_key) > MAX_SEGMENT_CHARS:
                raise SpeechFailure("service_unavailable")
        else:
            creds = {}
            legacy_key = ""
            pub = backend.public(config)
            if not pub["sdk_available"]:
                raise SpeechFailure("not_supported")
            if not pub["configured"]:
                raise SpeechFailure("not_configured")

        factory = runtime.factory or backend.live_factory
        if runtime.factory is None and factory is xasr.XasrWorker:
            factory = runtime.local_worker
        if factory is None:
            raise SpeechFailure("not_supported")
        keyterms = (resolve_speech_keyterms(config, cloud=True, limit=backend.hotword_limit,
                                             active_skill=getattr(chat, "_selected_skill", None))
                    if backend.cloud and backend.hotword_mode != "none" else [])
        runtime.leases.acquire(uid, speech_id)
        leased = True
        worker = factory()
        runtime.workers[worker] = (uid, speech_id)
        starting = asyncio.create_task(
            asyncio.to_thread(_start_worker, worker, creds, legacy_key, keyterms, config)
        )
        await asyncio.shield(starting)
        creds = {}
        legacy_key = ""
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
                    last_frame = time.monotonic()
                    # Local clients may replay a bounded prefix collected while the model loaded.
                    # Only server-observed wait earns credit, and never for a cloud adapter.
                    credit = 0 if backend.cloud else min(START_TIMEOUT, last_frame - startup_requested)
                    budget = AudioBudget(now=last_frame, startup_credit=credit)
                    await send(SpeechReady(session_id=sid, speech_id=speech_id))
                elif kind == "result":
                    result = SpeechResult(
                        session_id=sid,
                        speech_id=speech_id,
                        segment_id=event["segment_id"],
                        text=event["text"],
                        final=event["final"],
                    )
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
                    await send(
                        SpeechEnd(
                            session_id=sid,
                            speech_id=speech_id,
                            reason="stopped" if stopped_at is not None else "completed",
                        )
                    )
                    return
            if not ready and now - began > START_TIMEOUT:
                raise SpeechFailure("timeout")
            if stopped_at is not None and now - stopped_at > STOP_TIMEOUT:
                raise SpeechFailure("timeout")
            if ready and stopped_at is None and (now - last_frame > IDLE_TIMEOUT or now - began > MAX_SECONDS + START_TIMEOUT):
                raise SpeechFailure("timeout")
            if not worker.is_alive() and now - last_event > 0.25:
                raise SpeechFailure("provider_error")
            done, _ = await asyncio.wait({pending_receive}, timeout=0.02)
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
                await asyncio.to_thread(worker.send_audio, frame)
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
                    await asyncio.to_thread(worker.finish)
            else:
                raise SpeechFailure("invalid_message")
            pending_receive = asyncio.create_task(websocket.receive())
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        close_code = 1001
    except (SpeechFailure, ValidationError, HTTPException, ValueError, asyncio.TimeoutError) as exc:
        code = (
            exc.code
            if isinstance(exc, SpeechFailure)
            else (
                "session_unavailable"
                if isinstance(exc, HTTPException)
                else "timeout"
                if isinstance(exc, asyncio.TimeoutError)
                else "invalid_message"
            )
        )
        close_code = close_code if close_code != 1000 else 1008 if code == "invalid_message" else 1013
        try:
            await send(SpeechError(session_id=sid, speech_id=speech_id, code=code, message=ERROR_MESSAGES[code]))
            await send(SpeechEnd(session_id=sid, speech_id=speech_id, reason="failed"))
        except (RuntimeError, WebSocketDisconnect, asyncio.TimeoutError):
            pass
    except Exception:
        close_code = 1013
        try:
            await send(
                SpeechError(
                    session_id=sid,
                    speech_id=speech_id,
                    code="service_unavailable",
                    message=ERROR_MESSAGES["service_unavailable"],
                )
            )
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
