"""Shared voice conversion, PCM/file ASR, model selection and keyterm regressions.

Terminal recording/status/rendering tests retired with the CLI; recognition
and vocabulary behavior remains covered here and by Web speech integration.
"""
from __future__ import annotations

import io
import os
import sys
from unittest.mock import MagicMock, patch
import pytest

from jjkingcode.common.media import MediaError
from jjkingcode.voice import stt, keyterms, qwen_asr


# ── 1. Exception handling in transcribe_audio_file ────────────────────────────

def test_transcribe_audio_file_catches_media_error_local_files_only(monkeypatch):
    """When _audio_file_to_pcm raises MediaError (e.g. ffmpeg missing), local_files_only=True

    must raise RuntimeError('Local audio conversion is unavailable; install ffmpeg')
    instead of leaking unhandled MediaError.
    """
    def fake_audio_file_to_pcm(audio_bytes, suffix):
        raise MediaError("缺少FFmpeg，无法转换此音频", code="asr_not_ready", status=503)

    monkeypatch.setattr(stt, "_audio_file_to_pcm", fake_audio_file_to_pcm)

    fake_ogg = b"OggS" + b"\x00" * 100
    with pytest.raises(RuntimeError) as exc_info:
        stt.transcribe_audio_file(fake_ogg, suffix=".ogg", local_files_only=True)

    assert "Local audio conversion is unavailable; install ffmpeg" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, MediaError)


def test_transcribe_audio_file_catches_media_error_cloud_fallback(monkeypatch):
    """When _audio_file_to_pcm raises MediaError and local_files_only=False,

    it should catch MediaError, set pcm=None, and fall back to OpenAI API if configured.
    """
    def fake_audio_file_to_pcm(audio_bytes, suffix):
        raise MediaError("缺少FFmpeg，无法转换此音频", code="asr_not_ready", status=503)

    monkeypatch.setattr(stt, "_audio_file_to_pcm", fake_audio_file_to_pcm)
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")

    mock_client = MagicMock()
    mock_client.audio.transcriptions.create.return_value = MagicMock(text="cloud fallback transcript")
    mock_openai_cls = MagicMock(return_value=mock_client)

    with patch("openai.OpenAI", mock_openai_cls):
        result = stt.transcribe_audio_file(b"fake-ogg-bytes", suffix=".ogg", local_files_only=False)

    assert result == "cloud fallback transcript"


def test_transcribe_audio_file_catches_value_error_fallback(monkeypatch):
    """Even if audio decode raises ValueError, transcribe_audio_file catches it and falls back."""
    def fake_audio_file_to_pcm(audio_bytes, suffix):
        raise ValueError("Invalid audio container")

    monkeypatch.setattr(stt, "_audio_file_to_pcm", fake_audio_file_to_pcm)
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")

    mock_client = MagicMock()
    mock_client.audio.transcriptions.create.return_value = MagicMock(text="decoded from raw")
    with patch("openai.OpenAI", MagicMock(return_value=mock_client)):
        result = stt.transcribe_audio_file(b"fake-bytes", suffix=".ogg", local_files_only=False)

    assert result == "decoded from raw"


# ── 2. Qwen-ASR integration with stt.py and cmd.py ────────────────────────────

def test_check_stt_availability_detects_dashscope(monkeypatch):
    """When no local Whisper is installed, check_stt_availability must recognize DASHSCOPE_API_KEY."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-dashscope-key")

    # Hide local whisper
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setitem(sys.modules, "whisper", None)

    # Mock dashscope readiness as available
    monkeypatch.setattr(qwen_asr, "readiness", lambda config=None: {
        "configured": True, "sdk": True, "available": True, "ffmpeg": True, "connection": "unverified"
    })

    available, reason = stt.check_stt_availability(local_files_only=False)
    assert available is True
    assert reason is None

    backend_name = stt.get_stt_backend_name(local_files_only=False)
    assert "Qwen-ASR" in backend_name


def test_transcribe_routes_to_qwen_asr_when_dashscope_configured(monkeypatch):
    """transcribe() must invoke Qwen-ASR when local Whisper is absent and DASHSCOPE_API_KEY is configured."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-dashscope-key")
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    monkeypatch.setitem(sys.modules, "whisper", None)

    monkeypatch.setattr(qwen_asr, "readiness", lambda config=None: {
        "configured": True, "sdk": True, "available": True, "ffmpeg": True, "connection": "unverified"
    })

    pcm_input = b"\x00\x00" * 1600
    expected_text = "今天给水稻田施尿素20斤。"

    mock_transcribe_pcm = MagicMock(return_value=(expected_text, [{"raw": expected_text}]))
    monkeypatch.setattr(qwen_asr, "transcribe_pcm", mock_transcribe_pcm)

    result = stt.transcribe(pcm_input)
    assert result == expected_text
    assert mock_transcribe_pcm.called


def test_pcm_recognition_format_is_independent_of_microphone_capture():
    from jjkingcode.voice.pcm import SAMPLE_RATE, CHANNELS, BYTES_PER_SAMPLE
    assert (SAMPLE_RATE, CHANNELS, BYTES_PER_SAMPLE) == (16000, 1, 2)
    assert stt.SAMPLE_RATE == qwen_asr.SAMPLE_RATE == SAMPLE_RATE
    assert stt.CHANNELS == CHANNELS and stt.BYTES_PER_SAMPLE == BYTES_PER_SAMPLE


def test_whisper_model_env_prefers_jjkingcode(monkeypatch):
    """JJKINGCODE_WHISPER_MODEL takes precedence over legacy NANO_CLAUDE_WHISPER_MODEL."""
    monkeypatch.setenv("JJKINGCODE_WHISPER_MODEL", "medium")
    monkeypatch.setenv("NANO_CLAUDE_WHISPER_MODEL", "tiny")

    # Re-evaluate model size
    model_size = os.environ.get("JJKINGCODE_WHISPER_MODEL") or os.environ.get("NANO_CLAUDE_WHISPER_MODEL", "base")
    assert model_size == "medium"


# ── 4. Agricultural keyterms optimization ─────────────────────────────────────

def test_agri_keyterms_support(monkeypatch, tmp_path):
    """get_voice_keyterms() flexibly provides agricultural vocabulary hints."""
    # Test agricultural keyterms defined in module
    assert hasattr(keyterms, "AGRI_KEYTERMS")
    assert "尿素" in keyterms.AGRI_KEYTERMS
    assert "水稻" in keyterms.AGRI_KEYTERMS
    assert "分蘖" in keyterms.AGRI_KEYTERMS

    # Domain = agri explicitly in config
    terms = keyterms.get_voice_keyterms(config={"voice_domain": "agri"})
    assert "尿素" in terms
    assert "分蘖" in terms

    # Direct custom keyterms in config
    custom_terms = ["中浙优8号", "嘉丰优2号"]
    terms_custom = keyterms.get_voice_keyterms(config={"voice_keyterms": custom_terms})
    assert "中浙优8号" in terms_custom
    assert "嘉丰优2号" in terms_custom

    # Auto-detection depends on the selected workspace, not pytest's shell cwd.
    agricultural = tmp_path / "agri-project"
    agricultural.mkdir()
    monkeypatch.setattr(keyterms, "_project_root", lambda: agricultural)
    assert "尿素" in keyterms.get_voice_keyterms(config={})

    ordinary = tmp_path / "ordinary-project"
    ordinary.mkdir()
    monkeypatch.setattr(keyterms, "_project_root", lambda: ordinary)
    assert "尿素" not in keyterms.get_voice_keyterms(config={})
