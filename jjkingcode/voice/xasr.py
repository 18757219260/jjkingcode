"""Local streaming transducer adapter for X-ASR. No model downloads or cloud fallback."""
from __future__ import annotations

from array import array
from dataclasses import dataclass
import importlib.util
import os
from pathlib import Path
import queue
import sys
import threading
import time

from jjkingcode.common.media import MediaError
from .pcm import SAMPLE_RATE
from .streaming_asr import (
    MAX_AUDIO_BYTES, MAX_FRAME_BYTES, MAX_SEGMENTS, MAX_TEXT_CHARS, PCM_BYTES_PER_SECOND,
    SpeechFailure, StreamingRecognizer,
)

MODEL_DIR_ENV = "JJKINGCODE_XASR_MODEL_DIR"
MODEL_FILES = ("encoder.int8.onnx", "decoder.onnx", "joiner.int8.onnx", "tokens.txt")
FRAME_BYTES = PCM_BYTES_PER_SECOND // 10
LOCAL_AS_LIMIT = 3 * 1024**3  # Native runtime virtual address space; not its usual RSS.
_LOCAL_SLOT = threading.BoundedSemaphore(1)


def _model_dir() -> Path | None:
    path = os.environ.get(MODEL_DIR_ENV, "").strip()
    if not path:
        return None
    try:
        directory = Path(path).expanduser()
        if directory.is_absolute() and all(
            (directory / name).is_file() and (directory / name).stat().st_size > 0 for name in MODEL_FILES
        ):
            return directory
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def readiness(_config: dict | None = None) -> dict:
    sdk = importlib.util.find_spec("sherpa_onnx") is not None
    configured = _model_dir() is not None
    return {"configured": configured, "sdk": sdk, "available": configured and sdk,
            "reason": ("" if configured and sdk else f"请在服务端安装本地语音依赖并通过 {MODEL_DIR_ENV} 配置完整的 X-ASR 模型。")}


def _waveform(frame: bytes) -> list[float]:
    values = array("h", frame)
    if sys.byteorder != "little":
        values.byteswap()
    return [n / 32768 for n in values]


@dataclass
class _Segment:
    index: int = 0
    last_partial: str = ""


def _recognize_local(control, audio, events, overflow):
    """Run model loading and native inference in the killable worker process."""
    def emit(item: dict) -> None:
        try:
            events.put_nowait(item)
        except queue.Full:
            if item["type"] != "result" or item["final"]:
                overflow.set()

    try:
        directory_name, partial = control.recv()
        control.close()
        directory = Path(directory_name)
        from sherpa_onnx import OnlineRecognizer

        encoder, decoder, joiner, tokens = (str(directory / name) for name in MODEL_FILES)
        recognizer = OnlineRecognizer.from_transducer(
            encoder=encoder, decoder=decoder, joiner=joiner, tokens=tokens,
            provider="cpu", num_threads=2, decoding_method="modified_beam_search",
            max_active_paths=4, enable_endpoint_detection=True,
        )
        stream = recognizer.create_stream()
        segment = _Segment()
        total_audio = total_text = 0

        def result(final: bool) -> None:
            nonlocal total_text
            text = recognizer.get_result(stream).strip()
            if (len(text) > 8192 or total_text + len(text) > MAX_TEXT_CHARS
                    or text and segment.index >= MAX_SEGMENTS):
                raise SpeechFailure("backpressure")
            if text and (final or (partial and text != segment.last_partial)):
                emit({"type": "result", "segment_id": segment.index, "text": text, "final": final})
                if final:
                    total_text += len(text)
                    segment.index += 1
                else:
                    segment.last_partial = text
            elif final and segment.last_partial:
                # Clear a transient draft if the final decoder output is empty.
                emit({"type": "result", "segment_id": segment.index, "text": "", "final": True})
                segment.index += 1
            if final:
                segment.last_partial = ""

        def drain() -> bool:
            decoded = False
            while recognizer.is_ready(stream) and not overflow.is_set():
                recognizer.decode_stream(stream)
                decoded = True
            return decoded

        emit({"type": "ready"})
        while not overflow.is_set():
            try:
                frame = audio.get(timeout=.25)
            except queue.Empty:
                continue
            if frame is None:
                if total_audio:
                    stream.accept_waveform(SAMPLE_RATE, [0.0] * (SAMPLE_RATE // 2))
                    stream.input_finished()
                    drain()
                    result(True)
                if not overflow.is_set():
                    emit({"type": "end"})
                return
            total_audio += len(frame)
            if not frame or len(frame) % 2 or len(frame) > MAX_FRAME_BYTES or total_audio > MAX_AUDIO_BYTES:
                raise SpeechFailure("invalid_audio")
            stream.accept_waveform(SAMPLE_RATE, _waveform(frame))
            if drain():
                if recognizer.is_endpoint(stream):
                    result(True)
                    recognizer.reset(stream)
                elif partial:
                    result(False)
    except ImportError:
        emit({"type": "error", "code": "not_supported"})
    except SpeechFailure as exc:
        emit({"type": "error", "code": exc.code})
    except Exception:
        emit({"type": "error", "code": "service_unavailable"})


class XasrWorker(StreamingRecognizer):
    """One native worker across microphone and file runs; release only after stop."""

    def __init__(self, *, partial: bool = True):
        super().__init__(target=_recognize_local, address_limit=LOCAL_AS_LIMIT)
        self._partial = partial
        self._has_slot = False

    def start(self, credentials=None, *, keyterms=None):
        # The shared worker interface can carry credentials and hints, neither is used here.
        del credentials, keyterms
        directory = _model_dir()
        if directory is None:
            raise SpeechFailure("not_configured")
        if not _LOCAL_SLOT.acquire(blocking=False):
            raise SpeechFailure("quota_exceeded")
        self._has_slot = True
        super().start((str(directory), self._partial))

    def _close(self):
        super()._close()
        if self._has_slot:
            self._has_slot = False
            _LOCAL_SLOT.release()

    def file_results(self, pcm: bytes) -> list[dict]:
        started = time.monotonic()
        ready_at = started + 10
        deadline = started + max(30, len(pcm) / PCM_BYTES_PER_SECOND + 15)
        offset = 0
        ready = sent_end = False
        segments = []
        while time.monotonic() < deadline:
            event = self.poll()
            if event:
                kind = event["type"]
                if kind == "error":
                    raise SpeechFailure(event["code"])
                if kind == "ready":
                    ready = True
                if kind == "result" and event["final"] and event["text"]:
                    segments.append({"raw": event["text"]})
                if kind == "end":
                    return segments
            elif not self.is_alive():
                raise SpeechFailure("service_unavailable")
            if not ready:
                if time.monotonic() >= ready_at:
                    break
                if not event:
                    time.sleep(.01)
                continue
            if not sent_end:
                frame = pcm[offset:offset + FRAME_BYTES] if offset < len(pcm) else None
                try:
                    self._audio.put(frame, timeout=.02)
                except queue.Full:
                    continue
                if frame is None:
                    sent_end = True
                else:
                    offset += len(frame)
            elif not event:
                time.sleep(.01)
        raise SpeechFailure("timeout")


def transcribe_pcm(pcm: bytes) -> list[dict]:
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_AUDIO_BYTES:
        raise MediaError("音频不完整或超过时长上限。", code="invalid_audio")
    worker = XasrWorker(partial=False)
    try:
        worker.start()
        return worker.file_results(pcm)
    except SpeechFailure as exc:
        if exc.code == "quota_exceeded":
            raise MediaError("本地转写正忙，请稍后重试。", code="speech_busy", status=409) from exc
        if exc.code in {"not_configured", "not_supported"}:
            raise MediaError(readiness()["reason"] or "本地 X-ASR 未就绪。", code="asr_not_ready", status=503) from exc
        raise MediaError("本地 X-ASR 转写未完成，原录音已保留。", code="local_asr_failed", status=503) from exc
    finally:
        worker.close()
