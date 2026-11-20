"""Segmented local Whisper live worker using pure-stdlib energy VAD.

Runs in an in-process background thread (avoiding the 512 MiB RLIMIT_AS cap
that would OOM ctranslate2/faster-whisper), serialized via a module-level slot
and never falling back to cloud services.
"""
from __future__ import annotations

import math
import queue
import struct
import threading
import time
from typing import Sequence

from . import stt
from .pcm import BYTES_PER_SAMPLE, CHANNELS, SAMPLE_RATE

_BYTES_PER_MS = (SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE) // 1000  # 32 B/ms
LOCAL_WHISPER_SLOT = threading.BoundedSemaphore(1)
_LOCAL_LIVE_SLOT = LOCAL_WHISPER_SLOT


def _pcm_rms(pcm: bytes) -> float:
    count = len(pcm) // 2
    if count <= 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm[: count * 2])
    total = sum(s * s for s in samples)
    return math.sqrt(total / count)


class LocalWhisperLiveWorker:
    """Thread-backed segmented local Whisper worker matching SpeechWorker protocol."""

    def __init__(
        self,
        *,
        speech_rms: float = 350.0,
        silence_ms: int = 700,
        partial_interval_ms: int = 1500,
        max_utterance_ms: int = 15000,
        min_speech_ms: int = 160,
    ):
        self.speech_rms = speech_rms
        self.silence_bytes = silence_ms * _BYTES_PER_MS
        self.partial_interval_bytes = partial_interval_ms * _BYTES_PER_MS
        self.max_utterance_bytes = max_utterance_ms * _BYTES_PER_MS
        self.min_speech_bytes = min_speech_ms * _BYTES_PER_MS

        self._audio: queue.Queue[bytes | None] = queue.Queue(maxsize=256)
        self._events: queue.Queue[dict] = queue.Queue(maxsize=256)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._keyterms: list[str] = []
        self._config: dict = {}
        self._closed = False
        self._close_lock = threading.Lock()

    def _emit(self, event: dict) -> None:
        try:
            self._events.put_nowait(event)
        except queue.Full:
            try:
                self._events.get_nowait()
            except queue.Empty:
                pass
            try:
                self._events.put_nowait(event)
            except queue.Full:
                pass

    def start(
        self,
        credentials: object = None,
        *,
        keyterms: Sequence[str] | None = None,
        config: dict | None = None,
    ) -> None:
        del credentials  # Local Whisper never consumes cloud credentials.
        self._keyterms = list(keyterms or [])
        self._config = dict(config or {})
        available, _ = stt.check_stt_availability(local_files_only=True, config=self._config)
        if not available:
            self._emit({"type": "error", "code": "not_supported"})
            return
        if not LOCAL_WHISPER_SLOT.acquire(blocking=False):
            self._emit({"type": "error", "code": "quota_exceeded"})
            return
        self._thread = threading.Thread(target=self._run, name="local-whisper-live", daemon=True)
        try:
            self._thread.start()
        except Exception:
            LOCAL_WHISPER_SLOT.release()
            raise
        self._emit({"type": "ready"})

    def _transcribe_segment(self, pcm: bytes) -> str:
        if len(pcm) < self.min_speech_bytes:
            return ""
        return stt.transcribe(
            pcm,
            keyterms=self._keyterms,
            local_files_only=True,
            config=self._config,
        ).strip()

    def _run(self) -> None:
        buf = bytearray()
        in_speech = False
        trailing_silence = 0
        since_partial = 0
        seg_id = 0
        last_partial = ""
        try:
            while not self._stop_event.is_set():
                try:
                    frame = self._audio.get(timeout=0.05)
                except queue.Empty:
                    continue
                if frame is None:
                    break
                if not frame:
                    continue
                rms = _pcm_rms(frame)
                if rms >= self.speech_rms:
                    in_speech = True
                    trailing_silence = 0
                    buf.extend(frame)
                    since_partial += len(frame)
                elif in_speech:
                    buf.extend(frame)
                    trailing_silence += len(frame)

                if not in_speech:
                    continue

                if trailing_silence >= self.silence_bytes or len(buf) >= self.max_utterance_bytes:
                    text = self._transcribe_segment(bytes(buf))
                    if self._stop_event.is_set():
                        break
                    final_text = text or last_partial
                    if final_text:
                        self._emit({"type": "result", "segment_id": seg_id, "text": final_text, "final": True})
                        seg_id += 1
                    buf.clear()
                    in_speech = False
                    trailing_silence = 0
                    since_partial = 0
                    last_partial = ""
                elif since_partial >= self.partial_interval_bytes:
                    since_partial = 0
                    text = self._transcribe_segment(bytes(buf))
                    if self._stop_event.is_set():
                        break
                    if text and text != last_partial:
                        last_partial = text
                        self._emit({"type": "result", "segment_id": seg_id, "text": text, "final": False})

            if not self._stop_event.is_set() and buf and in_speech:
                text = self._transcribe_segment(bytes(buf))
                if not self._stop_event.is_set():
                    final_text = text or last_partial
                    if final_text:
                        self._emit({"type": "result", "segment_id": seg_id, "text": final_text, "final": True})
            if not self._stop_event.is_set():
                self._emit({"type": "end"})
        except Exception:
            if not self._stop_event.is_set():
                self._emit({"type": "error", "code": "service_unavailable"})
        finally:
            LOCAL_WHISPER_SLOT.release()

    def send_audio(self, data: bytes) -> None:
        if self._stop_event.is_set() or self._closed:
            return
        try:
            self._audio.put_nowait(data)
        except queue.Full:
            from jjkingcode.voice.streaming_asr import SpeechFailure
            raise SpeechFailure("backpressure") from None

    def finish(self) -> None:
        try:
            self._audio.put_nowait(None)
        except queue.Full:
            from jjkingcode.voice.streaming_asr import SpeechFailure
            raise SpeechFailure("backpressure") from None

    def poll(self) -> dict | None:
        try:
            return self._events.get_nowait()
        except queue.Empty:
            return None

    def is_alive(self) -> bool:
        return bool(not self._closed and self._thread is not None and self._thread.is_alive())

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._stop_event.set()
            try:
                self._audio.put_nowait(None)
            except queue.Full:
                try:
                    self._audio.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._audio.put_nowait(None)
                except queue.Full:
                    pass
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=2.0)
