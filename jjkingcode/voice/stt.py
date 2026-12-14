"""Bounded audio conversion and the local-only speech convenience interface."""
from __future__ import annotations

import io
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave

from jjkingcode.common.media import MediaError
from .pcm import SAMPLE_RATE, CHANNELS, BYTES_PER_SAMPLE

MAX_AUDIO_SECONDS = 7200
MAX_AUDIO_FILE_BYTES = 100 * 1024 * 1024
_PCM_BYTES_PER_SECOND = SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE
_AUDIO_DEMUXERS = {
    ".wav": "wav", ".mp3": "mp3", ".webm": "matroska",
    ".ogg": "ogg", ".m4a": "mov", ".flac": "flac", ".mp4": "mov",
}
PURE_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    ext for ext in _AUDIO_DEMUXERS if ext != ".mp4"
)


def _run_ffmpeg_audio(audio_bytes: bytes, demuxer: str, output_args: list[str], *, timeout: int = 120) -> bytes:
    """Transcode audio bytes inside an isolated FFmpeg subprocess without external media refs."""
    executable = shutil.which("ffmpeg")
    if not executable:
        raise MediaError("缺少 FFmpeg；可上传 16kHz 单声道 PCM WAV 或手工整理。", code="asr_not_ready", status=503)
    prefix = [executable, "-v", "error", "-xerror", "-nostdin", "-f", demuxer]
    options = dict(stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
    try:
        if demuxer == "mov":
            # MP4/M4A may need random access, unlike a plain stdin pipe.
            # POSIX inherits a single anonymous, seekable file and disables MOV data references.
            if not Path("/proc/self/fd").is_dir():
                raise MediaError("当前环境缺少可寻址的本地音频输入；请转换为 WAV。", code="asr_not_ready", status=503)
            with tempfile.TemporaryFile(mode="w+b") as source:
                source.write(audio_bytes)
                source.seek(0)
                fd = source.fileno()
                result = subprocess.run([*prefix, "-protocol_whitelist", "file,pipe", "-enable_drefs", "0",
                                         "-use_absolute_path", "0", "-i", f"/proc/self/fd/{fd}", *output_args],
                                        stdin=subprocess.DEVNULL, pass_fds=(fd,), **options)
        else:
            result = subprocess.run([*prefix, "-protocol_whitelist", "pipe", "-i", "pipe:0", *output_args],
                                    input=audio_bytes, **options)
    except subprocess.TimeoutExpired as exc:
        raise MediaError("音频转换超时，请拆分文件", code="audio_timeout") from exc
    except OSError as exc:
        raise MediaError("无法启动本地音频转换。", code="asr_not_ready", status=503) from exc
    if result.returncode or not result.stdout:
        raise MediaError("无法解码音频，请核对文件的实际格式", code="invalid_audio")
    return result.stdout


def _audio_file_to_pcm(audio_bytes: bytes, suffix: str = ".ogg") -> bytes:
    """Decode only the supplied bytes, with no external media references."""
    if not audio_bytes or len(audio_bytes) > MAX_AUDIO_FILE_BYTES:
        raise MediaError("音频大小须在 1 字节至 100 MiB 之间。", code="invalid_audio", status=413)
    suffix = suffix.lower()
    if suffix == ".wav":
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as audio:
                if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (SAMPLE_RATE, CHANNELS, BYTES_PER_SAMPLE):
                    frames = audio.getnframes()
                    if frames > SAMPLE_RATE * MAX_AUDIO_SECONDS:
                        raise MediaError("音频超过 2 小时，请拆分文件", code="audio_too_long", status=413)
                    pcm = audio.readframes(frames)
                    if not pcm or len(pcm) != frames * BYTES_PER_SAMPLE:
                        raise MediaError("WAV 音频为空或不完整", code="invalid_audio")
                    return pcm
        except (wave.Error, EOFError):
            pass
    demuxer = _AUDIO_DEMUXERS.get(suffix)
    if demuxer is None:
        raise MediaError("不支持此音频格式", code="invalid_audio", status=415)
    output = ["-map", "0:a:0", "-vn", "-sn", "-dn", "-t", str(MAX_AUDIO_SECONDS + 1),
              "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "pipe:1"]
    pcm_out = _run_ffmpeg_audio(audio_bytes, demuxer, output)
    if len(pcm_out) % BYTES_PER_SAMPLE:
        raise MediaError("无法解码音频，请核对文件的实际格式", code="invalid_audio")
    if len(pcm_out) > _PCM_BYTES_PER_SECOND * MAX_AUDIO_SECONDS:
        raise MediaError("音频超过 2 小时，请拆分文件", code="audio_too_long", status=413)
    return pcm_out


def split_pcm_chunks(
    pcm_bytes: bytes,
    *,
    chunk_seconds: int = 50,
    min_chunk_seconds: int = 20,
    silence_window_ms: int = 200,
) -> list[bytes]:
    """Split 16 kHz mono s16le PCM near quietest energy valleys within [min, max] seconds."""
    if not pcm_bytes:
        return []
    aligned = len(pcm_bytes) - (len(pcm_bytes) % BYTES_PER_SAMPLE)
    pcm_bytes = pcm_bytes[:aligned]
    max_bytes = max(1, int(chunk_seconds)) * _PCM_BYTES_PER_SECOND
    if len(pcm_bytes) <= max_bytes:
        return [pcm_bytes]
    min_bytes = max(_PCM_BYTES_PER_SECOND, min(int(min_chunk_seconds) * _PCM_BYTES_PER_SECOND, max_bytes // 2))
    window_samples = max(160, int(SAMPLE_RATE * max(20, silence_window_ms) / 1000))
    total_samples = len(pcm_bytes) // BYTES_PER_SAMPLE
    try:
        import numpy as np
        arr = np.frombuffer(pcm_bytes, dtype=np.int16)
        n_win = total_samples // window_samples
        energies = (
            np.mean(np.abs(arr[: n_win * window_samples].reshape(n_win, window_samples)), axis=1)
            if n_win > 0
            else None
        )
    except Exception:
        energies = None
        n_win = total_samples // window_samples

    def _window_energy(w_idx: int) -> float:
        if energies is not None:
            return float(energies[w_idx])
        import array
        start_b = w_idx * window_samples * BYTES_PER_SAMPLE
        end_b = start_b + window_samples * BYTES_PER_SAMPLE
        samples = array.array("h")
        samples.frombytes(pcm_bytes[start_b:end_b])
        return sum(abs(v) for v in samples) / len(samples) if samples else 0.0

    chunks: list[bytes] = []
    pos = 0
    total_len = len(pcm_bytes)
    while pos < total_len:
        if total_len - pos <= max_bytes:
            chunks.append(pcm_bytes[pos:])
            break
        search_start = pos + min_bytes
        search_end = min(total_len, pos + max_bytes)
        w_start = max(0, (search_start // BYTES_PER_SAMPLE) // window_samples)
        w_end = max(w_start, (search_end // BYTES_PER_SAMPLE) // window_samples)
        best_cut = search_end
        if w_end > w_start and n_win > 0:
            w_end_clamped = min(w_end, n_win)
            if energies is not None and w_end_clamped > w_start:
                best_rel = int(np.argmin(energies[w_start:w_end_clamped]))
                best_win = w_start + best_rel
            else:
                best_win = min(range(w_start, w_end_clamped), key=_window_energy)
            candidate = (best_win + 1) * window_samples * BYTES_PER_SAMPLE
            if pos < candidate <= search_end:
                best_cut = candidate
        best_cut -= best_cut % BYTES_PER_SAMPLE
        if best_cut <= pos:
            best_cut = min(total_len, pos + max_bytes)
            best_cut -= best_cut % BYTES_PER_SAMPLE
        chunks.append(pcm_bytes[pos:best_cut])
        pos = best_cut
    return [c for c in chunks if c]


def _audio_file_to_compact_audio(
    audio_bytes: bytes,
    suffix: str = ".ogg",
    *,
    max_output_bytes: int = 15 * 1024 * 1024,
) -> tuple[bytes, str]:
    """Transcode bounded audio into a compact 16 kHz mono MP3 (or validated WAV fallback)."""
    suffix = suffix.lower()
    if not audio_bytes or len(audio_bytes) > MAX_AUDIO_FILE_BYTES:
        raise MediaError("音频大小须在 1 字节至 100 MiB 之间。", code="invalid_audio", status=413)
    demuxer = _AUDIO_DEMUXERS.get(suffix)
    if demuxer is None:
        raise MediaError("不支持此音频格式", code="invalid_audio", status=415)
    if not shutil.which("ffmpeg"):
        if suffix == ".wav" and len(audio_bytes) <= max_output_bytes:
            _audio_file_to_pcm(audio_bytes, suffix=".wav")
            return audio_bytes, "wav"
        raise MediaError("缺少 FFmpeg；无法压缩音频发送给多模态模型。", code="asr_not_ready", status=503)
    for bitrate in ("32k", "24k"):
        out = _run_ffmpeg_audio(
            audio_bytes,
            demuxer,
            ["-map", "0:a:0", "-vn", "-sn", "-dn", "-t", str(MAX_AUDIO_SECONDS),
             "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "libmp3lame", "-b:a", bitrate, "-f", "mp3", "pipe:1"],
        )
        if len(out) <= max_output_bytes:
            return out, "mp3"
    raise MediaError("音频压缩后仍超过模型单次输入上限，请拆分文件。", code="audio_too_long", status=413)


def _pcm_to_wav(pcm_bytes: bytes) -> bytes:
    """Wrap little-endian int16 PCM in a WAV container."""
    block_align = CHANNELS * BYTES_PER_SAMPLE
    data_size = len(pcm_bytes)
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + data_size, b"WAVE", b"fmt ",
                       16, 1, CHANNELS, SAMPLE_RATE, _PCM_BYTES_PER_SECOND, block_align,
                       BYTES_PER_SAMPLE * 8, b"data", data_size) + pcm_bytes


def check_stt_availability(local_files_only: bool = True, config: dict | None = None) -> tuple[bool, str | None]:
    """Retain the local entry point; cloud processing uses explicit Web adapters."""
    from .xasr import readiness

    status = readiness(config)
    return status["available"], status["reason"] or None


def get_stt_backend_name(local_files_only: bool = True, config: dict | None = None) -> str:
    return "X-ASR" if check_stt_availability(local_files_only, config)[0] else "(none)"


def transcribe(pcm_bytes: bytes, keyterms=None, language: str = "auto",
               local_files_only: bool = True, config: dict | None = None) -> str:
    """Transcribe PCM locally; legacy hint arguments never select a cloud route."""
    del keyterms, language, local_files_only, config  # Retained only for signature compatibility.
    from .xasr import transcribe_pcm

    return "\n".join(item["raw"] for item in transcribe_pcm(pcm_bytes)) if pcm_bytes else ""


def transcribe_audio_file(audio_bytes: bytes, suffix: str = ".ogg", language: str = "auto",
                          local_files_only: bool = True, max_duration_seconds: int = MAX_AUDIO_SECONDS,
                          keyterms=None, config: dict | None = None) -> str:
    """Decode bounded audio and recognize locally, with no network fallback."""
    del language, local_files_only, keyterms, config  # Retained only for signature compatibility.
    if type(max_duration_seconds) is not int or max_duration_seconds <= 0:
        raise ValueError("max_duration_seconds must be a positive integer")
    try:
        pcm = _audio_file_to_pcm(audio_bytes, suffix)
    except (RuntimeError, OSError, ValueError) as exc:
        raise RuntimeError("Local audio conversion failed; check the recording and FFmpeg.") from exc
    if len(pcm) > _PCM_BYTES_PER_SECOND * max_duration_seconds:
        raise RuntimeError("Audio duration exceeds the configured limit")
    return transcribe(pcm)
