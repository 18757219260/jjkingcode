from __future__ import annotations

import io
import sys
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from jjkingcode.common.media import MediaError
from jjkingcode.web.attachments import AttachmentStore
from jjkingcode.voice import qwen_asr, stt
from jjkingcode.tools import file


@pytest.fixture(autouse=True)
def no_real_cloud_keys(monkeypatch):
    for name in ("DASHSCOPE_API_KEY", "ZHIPU_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def audio():
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\0\0" * 1600)
    return output.getvalue()


@pytest.fixture
def sdk(monkeypatch):
    state = SimpleNamespace(
        calls=[], paths=[], status=200, code="", error=None,
        sentences=[{"text": "昨天施尿素20斤。", "begin_time": 0,
                    "end_time": 80, "sentence_end": True},
                   {"text": "今天灌水。", "begin_time": 80,
                    "end_time": 100, "sentence_end": True}],
        barrier=None,
    )
    root = ModuleType("dashscope")
    root.__spec__ = ModuleSpec("dashscope", loader=None)
    root.api_key = "global-key-must-not-change"
    root.base_websocket_api_url = "wss://sdk-default.invalid/inference"
    audio_module = ModuleType("dashscope.audio")
    asr_module = ModuleType("dashscope.audio.asr")

    class Recognition:
        def __init__(self, **kwargs):
            state.calls.append(kwargs)
            self.kwargs = kwargs

        def call(self, filename):
            path = Path(filename)
            state.paths.append(path)
            with wave.open(str(path), "rb") as wav:
                assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
            if state.barrier:
                state.barrier.wait(timeout=5)
            if state.error:
                raise state.error
            return SimpleNamespace(status_code=state.status, code=state.code,
                                   message="unsafe provider message: secret-key",
                                   get_sentence=lambda: state.sentences)

    asr_module.Recognition = Recognition
    audio_module.asr = asr_module
    root.audio = audio_module
    monkeypatch.setitem(sys.modules, "dashscope", root)
    monkeypatch.setitem(sys.modules, "dashscope.audio", audio_module)
    monkeypatch.setitem(sys.modules, "dashscope.audio.asr", asr_module)
    state.root = root
    return state


def test_qwen_file_call_uses_request_key_and_keeps_sdk_default(audio, sdk):
    result = qwen_asr.transcribe("voice.wav", audio, {"dashscope_api_key": "session-key"})
    assert result["text"] == "昨天施尿素20斤。今天灌水。"
    assert result["model"] == "qwen-audio-3.1-asr-flash-streaming"
    assert result["processor"] == "cloud_asr"
    assert result["status"] == "transcribed_unreviewed"
    assert result["complete"] is True
    assert result["segments"] == [
        {"raw": "昨天施尿素20斤。", "start_seconds": 0, "end_seconds": 0.08},
        {"raw": "今天灌水。", "start_seconds": 0.08, "end_seconds": 0.1},
    ]
    call = sdk.calls[0]
    assert call["api_key"] == "session-key"
    assert call["format"] == "wav"
    assert call["sample_rate"] == 16000
    assert call["callback"] is None
    assert 0 < call["request_timeout"] <= stt.MAX_AUDIO_SECONDS + 60
    assert "base_address" not in call
    assert sdk.root.api_key == "global-key-must-not-change"
    assert sdk.root.base_websocket_api_url == "wss://sdk-default.invalid/inference"
    assert all(not path.exists() for path in sdk.paths)


def test_mp3_upload_is_normalized_before_qwen_file_call(audio, sdk, monkeypatch):
    with wave.open(io.BytesIO(audio), "rb") as wav:
        pcm = wav.readframes(wav.getnframes())
    decoded = []

    def decode(data, suffix):
        decoded.append((data, suffix))
        return pcm

    monkeypatch.setattr(qwen_asr, "_audio_file_to_pcm", decode)
    result = qwen_asr.transcribe("voice.mp3", b"encoded-mp3", {"dashscope_api_key": "session-key"})
    assert decoded == [(b"encoded-mp3", ".mp3")]
    assert result["complete"] is True
    assert sdk.calls[0]["format"] == "wav"
    assert all(not path.exists() for path in sdk.paths)


def test_asr_key_is_independent_of_vision_key(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "env-asr")
    monkeypatch.setenv("ZHIPU_API_KEY", "env-vision")
    assert qwen_asr.api_key({}) == "env-asr"
    assert qwen_asr.api_key({"dashscope_api_key": "session-asr"}) == "session-asr"
    assert file.vision_readiness({"zhipu_api_key": "session-vision"})["configured"] is False
    assert file.vision_readiness({"image_vision_model": "zhipu/fixture"})["configured"] is True
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    assert not qwen_asr.api_key({"zhipu_api_key": "vision-only"})
    assert not qwen_asr.api_key({"qwen_api_key": "chat-only"})


def test_vision_key_does_not_enable_qwen_transcription(audio, sdk):
    with pytest.raises(MediaError) as failure:
        qwen_asr.transcribe("voice.wav", audio, {"zhipu_api_key": "vision-only"})
    assert failure.value.code == "cloud_not_configured"
    assert sdk.calls == []


def test_readiness_separates_asr_and_vision(monkeypatch):
    monkeypatch.setattr(qwen_asr.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(qwen_asr.shutil, "which", lambda name: None)
    asr = qwen_asr.readiness({"dashscope_api_key": "asr-key"})
    assert asr["available"] is True
    assert asr["configured"] is True
    assert asr["sdk"] is True
    assert file.vision_readiness({"dashscope_api_key": "asr-key"})["available"] is False
    assert asr["ffmpeg"] is False
    assert file.vision_readiness({"zhipu_api_key": "vision-key"})["available"] is False
    assert file.vision_readiness({"image_vision_model": "zhipu/unverified-fixture"})["available"] is False
    vision = qwen_asr.readiness({"zhipu_api_key": "vision-key"})
    assert vision["available"] is False
    assert vision["configured"] is False
    monkeypatch.setattr(qwen_asr.importlib.util, "find_spec",
                        lambda name: None if name == "dashscope" else object())
    assert qwen_asr.readiness({"dashscope_api_key": "asr-key"})["available"] is False


def test_missing_sdk_returns_actionable_error(audio, monkeypatch):
    monkeypatch.setitem(sys.modules, "dashscope.audio.asr", None)
    with pytest.raises(MediaError) as failure:
        qwen_asr.transcribe("voice.wav", audio, {"dashscope_api_key": "session-key"})
    assert failure.value.code == "asr_not_ready"
    assert failure.value.status == 503


@pytest.mark.parametrize("status,code,expected,status_expected", [
    (401, "InvalidApiKey", "cloud_auth_failed", 503),
    (403, "AccessDenied", "cloud_auth_failed", 503),
    (429, "Throttling", "cloud_rate_limited", 429),
    (500, "InternalError", "cloud_unavailable", 503),
])
def test_qwen_errors_do_not_expose_provider_messages(audio, sdk, status, code, expected, status_expected):
    sdk.status, sdk.code = status, code
    with pytest.raises(MediaError) as failure:
        qwen_asr.transcribe("voice.wav", audio, {"dashscope_api_key": "session-key"})
    assert failure.value.code == expected
    assert failure.value.status == status_expected
    assert "secret-key" not in str(failure.value)
    assert all(not path.exists() for path in sdk.paths)


def test_timeout_cleans_up_file_without_retry(audio, sdk):
    sdk.error = TimeoutError("secret-key must not be logged")
    with pytest.raises(MediaError) as failure:
        qwen_asr.transcribe("voice.wav", audio, {"dashscope_api_key": "session-key"})
    assert failure.value.code == "cloud_timeout"
    assert len(sdk.calls) == 1
    assert all(not path.exists() for path in sdk.paths)


@pytest.mark.parametrize("sentences,code", [
    (None, "empty_recognition"),
    ([], "empty_recognition"),
    ([{"text": "   ", "sentence_end": True}], "empty_recognition"),
    ("not-a-sentence-list", "invalid_cloud_output"),
    ([{"text": 12}], "invalid_cloud_output"),
    ([{"text": "中间文字", "sentence_end": False}], "invalid_cloud_output"),
    ([{"text": "错误时间", "begin_time": 10, "end_time": 5}], "invalid_cloud_output"),
    ([{"text": "错误时间", "begin_time": float("nan"), "end_time": 10}], "invalid_cloud_output"),
])
def test_invalid_or_empty_recognition_is_not_success(audio, sdk, sentences, code):
    sdk.sentences = sentences
    with pytest.raises(MediaError) as failure:
        qwen_asr.transcribe("voice.wav", audio, {"dashscope_api_key": "session-key"})
    assert failure.value.code == code
    assert all(not path.exists() for path in sdk.paths)


def test_missing_timestamps_are_not_fabricated(audio, sdk):
    sdk.sentences = [{"text": "施肥记录", "sentence_end": True}]
    result = qwen_asr.transcribe("voice.wav", audio, {"dashscope_api_key": "session-key"})
    assert result["segments"] == [{"raw": "施肥记录"}]


def test_text_limit_is_enforced_after_recognition(audio, sdk):
    sdk.sentences = [{"text": "田" * (qwen_asr.MAX_TEXT_CHARS + 1), "sentence_end": True}]
    with pytest.raises(MediaError) as failure:
        qwen_asr.transcribe("voice.wav", audio, {"dashscope_api_key": "session-key"})
    assert failure.value.code == "recognition_too_large"
    assert all(not path.exists() for path in sdk.paths)


def test_concurrent_asr_requests_do_not_share_credentials(audio, sdk):
    sdk.barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(qwen_asr.transcribe, "voice.wav", audio,
                               {"dashscope_api_key": key}) for key in ("key-a", "key-b")]
        assert all(future.result()["complete"] for future in futures)
    assert {call["api_key"] for call in sdk.calls} == {"key-a", "key-b"}
    assert sdk.root.api_key == "global-key-must-not-change"
    assert len(set(sdk.paths)) == 2
    assert all(not path.exists() for path in sdk.paths)


def test_attachment_requires_cloud_consent_and_review_before_becoming_source(tmp_path, audio, sdk, monkeypatch):
    store = AttachmentStore(tmp_path / "agri.sqlite3")
    attachment = store.save("u", "s", "voice.wav", "audio/wav", audio)["attachment"]
    config = {"dashscope_api_key": "session-key", "speech_recording_backend": "dashscope"}
    monkeypatch.setattr(qwen_asr, "readiness", lambda _: {"configured": True, "sdk": True, "available": True})
    with pytest.raises(MediaError) as failure:
        store.transcribe("u", attachment["id"], config, backend_id="dashscope")
    assert failure.value.code == "cloud_consent_required"
    assert sdk.calls == []
    processed = store.transcribe("u", attachment["id"], config, cloud_consent=True, backend_id="dashscope")["attachment"]
    assert processed["status"] == "transcribed_unreviewed"
    assert processed["metadata"]["review_required"] is True
    assert processed["metadata"]["original_text"] == processed["text"]
    with pytest.raises(MediaError) as failure:
        store.sources("u", "s", [attachment["id"]])
    assert failure.value.code == "attachment_not_reviewed"
    store.set_transcript("u", attachment["id"], "校对后施尿素20斤")
    sources, texts = store.sources("u", "s", [attachment["id"]])
    assert sources[0]["raw"] == "校对后施尿素20斤"
    assert sources[0]["reviewed"] is True
    assert texts == ["校对后施尿素20斤"]
    assert store.metadata("u", attachment["id"])["attachment"]["metadata"]["original_text"] == processed["text"]


def test_capability_reports_qwen_without_marking_connection_verified(monkeypatch):
    monkeypatch.setattr(qwen_asr.importlib.util, "find_spec", lambda name: object())
    capabilities = {item["id"]: item for item in AttachmentStore.capabilities({"dashscope_api_key": "asr-key", "speech_recording_backend": "dashscope"})}
    assert capabilities["asr"]["configured"] is True
    assert capabilities["asr"]["available"] is True
    assert capabilities["asr"]["recording"]["selected"] == "dashscope"
    assert capabilities["asr"]["connection"] == "unverified"
    vision = capabilities['image_ocr']
    assert vision['fallback_available'] is False
    assert vision['native'] is None
    assert vision['available'] is vision['ocr_available']
