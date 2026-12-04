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

MAX_AUDIO_SECONDS = 900
MAX_AUDIO_FILE_BYTES = 8 * 1024 * 1024
_PCM_BYTES_PER_SECOND = SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE


def _audio_file_to_pcm(audio_bytes: bytes, suffix: str = ".ogg") -> bytes:
    """Decode only the supplied bytes, with no external media references."""
    if not audio_bytes or len(audio_bytes) > MAX_AUDIO_FILE_BYTES:
        raise MediaError("音频大小须在 1 字节至 8 MiB 之间。", code="invalid_audio", status=413)
    suffix = suffix.lower()
    if suffix == ".wav":
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as audio:
                if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (SAMPLE_RATE, CHANNELS, BYTES_PER_SAMPLE):
                    frames = audio.getnframes()
                    if frames > SAMPLE_RATE * MAX_AUDIO_SECONDS:
                        raise MediaError("音频超过15分钟，请拆分文件", code="audio_too_long", status=413)
                    pcm = audio.readframes(frames)
                    if not pcm or len(pcm) != frames * BYTES_PER_SAMPLE:
                        raise MediaError("WAV 音频为空或不完整", code="invalid_audio")
                    return pcm
        except (wave.Error, EOFError):
            pass
    demuxers = {".wav": "wav", ".mp3": "mp3", ".webm": "matroska", ".ogg": "ogg", ".m4a": "mov", ".mp4": "mov"}
    demuxer = demuxers.get(suffix)
    if demuxer is None:
        raise MediaError("不支持此音频格式", code="invalid_audio", status=415)
    executable = shutil.which("ffmpeg")
    if not executable:
        raise MediaError("缺少 FFmpeg；可上传 16kHz 单声道 PCM WAV 或手工整理。", code="asr_not_ready", status=503)
    prefix = [executable, "-v", "error", "-xerror", "-nostdin", "-f", demuxer]
    output = ["-map", "0:a:0", "-vn", "-sn", "-dn", "-t", str(MAX_AUDIO_SECONDS + 1),
              "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "pipe:1"]
    options = dict(stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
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
                                         "-use_absolute_path", "0", "-i", f"/proc/self/fd/{fd}", *output],
                                        stdin=subprocess.DEVNULL, pass_fds=(fd,), **options)
        else:
            result = subprocess.run([*prefix, "-protocol_whitelist", "pipe", "-i", "pipe:0", *output],
                                    input=audio_bytes, **options)
    except subprocess.TimeoutExpired as exc:
        raise MediaError("音频转换超时，请拆分文件", code="audio_timeout") from exc
    except OSError as exc:
        raise MediaError("无法启动本地音频转换。", code="asr_not_ready", status=503) from exc
    if result.returncode or not result.stdout or len(result.stdout) % BYTES_PER_SAMPLE:
        raise MediaError("无法解码音频，请核对文件的实际格式", code="invalid_audio")
    if len(result.stdout) > _PCM_BYTES_PER_SECOND * MAX_AUDIO_SECONDS:
        raise MediaError("音频超过15分钟，请拆分文件", code="audio_too_long", status=413)
    return result.stdout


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
