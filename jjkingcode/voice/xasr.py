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
    MAX_AUDIO_BYTES, MAX_SECONDS, MAX_FRAME_BYTES, MAX_SEGMENT_CHARS, MAX_SEGMENTS, MAX_TEXT_CHARS, PCM_BYTES_PER_SECOND,
    SpeechFailure, StreamingRecognizer,
)

MODEL_DIR_ENV = "JJKINGCODE_XASR_MODEL_DIR"
PROVIDER_ENV = "JJKINGCODE_XASR_PROVIDER"
THREADS_ENV = "JJKINGCODE_XASR_NUM_THREADS"
AS_LIMIT_MB_ENV = "JJKINGCODE_XASR_AS_LIMIT_MB"
MODEL_FILES = ("encoder.int8.onnx", "decoder.onnx", "joiner.int8.onnx", "tokens.txt")
FRAME_BYTES = PCM_BYTES_PER_SECOND // 10
DEFAULT_AS_LIMIT_MB = 3072
LOCAL_AS_LIMIT = DEFAULT_AS_LIMIT_MB * 1024**2  # Native runtime virtual address space; not its usual RSS.
_LOCAL_SLOT = threading.BoundedSemaphore(1)


def _xasr_provider() -> str:
    raw = os.environ.get(PROVIDER_ENV, "cpu").strip().lower()
    return raw if raw in {"cpu", "cuda", "coreml"} else "cpu"


def _xasr_num_threads() -> int:
    try:
        val = int(os.environ.get(THREADS_ENV, "2").strip())
        return max(1, min(val, 16))
    except ValueError:
        return 2


def _xasr_as_limit() -> int:
    try:
        mb = int(os.environ.get(AS_LIMIT_MB_ENV, str(DEFAULT_AS_LIMIT_MB)).strip())
        return max(512, min(mb, 32768)) * 1024**2
    except ValueError:
        return LOCAL_AS_LIMIT


def _pick_onnx(directory: Path, stem: str) -> Path | None:
    int8 = sorted(p for p in directory.glob(f"{stem}*.int8.onnx") if p.is_file() and p.stat().st_size > 0)
    if int8:
        return int8[0]
    any_onnx = sorted(p for p in directory.glob(f"{stem}*.onnx") if p.is_file() and p.stat().st_size > 0)
    return any_onnx[0] if any_onnx else None


def _resolve_model_files(directory: Path) -> tuple[Path, Path, Path, Path] | None:
    if not directory.is_dir():
        return None
    canonical = tuple(directory / name for name in MODEL_FILES)
    if all(p.is_file() and p.stat().st_size > 0 for p in canonical):
        return canonical  # type: ignore[return-value]
    tokens = directory / "tokens.txt"
    if not tokens.is_file() or tokens.stat().st_size <= 0:
        return None
    encoder = _pick_onnx(directory, "encoder")
    decoder = _pick_onnx(directory, "decoder")
    joiner = _pick_onnx(directory, "joiner")
    if encoder and decoder and joiner:
        return encoder, decoder, joiner, tokens
    return None


def _default_model_dirs() -> tuple[Path, ...]:
    return (
        Path.home() / ".jjkingcode" / "models" / "xasr",
        Path(__file__).resolve().parents[2] / ".jjkingcode" / "models" / "xasr",
    )


def _model_dir() -> Path | None:
    if MODEL_DIR_ENV in os.environ:
        path = os.environ.get(MODEL_DIR_ENV, "").strip()
        if not path:
            return None
        try:
            directory = Path(path).expanduser()
            if directory.is_absolute() and _resolve_model_files(directory) is not None:
                return directory
        except (OSError, RuntimeError, ValueError):
            pass
        return None
    for candidate in _default_model_dirs():
        try:
            if candidate.is_absolute() and _resolve_model_files(candidate) is not None:
                return candidate
        except (OSError, RuntimeError, ValueError):
            continue
    return None


def readiness(_config: dict | None = None) -> dict:
    sdk = importlib.util.find_spec("sherpa_onnx") is not None
    configured = _model_dir() is not None
    return {"configured": configured, "sdk": sdk, "available": configured and sdk,
            "reason": ("" if configured and sdk else f"请在服务端安装本地语音依赖并将 X-ASR 模型放置到 ~/.jjkingcode/models/xasr（或通过 {MODEL_DIR_ENV} 指定目录）。")}


def _waveform(frame: bytes) -> list[float]:
    values = array("h", frame)
    if sys.byteorder != "little":
        values.byteswap()
    return [n / 32768 for n in values]


@dataclass
class _Segment:
    index: int = 0
    last_partial: str = ""


def _recognize_local(control, audio, events, overflow, *, reusable=False):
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

        files = _resolve_model_files(directory) or tuple(directory / name for name in MODEL_FILES)
        encoder, decoder, joiner, tokens = (str(path) for path in files)
        recognizer = OnlineRecognizer.from_transducer(
            encoder=encoder, decoder=decoder, joiner=joiner, tokens=tokens,
            provider=_xasr_provider(), num_threads=_xasr_num_threads(),
            decoding_method="modified_beam_search",
            max_active_paths=4, enable_endpoint_detection=True,
        )
        if not reusable:
            _decode_stream(recognizer, partial, audio, overflow, emit)
            return
        while not overflow.is_set() and audio.get() == 'start':
            # Only weights survive a take. Each take gets its own stream and hard deadline.
            timer = threading.Timer(MAX_SECONDS + 30, os._exit, args=(1,))
            timer.daemon = True
            timer.start()
            try:
                _decode_stream(recognizer, True, audio, overflow, emit)
            finally:
                timer.cancel()
    except ImportError:
        emit({"type": "error", "code": "not_supported"})
    except SpeechFailure as exc:
        emit({"type": "error", "code": exc.code})
    except Exception:
        emit({"type": "error", "code": "service_unavailable"})


def _decode_stream(recognizer, partial, audio, overflow, emit):
    stream = recognizer.create_stream()
    segment = _Segment()
    total_audio = total_text = 0

    def result(final: bool) -> None:
        nonlocal total_text
        text = recognizer.get_result(stream).strip()
        if (len(text) > MAX_SEGMENT_CHARS or total_text + len(text) > MAX_TEXT_CHARS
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


def _live_main(control, audio, events, overflow):
    _recognize_local(control, audio, events, overflow, reusable=True)


class _LiveProcess(StreamingRecognizer):
    def __init__(self):
        super().__init__(target=_live_main, address_limit=_xasr_as_limit(), lifetime=None)

    def begin(self):
        self._audio.put_nowait('start')

    def retire(self):
        # Only an idle worker can consume the shutdown sentinel without flushing audio.
        if self.is_alive():
            try:
                self.finish()
            except SpeechFailure:
                pass
        self.close()


class LiveModel:
    """One idle local model per Web host. The shared inference slot is held only during use."""

    def __init__(self):
        self._lock = threading.Lock()
        self._idle = None
        self._in_use = False
        self._key = None
        self._closed = False

    def _prepare(self):
        if self._closed:
            raise SpeechFailure('service_unavailable')
        directory = _model_dir()
        files = _resolve_model_files(directory) if directory else None
        if not files:
            raise SpeechFailure('not_configured')
        key = (_xasr_provider(), _xasr_num_threads(), _xasr_as_limit(),
               tuple((path, path.stat().st_mtime_ns) for path in files))
        if self._idle is not None:
            if self._key == key and self._idle.is_alive():
                return
            self._idle.retire()
            self._idle = None
        worker = _LiveProcess()
        try:
            worker.start((str(directory), True))
        except BaseException:
            worker.close()
            raise
        self._idle, self._key = worker, key

    def prewarm(self):
        with self._lock:
            if not self._closed and not self._in_use and readiness()['available']:
                self._prepare()

    def acquire(self):
        if not _LOCAL_SLOT.acquire(blocking=False):
            raise SpeechFailure('quota_exceeded')
        try:
            with self._lock:
                self._prepare()
                worker = self._idle
                worker.begin()
                self._idle = None
                self._in_use = True
                return worker
        except BaseException:
            _LOCAL_SLOT.release()
            raise

    def release(self, worker, clean):
        with self._lock:
            if clean and not self._closed and self._idle is None and worker.is_alive():
                self._idle = worker
            else:
                worker.close()
            self._in_use = False
            _LOCAL_SLOT.release()

    def close(self):
        with self._lock:
            self._closed = True
            if self._idle is not None:
                self._idle.retire()
                self._idle = None


class LiveSession:
    def __init__(self, model: LiveModel):
        self._model = model
        self._worker = None
        self._clean = False
        self._lock = threading.Lock()

    def start(self, credentials=None, *, keyterms=None):
        with self._lock:
            if self._worker is not None:
                raise SpeechFailure('quota_exceeded')
            self._clean = False
            self._worker = self._model.acquire()

    def send_audio(self, data):
        self._worker.send_audio(data)

    def finish(self):
        self._worker.finish()

    def is_alive(self):
        return self._worker is not None and self._worker.is_alive()

    def poll(self):
        return self.wait_event(0)

    def wait_event(self, timeout=.05):
        event = self._worker.wait_event(timeout) if timeout else self._worker.poll()
        if event and event.get('type') == 'end':
            self._clean = True
        return event

    def close(self):
        with self._lock:
            if self._worker is not None:
                self._model.release(self._worker, self._clean)
                self._worker = None


class XasrWorker(StreamingRecognizer):
    """One native worker across microphone and file runs; release only after stop."""

    def __init__(self, *, partial: bool = True):
        super().__init__(target=_recognize_local, address_limit=_xasr_as_limit())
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
        try:
            super().start((str(directory), self._partial))
        except Exception:
            self._has_slot = False
            _LOCAL_SLOT.release()
            raise

    def _close(self):
        super()._close()
        if self._has_slot:
            self._has_slot = False
            _LOCAL_SLOT.release()

    def file_results(self, pcm: bytes) -> list[dict]:
        started = time.monotonic()
        ready_at = started + 10
        deadline = started + max(60, (len(pcm) / PCM_BYTES_PER_SECOND) * 2 + 30)
        offset = 0
        ready = sent_end = False
        segments = []
        while time.monotonic() < deadline:
            if not ready or sent_end:
                wait_s = min(0.05, max(0.005, (ready_at if not ready else deadline) - time.monotonic()))
                event = self.wait_event(timeout=wait_s) if hasattr(self, "wait_event") else self.poll()
            else:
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
