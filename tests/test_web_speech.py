"""Opt-in speech contracts, real ASGI transport and killable offline workers."""
from __future__ import annotations

import json
import multiprocessing as mp
import os
from dataclasses import replace
from pathlib import Path
import queue
import signal
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from test_fastapi_web import web_app, register, new_session
from jjkingcode.voice.asr_backends import BACKENDS
from jjkingcode.web import api
from jjkingcode.web.routers import speech
from jjkingcode.web.speech_protocol import SpeechStart, SPEECH_EVENT
from jjkingcode.voice.streaming_asr import (
    AudioBudget, SpeechFailure, SpeechLeases, StreamingRecognizer, recognition_callback,
)


def start_message(client, sid, **changes):
    return {"type": "start", "session_id": sid, "request_key": "offline-speech-12345",
            "csrf_token": client.cookies["ccsrf"], "backend": "dashscope", "cloud_consent": True, **changes}


class OfflineWorker:
    def __init__(self):
        self.events = queue.Queue()
        self.frames = []
        self.closed = False
        self.hang = False

    def start(self, key):
        assert key == "offline-speech-secret"
        self.events.put({"type": "ready"})

    def send_audio(self, frame):
        self.frames.append(frame)
        self.events.put({"type": "result", "segment_id": 0, "text": "水稻", "final": False})
        self.events.put({"type": "result", "segment_id": 0, "text": "水稻施肥2斤。", "final": True})

    def finish(self):
        if not self.hang:
            self.events.put({"type": "end"})

    def poll(self):
        try:
            return self.events.get_nowait()
        except queue.Empty:
            return None

    def is_alive(self):
        return not self.closed

    def close(self):
        self.closed = True


@pytest.fixture
def speech_app(web_app, monkeypatch):
    client, app, root = web_app
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setitem(BACKENDS, 'dashscope', replace(BACKENDS['dashscope'],
        probe=lambda config: {"configured": bool(config.get('dashscope_api_key')), "sdk": True,
                              "available": bool(config.get('dashscope_api_key'))}))
    user, headers = register(client)
    sid = new_session(client, headers)
    api.get_chat_session(sid, user["id"]).config.update(dashscope_api_key="offline-speech-secret",
                                                         speech_live_backend="dashscope")
    workers = []

    def factory():
        worker = OfflineWorker()
        workers.append(worker)
        return worker

    app.state.speech_runtime.factory = factory
    return client, app, sid, workers, headers


@pytest.mark.parametrize("consent", [False, None, "true", 1])
def test_speech_requires_explicit_boolean_consent(consent):
    with pytest.raises(ValidationError):
        SpeechStart.model_validate({"type": "start", "session_id": "sid", "request_key": "offline-key",
                                    "csrf_token": "offline-csrf-token", "backend": "dashscope", "cloud_consent": consent})


@pytest.mark.parametrize("changes", [{"sample_rate": 48000}, {"channels": 2},
    {"api_key": "not-accepted"}, {"user_id": 12}, {"format": "wav"}])
def test_speech_rejects_wrong_audio_and_client_identity(changes):
    with pytest.raises(ValidationError):
        SpeechStart.model_validate({"type": "start", "session_id": "sid", "request_key": "offline-key",
                                    "csrf_token": "offline-csrf-token", "backend": "dashscope", "cloud_consent": True, **changes})


def test_speech_capabilities_never_return_key_or_claim_cloud_verified(speech_app):
    client, _, sid, workers, _ = speech_app
    response = client.get(f"/api/speech/capabilities?session_id={sid}")
    assert response.status_code == 200
    assert response.json()["configured"] is True
    assert response.json()["audio_saved"] is False
    assert response.json()["connection_verified"] is False
    assert "offline-speech-secret" not in response.text
    assert workers == []


def test_real_ws_speech_has_typed_partial_final_and_no_chat_side_effect(speech_app):
    client, app, sid, workers, _ = speech_app
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
        connection.send_json(start_message(client, sid))
        ready = connection.receive_json()
        SPEECH_EVENT.validate_python(ready)
        assert ready["type"] == "ready"
        assert ready["session_id"] == sid
        connection.send_bytes(b"\0\0" * 1600)
        partial, final = connection.receive_json(), connection.receive_json()
        assert partial["text"] == "水稻" and partial["final"] is False
        assert final["text"] == "水稻施肥2斤。" and final["final"] is True
        SPEECH_EVENT.validate_python(partial)
        SPEECH_EVENT.validate_python(final)
        connection.send_json({"type": "stop", "speech_id": ready["speech_id"]})
        assert connection.receive_json()["reason"] == "stopped"
    assert workers[0].closed and len(workers[0].frames) == 1
    assert not app.state.speech_runtime.workers
    assert client.get(f"/api/runs?session_id={sid}").json()["runs"] == []
    assert client.get(f"/api/sessions/{sid}").json()["messages"] == []


def test_speech_rejects_untrusted_origin_before_start(speech_app):
    client, _, _, workers, _ = speech_app
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/speech", headers={"Origin": "https://untrusted.invalid"}):
            pass
    assert workers == []


@pytest.mark.parametrize("changes", [{"cloud_consent": False}, {"csrf_token": "wrong-csrf-0123456789"}])
def test_speech_consent_and_csrf_fail_before_worker(speech_app, changes):
    client, _, sid, workers, _ = speech_app
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
        connection.send_json(start_message(client, sid, **changes))
        error = connection.receive_json()
        assert error["type"] == "error" and error["code"] == "invalid_message"
    assert workers == []


def test_speech_declines_stale_backend_before_worker(speech_app):
    client, _, sid, workers, _ = speech_app
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
        connection.send_json(start_message(client, sid, backend="whisper_local"))
        assert connection.receive_json()["code"] == "not_configured"
    assert workers == []


def test_speech_key_does_not_enable_unselected_backend(speech_app):
    client, _, sid, workers, _ = speech_app
    for chat in api._chat_sessions.values():
        chat.config.pop("speech_live_backend", None)
        chat.config.pop("speech_backend", None)
    assert client.get(f"/api/speech/capabilities?session_id={sid}").json()['live']['selected'] == 'whisper_local'
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
        connection.send_json(start_message(client, sid))
        assert connection.receive_json()["code"] == "not_configured"
    assert workers == []


def test_speech_missing_key_does_not_start_worker(speech_app):
    client, _, sid, workers, _ = speech_app
    for chat in api._chat_sessions.values():
        chat.config.pop("dashscope_api_key", None)
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
        connection.send_json(start_message(client, sid))
        assert connection.receive_json()["code"] == "not_configured"
    assert workers == []


def test_speech_owner_is_checked_before_worker(speech_app):
    client, app, sid, workers, _ = speech_app
    visitor = TestClient(app)
    try:
        register(visitor, "speechvisitor")
        assert visitor.get(f"/api/speech/capabilities?session_id={sid}").status_code == 404
        with visitor.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
            connection.send_json(start_message(visitor, sid))
            assert connection.receive_json()["code"] == "session_unavailable"
    finally:
        visitor.close()
    assert workers == []


def test_speech_quota_cancel_and_disconnect_reclaim_worker(speech_app):
    client, app, sid, workers, _ = speech_app
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as first:
        first.send_json(start_message(client, sid))
        ready = first.receive_json()
        with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as second:
            second.send_json(start_message(client, sid))
            assert second.receive_json()["code"] == "quota_exceeded"
        first.send_json({"type": "cancel", "speech_id": ready["speech_id"]})
        assert first.receive_json()["reason"] == "cancelled"
    assert workers[0].closed and not app.state.speech_runtime.workers
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as third:
        third.send_json(start_message(client, sid))
        assert third.receive_json()["type"] == "ready"
    assert workers[-1].closed and not app.state.speech_runtime.workers


@pytest.mark.parametrize("frame", [b"x", b"\0" * (16384 + 2)])
def test_speech_rejects_malformed_pcm_and_cleans_up(speech_app, frame):
    client, _, sid, workers, _ = speech_app
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
        connection.send_json(start_message(client, sid))
        connection.receive_json()
        connection.send_bytes(frame)
        assert connection.receive_json()["code"] == "invalid_audio"
    assert workers[0].closed and workers[0].frames == []


def test_speech_stop_timeout_closes_worker_not_false_success(speech_app, monkeypatch):
    client, _, sid, workers, _ = speech_app
    monkeypatch.setattr(speech, "STOP_TIMEOUT", .05)
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
        connection.send_json(start_message(client, sid))
        ready = connection.receive_json()
        workers[0].hang = True
        connection.send_json({"type": "stop", "speech_id": ready["speech_id"]})
        assert connection.receive_json()["code"] == "timeout"
        assert connection.receive_json()["reason"] == "failed"
    assert workers[0].closed


def test_audio_budget_caps_ahead_of_time_frames_and_total():
    budget = AudioBudget(now=0)
    budget.accept(b"\0" * 16000, now=0)
    for _ in range(3):
        budget.accept(b"\0" * 16000, now=0)
    with pytest.raises(SpeechFailure, match="速率"):
        budget.accept(b"\0\0", now=0)
    with pytest.raises(SpeechFailure):
        AudioBudget(now=0).accept(b"\0\0", now=9010)


def test_lease_release_cannot_release_someone_elses_stream():
    leases = SpeechLeases(total=2)
    leases.acquire(1, "first")
    leases.release(1, "wrong")
    with pytest.raises(SpeechFailure):
        leases.acquire(1, "duplicate")
    leases.acquire(2, "second")
    with pytest.raises(SpeechFailure):
        leases.acquire(3, "third")
    leases.release(1, "first")
    leases.acquire(3, "third")


def test_sdk_callback_deduplicates_final_and_never_leaks_provider_error():
    emitted, overflow = [], threading.Event()
    callback = recognition_callback(object, emitted.append, overflow)
    def result(**sentence):
        return SimpleNamespace(get_sentence=lambda: sentence)
    callback.on_event(result(begin_time=0, text="水稻", end_time=None))
    callback.on_event(result(begin_time=0, text="水稻施肥。", end_time=1600))
    callback.on_event(result(begin_time=0, text="duplicate", end_time=1600))
    callback.on_event(result(begin_time=1600, text="第二段。", end_time=2600))
    assert [event["segment_id"] for event in emitted] == [0, 0, 1600]
    assert emitted[1]["final"] is True
    callback.on_error(SimpleNamespace(message="PRIVATE_KEY_AND_URL"))
    assert emitted[-1] == {"type": "error", "code": "provider_error"}
    assert "PRIVATE" not in json.dumps(emitted)
    callback.on_event(result(text="x" * 8193))
    assert overflow.is_set()


def hanging_offline_worker(secret, audio, events, overflow):
    secret.recv()
    secret.close()
    events.put({"type": "ready"})
    while True:
        time.sleep(.05)


def test_actual_spawned_stuck_worker_can_be_terminated_without_cloud():
    worker = StreamingRecognizer(target=hanging_offline_worker)
    try:
        worker.start("offline-only-key")
        deadline = time.monotonic() + 5
        event = None
        while event is None and time.monotonic() < deadline:
            event = worker.poll()
            time.sleep(.01)
        assert event == {"type": "ready"}
        assert worker.is_alive()
        worker.finish()
        before = time.monotonic()
        worker.close()
        assert time.monotonic() - before < 3
        assert not worker.is_alive()
        worker.close()
    finally:
        worker.close()


def crash_parent_probe(path):
    worker = StreamingRecognizer(target=hanging_offline_worker)
    worker.start("offline-only-key")
    deadline = time.monotonic() + 5
    while worker.poll() is None:
        if time.monotonic() > deadline:
            worker.close()
            raise RuntimeError("offline child did not start")
        time.sleep(.01)
    pid = worker._process.pid
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    Path(path).write_text(json.dumps({"pid": pid, "start_time": stat[19]}))
    os._exit(0)  # Deliberately bypass multiprocessing's orderly child cleanup.


def test_speech_worker_exits_when_its_web_parent_crashes(tmp_path):
    if not Path("/proc/self/stat").is_file():
        pytest.skip("Linux /proc is needed to verify this orphan-process probe")
    marker = tmp_path / "owned-worker.json"
    parent = mp.get_context("spawn").Process(target=crash_parent_probe, args=(str(marker),))
    parent.start()
    info = None

    def running():
        try:
            fields = Path(f'/proc/{info["pid"]}/stat').read_text().rsplit(")", 1)[1].split()
        except FileNotFoundError:
            return False
        return fields[19] == info["start_time"] and fields[0] != "Z"

    try:
        parent.join(timeout=8)
        assert parent.exitcode == 0
        info = json.loads(marker.read_text())
        deadline = time.monotonic() + 5
        while running() and time.monotonic() < deadline:
            time.sleep(.02)
        assert not running(), "ASR worker survived the Web parent's crash"
    finally:
        if parent.is_alive():
            parent.terminate()
            parent.join(timeout=3)
        if info is not None and running():
            os.kill(info["pid"], signal.SIGKILL)
        if not parent.is_alive():
            parent.close()


def test_local_whisper_live_starts_without_cloud_consent(speech_app, monkeypatch):
    client, app, sid, _, _ = speech_app
    for chat in api._chat_sessions.values():
        chat.config.pop("speech_live_backend", None)
        chat.config.pop("speech_backend", None)

    monkeypatch.setitem(
        BACKENDS,
        "whisper_local",
        replace(
            BACKENDS["whisper_local"],
            probe=lambda _: {"sdk": True, "configured": True, "available": True},
        ),
    )

    local_workers = []

    class LocalWorker:
        def __init__(self):
            self.events = queue.Queue()
            self.frames = []
            self.closed = False
            self.keyterms = None

        def start(self, creds, *, keyterms=None, config=None):
            assert creds == {}
            self.keyterms = list(keyterms or [])
            self.events.put({"type": "ready"})

        def send_audio(self, frame):
            self.frames.append(frame)
            self.events.put({"type": "result", "segment_id": 0, "text": "本地水稻识别。", "final": True})

        def finish(self):
            self.events.put({"type": "end"})

        def poll(self):
            try:
                return self.events.get_nowait()
            except queue.Empty:
                return None

        def is_alive(self):
            return not self.closed

        def close(self):
            self.closed = True

    def factory():
        worker = LocalWorker()
        local_workers.append(worker)
        return worker

    app.state.speech_runtime.factory = factory
    with client.websocket_connect("/ws/speech", headers={"Origin": "http://testserver"}) as connection:
        connection.send_json(start_message(client, sid, backend="whisper_local", cloud_consent=False))
        ready = connection.receive_json()
        assert ready["type"] == "ready"
        connection.send_bytes(b"\x01\x00" * 160)
        res = connection.receive_json()
        assert res["type"] == "result" and res["text"] == "本地水稻识别。"
        connection.send_json({"type": "stop", "speech_id": ready["speech_id"]})
        end = connection.receive_json()
        assert end["type"] == "end"

    assert len(local_workers) == 1
    assert local_workers[0].frames == [b"\x01\x00" * 160]
    assert local_workers[0].closed is True
