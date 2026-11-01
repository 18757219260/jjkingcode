"""Speech-to-text (STT) backends.

Backend priority (tried in order):
  1. faster-whisper  — local, offline, fastest, best for coding vocab.
                       pip install faster-whisper
  2. openai-whisper  — local, offline, original OpenAI Whisper library.
                       pip install openai-whisper
  3. OpenAI Whisper API — cloud, needs OPENAI_API_KEY.
                          pip install openai  (already in requirements)

All backends receive raw PCM (int16, 16 kHz, mono) and return a text string.
Keyterms are passed as initial_prompt to local Whisper backends as
project-specific vocabulary hints.
"""

from __future__ import annotations

import io
import os
import struct
import tempfile
from pathlib import Path
from typing import List, Optional

from jjkingcode.common.media import MediaError
from .pcm import SAMPLE_RATE, CHANNELS, BYTES_PER_SAMPLE

MAX_AUDIO_SECONDS = 900

# ── Cached model handles ──────────────────────────────────────────────────

_faster_whisper_model = None
_openai_whisper_model = None

# Model size: "tiny", "base", "small", "medium", "large-v2", "large-v3"
# "base" is a good balance of speed and accuracy for coding dictation.
# Override with env var JJKINGCODE_WHISPER_MODEL or legacy NANO_CLAUDE_WHISPER_MODEL.
DEFAULT_MODEL_SIZE = os.environ.get("JJKINGCODE_WHISPER_MODEL") or os.environ.get("NANO_CLAUDE_WHISPER_MODEL", "base")


# ── OGG/audio file → PCM conversion ──────────────────────────────────────

def _audio_file_to_pcm(audio_bytes: bytes, suffix: str = ".ogg") -> bytes:
    """Decode bounded browser/file audio without enabling ffmpeg URL protocols."""
    import shutil
    import subprocess
    import wave
    from jjkingcode.common.media import MediaError

    if not audio_bytes or len(audio_bytes) > 8 * 1024 * 1024:
        raise MediaError("Audio input must be between 1 byte and 8 MB", code="invalid_audio", status=413)
    suffix = suffix.lower()
    if suffix == ".wav":
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as audio:
                if audio.getframerate() == SAMPLE_RATE and audio.getnchannels() == CHANNELS and audio.getsampwidth() == BYTES_PER_SAMPLE:
                    frames = audio.getnframes()
                    if frames > SAMPLE_RATE * MAX_AUDIO_SECONDS:
                        raise MediaError("音频超过15分钟，请拆分文件", code="audio_too_long", status=413)
                    pcm = audio.readframes(frames)
                    if len(pcm) != frames * BYTES_PER_SAMPLE:
                        raise MediaError("WAV音频不完整", code="invalid_audio")
                    return pcm
        except (wave.Error, EOFError):
            pass
    demuxers = {".wav": "wav", ".mp3": "mp3", ".webm": "matroska", ".ogg": "ogg", ".m4a": "mov", ".mp4": "mov"}
    if suffix not in demuxers:
        raise MediaError("不支持此音频格式", code="invalid_audio", status=415)
    executable = shutil.which("ffmpeg")
    if not executable:
        raise MediaError("缺少FFmpeg，无法转换此音频；可上传16kHz单声道PCM WAV或手工转写", code="asr_not_ready", status=503)
    command = [executable, "-v", "error", "-nostdin", "-protocol_whitelist", "pipe",
               "-f", demuxers[suffix], "-i", "pipe:0", "-t", str(MAX_AUDIO_SECONDS + 1), "-vn",
               "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "pipe:1"]
    try:
        result = subprocess.run(command, input=audio_bytes, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise MediaError("音频转换超时，请拆分文件", code="audio_timeout") from exc
    if result.returncode or not result.stdout:
        raise MediaError("无法解码音频，请核对文件格式", code="invalid_audio")
    if len(result.stdout) > SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE * MAX_AUDIO_SECONDS:
        raise MediaError("音频超过15分钟，请拆分文件", code="audio_too_long", status=413)
    return result.stdout


# ── WAV helper ────────────────────────────────────────────────────────────

def _pcm_to_wav(pcm_bytes: bytes) -> bytes:
    """Wrap raw int16 PCM in a minimal WAV container."""
    num_samples = len(pcm_bytes) // BYTES_PER_SAMPLE
    byte_rate = SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE
    block_align = CHANNELS * BYTES_PER_SAMPLE
    data_size = len(pcm_bytes)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,          # chunk size
        1,           # PCM format
        CHANNELS,
        SAMPLE_RATE,
        byte_rate,
        block_align,
        16,          # bits per sample
        b"data",
        data_size,
    )
    return header + pcm_bytes


# ── Availability ──────────────────────────────────────────────────────────

def check_stt_availability(local_files_only: bool = False, config: dict | None = None) -> tuple[bool, str | None]:
    """Return (available, reason_if_not), optionally excluding cloud STT."""
    try:
        import faster_whisper  # noqa: F401
        return True, None
    except ImportError:
        pass
    try:
        import whisper  # noqa: F401
        return True, None
    except ImportError:
        pass
    if not local_files_only:
        try:
            from . import qwen_asr
            if qwen_asr.readiness(config)["available"]:
                return True, None
        except Exception:
            pass
        if os.environ.get("OPENAI_API_KEY"):
            return True, None

    return False, (
        "No local STT backend available. Install faster-whisper or openai-whisper."
        if local_files_only else
        "No STT backend available. Install a local Whisper backend or configure cloud STT (DASHSCOPE_API_KEY or OPENAI_API_KEY)."
    )


def get_stt_backend_name(local_files_only: bool = False, config: dict | None = None) -> str:
    """Return the name of the local backend, or cloud only when permitted."""
    try:
        import faster_whisper  # noqa: F401
        return f"faster-whisper ({DEFAULT_MODEL_SIZE})"
    except ImportError:
        pass
    try:
        import whisper  # noqa: F401
        return f"openai-whisper ({DEFAULT_MODEL_SIZE})"
    except ImportError:
        pass
    if not local_files_only:
        try:
            from . import qwen_asr
            if qwen_asr.readiness(config)["available"]:
                return f"Qwen-ASR ({qwen_asr.ASR_MODEL})"
        except Exception:
            pass
        if os.environ.get("OPENAI_API_KEY"):
            return "OpenAI Whisper API"
    return "(none)"


# ── faster-whisper ────────────────────────────────────────────────────────

def _get_faster_whisper_model(local_files_only: bool = False):
    global _faster_whisper_model
    if _faster_whisper_model is None:
        from faster_whisper import WhisperModel
        # Use CPU by default; set device="cuda" if GPU available.
        device = "cuda" if _has_cuda() else "cpu"
        compute = "float16" if device == "cuda" else "int8"
        _faster_whisper_model = WhisperModel(
            DEFAULT_MODEL_SIZE,
            device=device,
            compute_type=compute,
            local_files_only=local_files_only,
        )
    return _faster_whisper_model


def _has_cuda() -> bool:
    try:
        import torch
        return torch.cuda.is_available()
    except ImportError:
        pass
    try:
        import ctranslate2
        return "cuda" in ctranslate2.get_supported_compute_types("cuda")
    except Exception:
        return False


def _transcribe_faster_whisper(
    pcm_bytes: bytes,
    keyterms: List[str],
    language: Optional[str],
    local_files_only: bool = False,
) -> str:
    import numpy as np

    model = _get_faster_whisper_model(local_files_only=local_files_only)

    # Convert int16 PCM to float32 normalised array
    audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0

    initial_prompt = _keyterms_to_prompt(keyterms)
    lang = None if not language or language == "auto" else language

    segments, _info = model.transcribe(
        audio,
        language=lang,
        initial_prompt=initial_prompt,
        vad_filter=True,          # skip silent regions
        vad_parameters=dict(
            min_silence_duration_ms=300,
        ),
    )
    return " ".join(seg.text for seg in segments).strip()


# ── openai-whisper ────────────────────────────────────────────────────────

def _get_openai_whisper_model(local_files_only: bool = False):
    global _openai_whisper_model
    if _openai_whisper_model is None:
        import whisper
        if local_files_only:
            from urllib.parse import urlparse
            model_url = getattr(whisper, "_MODELS", {}).get(DEFAULT_MODEL_SIZE)
            if not model_url:
                raise RuntimeError("Unknown local Whisper model")
            model_path = Path.home() / ".cache" / "whisper" / Path(urlparse(model_url).path).name
            if not model_path.is_file():
                raise RuntimeError("Local Whisper model is not cached; download it separately first")
            _openai_whisper_model = whisper.load_model(str(model_path))
        else:
            _openai_whisper_model = whisper.load_model(DEFAULT_MODEL_SIZE)
    return _openai_whisper_model


def _transcribe_openai_whisper(
    pcm_bytes: bytes,
    keyterms: List[str],
    language: Optional[str],
    local_files_only: bool = False,
) -> str:
    import numpy as np

    model = _get_openai_whisper_model(local_files_only=local_files_only)
    audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0

    initial_prompt = _keyterms_to_prompt(keyterms)
    options: dict = {"initial_prompt": initial_prompt} if initial_prompt else {}
    if language and language != "auto":
        options["language"] = language

    result = model.transcribe(audio, **options)
    return result.get("text", "").strip()


# ── OpenAI Whisper API ────────────────────────────────────────────────────

def _transcribe_openai_api(
    pcm_bytes: bytes,
    language: Optional[str],
    keyterms: Optional[List[str]] = None,
) -> str:
    from openai import OpenAI

    client = OpenAI()  # uses OPENAI_API_KEY from env
    wav = _pcm_to_wav(pcm_bytes)

    kwargs: dict = {"model": "whisper-1", "file": ("audio.wav", io.BytesIO(wav), "audio/wav")}
    if language and language != "auto":
        kwargs["language"] = language
    prompt = _keyterms_to_prompt(keyterms or [])
    if prompt:
        kwargs["prompt"] = prompt

    transcript = client.audio.transcriptions.create(**kwargs)
    return transcript.text.strip()


# ── Keyterms → prompt ─────────────────────────────────────────────────────

def _keyterms_to_prompt(keyterms: List[str]) -> str:
    """Convert a list of keywords into a Whisper initial_prompt string.

    Whisper treats the initial_prompt as preceding context; sprinkling the
    vocabulary terms nudges the model to prefer these spellings.
    """
    if not keyterms:
        return ""
    # Keep it short — Whisper truncates at ~224 tokens.
    return ", ".join(keyterms[:40])


# ── Public entry point ────────────────────────────────────────────────────

def transcribe(
    pcm_bytes: bytes,
    keyterms: Optional[List[str]] = None,
    language: str = "auto",
    local_files_only: bool = False,
    config: Optional[dict] = None,
) -> str:
    """Transcribe raw PCM audio to text.

    Args:
        pcm_bytes: Raw int16 PCM, 16 kHz, mono.
        keyterms:  Vocabulary hints (coding or agricultural).
        language:  BCP-47 language code, or 'auto' for detection.
        local_files_only: Prohibit network STT backends if True.
        config:    Optional configuration dictionary (API keys, preferences).

    Returns:
        Transcribed text, or empty string if audio contains no speech.
    """
    if not pcm_bytes:
        return ""

    terms = keyterms or []
    lang = None if language == "auto" else language

    # faster-whisper (local, preferred)
    try:
        import faster_whisper  # noqa: F401
        return _transcribe_faster_whisper(
            pcm_bytes, terms, lang, local_files_only=local_files_only)
    except ImportError:
        pass

    # openai-whisper (local, fallback)
    try:
        import whisper  # noqa: F401
        return _transcribe_openai_whisper(
            pcm_bytes, terms, lang, local_files_only=local_files_only)
    except ImportError:
        pass

    # Cloud STT backends (when local_files_only is False)
    if not local_files_only:
        # Qwen-ASR (DashScope)
        try:
            from . import qwen_asr
            if qwen_asr.readiness(config)["available"]:
                text, _ = qwen_asr.transcribe_pcm(pcm_bytes, config=config)
                return text
        except Exception:
            if not os.environ.get("OPENAI_API_KEY"):
                raise

        # OpenAI Whisper API (cloud, fallback)
        if os.environ.get("OPENAI_API_KEY"):
            return _transcribe_openai_api(pcm_bytes, lang, keyterms=terms)

    raise RuntimeError(
        "No STT backend available.\n"
        "Install faster-whisper:  pip install faster-whisper\n"
        "Or set DASHSCOPE_API_KEY / OPENAI_API_KEY to use cloud STT."
    )


def transcribe_audio_file(
    audio_bytes: bytes,
    suffix: str = ".ogg",
    language: str = "auto",
    local_files_only: bool = False,
    max_duration_seconds: int = MAX_AUDIO_SECONDS,
    keyterms: Optional[List[str]] = None,
    config: Optional[dict] = None,
) -> str:
    """Transcribe bounded audio, optionally prohibiting all network fallback."""
    if not audio_bytes or len(audio_bytes) > 8 * 1024 * 1024:
        raise RuntimeError("Audio input must be between 1 byte and 8 MB")
    if not isinstance(max_duration_seconds, int) or max_duration_seconds <= 0:
        raise ValueError("max_duration_seconds must be a positive integer")

    try:
        pcm = _audio_file_to_pcm(audio_bytes, suffix)
    except (RuntimeError, FileNotFoundError, ValueError, MediaError) as exc:
        if local_files_only:
            raise RuntimeError("Local audio conversion is unavailable; install ffmpeg") from exc
        pcm = None

    if pcm is not None:
        max_pcm_bytes = SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE * max_duration_seconds
        if len(pcm) > max_pcm_bytes:
            raise RuntimeError("Audio duration exceeds the configured limit")
        try:
            return transcribe(pcm, keyterms=keyterms, language=language,
                              local_files_only=local_files_only, config=config)
        except RuntimeError:
            if local_files_only:
                raise
            # Keep the legacy cloud fallback for non-web callers only.

    if not local_files_only and os.environ.get("OPENAI_API_KEY"):
        from openai import OpenAI
        client = OpenAI()
        kwargs: dict = {"model": "whisper-1", "file": (f"audio{suffix}", io.BytesIO(audio_bytes), "audio/ogg")}
        lang = None if language == "auto" else language
        if lang:
            kwargs["language"] = lang
        prompt = _keyterms_to_prompt(keyterms or [])
        if prompt:
            kwargs["prompt"] = prompt
        transcript = client.audio.transcriptions.create(**kwargs)
        return transcript.text.strip()

    raise RuntimeError(
        "Cannot transcribe audio file locally. Install ffmpeg and a cached local Whisper model."
    )
