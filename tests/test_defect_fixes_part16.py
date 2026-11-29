"""Shared audio conversion, local speech dispatch and vocabulary regressions."""
from __future__ import annotations

import pytest

from jjkingcode.common.media import MediaError
from jjkingcode.voice import stt, keyterms, qwen_asr, xasr


@pytest.mark.parametrize("error", [MediaError("缺少 FFmpeg"), ValueError("Invalid audio container")])
@pytest.mark.parametrize("local_files_only", [True, False])
def test_file_conversion_errors_never_send_audio_to_cloud(monkeypatch, error, local_files_only):
    def fail(*args):
        raise error

    monkeypatch.setattr(stt, "_audio_file_to_pcm", fail)
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-local-speech")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "not-for-local-speech")
    monkeypatch.setattr(qwen_asr, "transcribe_pcm", lambda *_: pytest.fail("unexpected cloud call"))
    with pytest.raises(RuntimeError, match="Local audio conversion") as exc:
        stt.transcribe_audio_file(b"test", local_files_only=local_files_only)
    assert exc.value.__cause__ is error


def test_local_availability_does_not_depend_on_cloud_key(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "not-for-local-speech")
    monkeypatch.delenv(xasr.MODEL_DIR_ENV, raising=False)
    assert stt.check_stt_availability(local_files_only=False)[0] is False
    assert stt.get_stt_backend_name(local_files_only=False) == "(none)"


def test_transcribe_uses_only_local_adapter(monkeypatch):
    pcm = b"\x01\x00" * 1600
    def recognize(value):
        assert value == pcm
        return [{"raw": "水稻播种"}, {"raw": "校对用量"}]
    monkeypatch.setattr(xasr, "transcribe_pcm", recognize)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "not-for-local-speech")
    assert stt.transcribe(pcm, keyterms=["仅云端使用"], local_files_only=False) == "水稻播种\n校对用量"


def test_pcm_recognition_format_is_independent_of_microphone_capture():
    from jjkingcode.voice.pcm import SAMPLE_RATE, CHANNELS, BYTES_PER_SAMPLE
    assert (SAMPLE_RATE, CHANNELS, BYTES_PER_SAMPLE) == (16000, 1, 2)
    assert stt.SAMPLE_RATE == qwen_asr.SAMPLE_RATE == SAMPLE_RATE
    assert stt.CHANNELS == CHANNELS and stt.BYTES_PER_SAMPLE == BYTES_PER_SAMPLE


def test_xasr_model_directory_requires_all_expected_files(tmp_path, monkeypatch):
    monkeypatch.setenv(xasr.MODEL_DIR_ENV, str(tmp_path))
    assert not xasr.readiness()["configured"]
    for name in xasr.MODEL_FILES:
        (tmp_path / name).write_bytes(b"fixture")
    assert xasr.readiness()["configured"]


# ── 4. Agricultural keyterms optimization ─────────────────────────────────────

def test_agri_keyterms_support(monkeypatch):
    """Agricultural vocabulary defaults on, with explicit config and opt-out."""
    monkeypatch.setattr(keyterms, "_configured_keyterms", lambda: None)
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

    # The default is deliberate and independent of the working directory.
    assert "尿素" in keyterms.get_voice_keyterms(config={})
    assert "尿素" not in keyterms.get_voice_keyterms(config={"voice_agri_keyterms": False})
