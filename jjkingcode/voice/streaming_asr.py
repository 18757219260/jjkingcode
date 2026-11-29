"""Bounded IPC around the SDK's blocking streaming recognizer.

This worker is killable transport isolation, not a sandbox for user code. Audio
and credentials are ephemeral; neither is written to disk or process arguments.
"""
from __future__ import annotations

import multiprocessing as mp
import queue
import threading
import time


MAX_SECONDS = 15 * 60
PCM_BYTES_PER_SECOND = 32000
MAX_AUDIO_BYTES = MAX_SECONDS * PCM_BYTES_PER_SECOND
MAX_FRAME_BYTES = 16 * 1024
MAX_SEGMENTS = 1024
MAX_TEXT_CHARS = 32768

ERROR_MESSAGES = {
    "not_configured": "请先选择实时语音后端并完成该连接配置。",
    "target_confirmation_required": "云端语音目标未确认或已变更，请重新点击麦克风确认。",
    "not_supported": "服务端未安装实时语音识别依赖，请使用已支持的录音附件流程。",
    "quota_exceeded": "实时语音连接已达上限，请停止其他录入后再试。",
    "invalid_audio": "音频格式或输入速率不符合 16kHz 单声道 PCM16 要求，已停止识别。",
    "invalid_message": "实时语音消息无效，请重新点击开始。",
    "provider_error": "云端语音识别失败，请核对密钥地域、权限或额度；已填文字保留，未自动重试。",
    "backpressure": "语音传输或结果处理跟不上录入速度，已停止识别；已填文字保留。",
    "timeout": "实时语音等待超时，已停止识别；已填文字保留，未自动重试。",
    "authentication_expired": "登录已失效，实时语音已停止，请重新登录。",
    "session_unavailable": "当前会话已不可用，实时语音已停止。",
    "service_unavailable": "实时语音服务暂不可用，已填文字保留。",
}


class SpeechFailure(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(ERROR_MESSAGES.get(code, ERROR_MESSAGES["service_unavailable"]))


class AudioBudget:
    """Bound total audio, wall time and how far input can run ahead of real time."""
    def __init__(self, now: float | None = None, *, startup_credit: float = 0):
        self.started = time.monotonic() if now is None else now
        self.startup_credit = startup_credit
        self.total = 0

    def accept(self, data: bytes, now: float | None = None):
        elapsed = (time.monotonic() if now is None else now) - self.started
        if not data or len(data) % 2 or len(data) > MAX_FRAME_BYTES:
            raise SpeechFailure("invalid_audio")
        total = self.total + len(data)
        if total > MAX_AUDIO_BYTES or elapsed > MAX_SECONDS + 2:
            raise SpeechFailure("timeout")
        if total > (max(0, elapsed) + 2 + self.startup_credit) * PCM_BYTES_PER_SECOND:
            raise SpeechFailure("invalid_audio")
        self.total = total


class SpeechLeases:
    def __init__(self, total: int = 2):
        self.total = total
        self._lock = threading.Lock()
        self._users: dict[int, str] = {}

    def acquire(self, uid: int, speech_id: str):
        with self._lock:
            if uid in self._users or len(self._users) >= self.total:
                raise SpeechFailure("quota_exceeded")
            self._users[uid] = speech_id

    def release(self, uid: int, speech_id: str):
        with self._lock:
            if self._users.get(uid) == speech_id:
                del self._users[uid]


def recognition_callback(base, emit, overflow):
    class Callback(base):
        def __init__(self):
            self.segment = 0
            self.done = set()

        def on_open(self):
            pass

        def on_event(self, result):
            sentence = result.get_sentence()
            if not isinstance(sentence, dict) or sentence.get("heartbeat"):
                return
            text = sentence.get("text", "")
            if not isinstance(text, str) or not text:
                return
            if len(text) > 8192 or self.segment >= MAX_SEGMENTS:
                overflow.set()
                return
            raw_id = sentence.get("sentence_id", sentence.get("begin_time"))
            index = raw_id if isinstance(raw_id, int) and 0 <= raw_id <= 2**31 - 1 else self.segment
            final = sentence.get("end_time") is not None
            if index in self.done:
                return
            emit({"type": "result", "segment_id": index, "text": text, "final": final})
            if final:
                self.done.add(index)
                self.segment += 1

        def on_complete(self):
            emit({"type": "complete"})

        def on_error(self, result):
            # Provider messages may contain request URLs/credentials/audio.
            emit({"type": "error", "code": "provider_error"})

        def on_close(self):
            pass

    return Callback()


def _worker_main(target, secret, audio, events, overflow, address_limit=512 * 1024 * 1024):
    # A killed Web parent cannot run its finally block. Bound the worker even
    # when the SDK is blocked inside start/stop, and close its cloud socket by
    # exiting the process if the parent dies.
    import os
    from multiprocessing.connection import wait

    def watchdog():
        parent = mp.parent_process()
        if parent is not None:
            wait([parent.sentinel], timeout=MAX_SECONDS + 30)
        else:
            time.sleep(MAX_SECONDS + 30)
        os._exit(1)

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (address_limit, address_limit))
    except (ImportError, ValueError, OSError):
        pass
    import logging
    logging.disable(logging.CRITICAL)
    target(secret, audio, events, overflow)


def _recognize(secret, audio, events, overflow):
    # Never import the Web app, user configuration or Agent runtime in this child.
    def emit(event):
        try:
            events.put_nowait(event)
        except queue.Full:
            if event["type"] != "result" or event.get("final"):
                overflow.set()

    try:
        key = secret.recv()
        secret.close()
        from dashscope.audio.asr import Recognition, RecognitionCallback
        from .qwen_asr import ASR_MODEL

        recognition = Recognition(model=ASR_MODEL, format="pcm", sample_rate=16000,
                                  callback=recognition_callback(RecognitionCallback, emit, overflow), api_key=key)
        recognition.start()
        key = None
        emit({"type": "ready"})
        sent = 0
        while not overflow.is_set():
            try:
                frame = audio.get(timeout=.25)
            except queue.Empty:
                continue
            if frame is None:
                break
            sent += len(frame)
            if sent > MAX_AUDIO_BYTES:
                raise SpeechFailure("invalid_audio")
            recognition.send_audio_frame(frame)
        recognition.stop()  # The parent terminates this process if SDK join hangs.
        emit({"type": "end"})
    except ImportError:
        emit({"type": "error", "code": "not_supported"})
    except Exception:
        emit({"type": "error", "code": "provider_error"})


class StreamingRecognizer:
    def __init__(self, *, target=_recognize, address_limit=512 * 1024 * 1024):
        self._target = target
        self._address_limit = address_limit
        self._context = mp.get_context("spawn")
        self._audio = self._context.Queue(maxsize=32)
        self._events = self._context.Queue(maxsize=64)
        self._overflow = self._context.Event()
        self._process = None
        self._closed = False
        self._close_lock = threading.Lock()

    def start(self, key: str):
        reader, writer = self._context.Pipe(duplex=False)
        self._process = self._context.Process(target=_worker_main,
            args=(self._target, reader, self._audio, self._events, self._overflow, self._address_limit), daemon=True)
        try:
            self._process.start()
            reader.close()
            writer.send(key)
        finally:
            reader.close()
            writer.close()

    def send_audio(self, data: bytes):
        try:
            self._audio.put_nowait(data)
        except queue.Full as exc:
            raise SpeechFailure("backpressure") from exc

    def finish(self):
        try:
            self._audio.put_nowait(None)
        except queue.Full as exc:
            raise SpeechFailure("backpressure") from exc

    def poll(self) -> dict | None:
        if self._overflow.is_set():
            raise SpeechFailure("backpressure")
        try:
            return self._events.get_nowait()
        except queue.Empty:
            return None

    def is_alive(self) -> bool:
        return bool(not self._closed and self._process and self._process.is_alive())

    def close(self):
        with self._close_lock:
            self._close()

    def _close(self):
        if self._closed:
            return
        process = self._process
        if process is not None and process.pid is not None:
            process.join(timeout=.2)
            if process.is_alive():
                process.terminate()
                process.join(timeout=1)
            if process.is_alive():
                process.kill()
                process.join(timeout=1)
            if process.is_alive():
                raise SpeechFailure("service_unavailable")
            process.close()
        self._closed = True
        for channel in (self._audio, self._events):
            channel.cancel_join_thread()
            channel.close()
