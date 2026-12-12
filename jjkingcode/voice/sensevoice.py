"""Local SenseVoiceSmall int8 file transcription via sherpa-onnx + Silero VAD."""
from __future__ import annotations

import importlib.util
import multiprocessing
import os
import tempfile
from pathlib import Path

from jjkingcode.voice.pcm import BYTES_PER_SAMPLE, SAMPLE_RATE
from jjkingcode.voice.streaming_asr import MAX_TRANSCRIPT_CHARS, PCM_BYTES_PER_SECOND
from jjkingcode.voice.stt import split_pcm_chunks
from jjkingcode.voice.xasr import _LOCAL_SLOT
from jjkingcode.common.media import MediaError

_MODEL_FILE = "model.int8.onnx"
_TOKENS_FILE = "tokens.txt"
_VAD_FILE = "silero_vad_v5.onnx"
_MAX_SEGMENT_SECONDS = 20.0
_SILENCE_MAX_AMP = 200


def _model_dir(config: dict | None = None) -> Path:
    configured = (config or {}).get("sensevoice_model_dir") if isinstance(config, dict) else None
    raw = os.environ.get("JJKINGCODE_SENSEVOICE_MODEL_DIR") or configured or str(
        Path.home() / ".jjkingcode" / "models" / "sensevoice"
    )
    return Path(raw).expanduser()


def _vad_path(config: dict | None = None) -> Path:
    configured = (config or {}).get("silero_vad_path") if isinstance(config, dict) else None
    raw = os.environ.get("JJKINGCODE_SILERO_VAD_PATH") or configured or str(
        Path.home() / ".jjkingcode" / "models" / _VAD_FILE
    )
    return Path(raw).expanduser()


def readiness(config: dict | None = None) -> dict:
    """Inspect local SenseVoiceSmall int8 + Silero VAD installation."""
    model_dir = _model_dir(config)
    vad_path = _vad_path(config)
    vad_ok = vad_path.is_file() and vad_path.stat().st_size > 0
    if importlib.util.find_spec("sherpa_onnx") is None:
        return {
            "available": False,
            "reason": "缺少 sherpa-onnx 运行时。",
            "model_dir": str(model_dir),
            "vad_path": str(vad_path),
            "vad_available": vad_ok,
        }
    model_ok = (model_dir / _MODEL_FILE).is_file() and (model_dir / _MODEL_FILE).stat().st_size > 0
    tokens_ok = (model_dir / _TOKENS_FILE).is_file() and (model_dir / _TOKENS_FILE).stat().st_size > 0
    if not (model_ok and tokens_ok):
        return {
            "available": False,
            "reason": f"未在 {model_dir} 找到 SenseVoiceSmall int8 模型文件（{_MODEL_FILE} / {_TOKENS_FILE}）。",
            "model_dir": str(model_dir),
            "vad_path": str(vad_path),
            "vad_available": vad_ok,
        }
    return {
        "available": True,
        "reason": "",
        "model_dir": str(model_dir),
        "vad_path": str(vad_path),
        "vad_available": vad_ok,
    }


def _segment_with_vad(pcm_bytes: bytes, vad_path: Path) -> list[tuple[int, int, int]]:
    import numpy as np
    import sherpa_onnx

    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if len(samples) == 0 or int(np.max(np.abs(np.frombuffer(pcm_bytes, dtype=np.int16)))) < _SILENCE_MAX_AMP:
        return []
    cfg = sherpa_onnx.VadModelConfig(
        silero_vad=sherpa_onnx.SileroVadModelConfig(
            model=str(vad_path),
            threshold=0.5,
            min_silence_duration=0.5,
            min_speech_duration=0.25,
            max_speech_duration=_MAX_SEGMENT_SECONDS,
            window_size=512,
        ),
        sample_rate=SAMPLE_RATE,
        num_threads=1,
        provider="cpu",
    )
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
    window = cfg.silero_vad.window_size
    spans: list[tuple[int, int, int]] = []
    for offset in range(0, len(samples), window):
        vad.accept_waveform(samples[offset : offset + window])
        while not vad.empty():
            seg = vad.front
            vad.pop()
            start = max(0, int(seg.start))
            end = min(len(samples), start + len(seg.samples))
            if end > start:
                spans.append((start, end, int(start * 1000 / SAMPLE_RATE)))
    vad.flush()
    while not vad.empty():
        seg = vad.front
        vad.pop()
        start = max(0, int(seg.start))
        end = min(len(samples), start + len(seg.samples))
        if end > start:
            spans.append((start, end, int(start * 1000 / SAMPLE_RATE)))
    return spans


def _segment_fallback(pcm_bytes: bytes) -> list[tuple[int, int, int]]:
    chunks = split_pcm_chunks(pcm_bytes, chunk_seconds=int(_MAX_SEGMENT_SECONDS), min_chunk_seconds=5)
    spans: list[tuple[int, int, int]] = []
    sample_offset = 0
    for chunk in chunks:
        n_samples = len(chunk) // BYTES_PER_SAMPLE
        if n_samples > 0:
            spans.append((sample_offset, sample_offset + n_samples, int(sample_offset * 1000 / SAMPLE_RATE)))
            sample_offset += n_samples
    return spans


def _worker_main(conn, payload: dict) -> None:
    try:
        import numpy as np
        import sherpa_onnx

        pcm_path = Path(payload["pcm_path"])
        model_dir = Path(payload["model_dir"])
        vad_path = Path(payload["vad_path"]) if payload.get("vad_path") else None
        num_threads = int(payload.get("num_threads") or 1)

        pcm_bytes = pcm_path.read_bytes()
        aligned = len(pcm_bytes) - (len(pcm_bytes) % BYTES_PER_SAMPLE)
        pcm_bytes = pcm_bytes[:aligned]
        if not pcm_bytes:
            conn.send({"ok": True, "segments": []})
            return

        int16_samples = np.frombuffer(pcm_bytes, dtype=np.int16)
        if int(np.max(np.abs(int16_samples))) < _SILENCE_MAX_AMP:
            conn.send({"ok": True, "segments": []})
            return

        spans: list[tuple[int, int, int]] = []
        if vad_path and vad_path.is_file() and vad_path.stat().st_size > 0:
            try:
                spans = _segment_with_vad(pcm_bytes, vad_path)
            except Exception:
                spans = []
        if not spans:
            spans = _segment_fallback(pcm_bytes)

        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model_dir / _MODEL_FILE),
            tokens=str(model_dir / _TOKENS_FILE),
            num_threads=num_threads,
            sample_rate=SAMPLE_RATE,
            feature_dim=80,
            decoding_method="greedy_search",
            debug=False,
            provider="cpu",
            language="zh",
            use_itn=True,
        )

        f32 = int16_samples.astype(np.float32) / 32768.0
        segments: list[dict] = []
        total_chars = 0
        for start, end, ts_ms in spans:
            stream = recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, f32[start:end])
            recognizer.decode_stream(stream)
            text = (stream.result.text or "").strip()
            if not text:
                continue
            total_chars += len(text)
            if total_chars > MAX_TRANSCRIPT_CHARS:
                raise ValueError("transcript_too_large")
            segments.append({
                "timestamp_ms": ts_ms,
                "end_ms": int(end * 1000 / SAMPLE_RATE),
                "raw": text,
            })
        conn.send({"ok": True, "segments": segments})
    except ValueError as exc:
        conn.send({"ok": False, "code": str(exc)})
    except Exception as exc:
        conn.send({"ok": False, "code": "worker_error", "detail": str(exc)})
    finally:
        conn.close()


def transcribe_pcm(
    pcm_bytes: bytes,
    config: dict | None = None,
    *,
    timeout: float | None = None,
) -> list[dict]:
    """Recognize 16 kHz mono s16le PCM using a spawned SenseVoiceSmall int8 subprocess."""
    status = readiness(config)
    if not status["available"]:
        raise MediaError(status["reason"], code="asr_not_ready", status=503)
    if not pcm_bytes:
        return []
    duration_seconds = len(pcm_bytes) / float(PCM_BYTES_PER_SECOND)
    run_timeout = float(timeout) if timeout is not None else max(60.0, duration_seconds * 1.5 + 30.0)
    num_threads = min(4, max(1, os.cpu_count() or 1))

    if not _LOCAL_SLOT.acquire(timeout=min(10.0, run_timeout)):
        raise MediaError("本地语音识别通道繁忙，请稍后重试。", code="speech_busy", status=503)
    try:
        with tempfile.TemporaryDirectory(prefix="jjkingcode-sv-") as tmpdir:
            pcm_path = Path(tmpdir) / "audio.pcm"
            fd = os.open(pcm_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(pcm_bytes)

            ctx = multiprocessing.get_context("spawn")
            parent_conn, child_conn = ctx.Pipe(duplex=False)
            payload = {
                "pcm_path": str(pcm_path),
                "model_dir": status["model_dir"],
                "vad_path": status["vad_path"] if status["vad_available"] else "",
                "num_threads": num_threads,
            }
            proc = ctx.Process(target=_worker_main, args=(child_conn, payload))
            proc.start()
            child_conn.close()
            try:
                if not parent_conn.poll(run_timeout):
                    proc.kill()
                    proc.join(timeout=5)
                    raise MediaError("本地语音识别超时，请拆分录音。", code="asr_timeout", status=504)
                result = parent_conn.recv()
            except EOFError as exc:
                raise MediaError("本地语音识别进程异常退出。", code="asr_failed", status=500) from exc
            finally:
                parent_conn.close()
                proc.join(timeout=5)
                if proc.is_alive():
                    proc.kill()
                    proc.join(timeout=5)
        if not result.get("ok"):
            if result.get("code") == "transcript_too_large":
                raise MediaError("转写文字超过上限，请拆分录音。", code="recognition_too_large", status=413)
            raise MediaError("本地语音识别失败，请检查音频或改用云端后端。", code="asr_failed", status=500)
        return result.get("segments") or []
    finally:
        _LOCAL_SLOT.release()
