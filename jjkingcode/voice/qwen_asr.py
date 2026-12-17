"""显式同意外发后使用的 Qwen ASR 录音转写适配器。"""
from __future__ import annotations

import importlib.util
import math
import os
from pathlib import Path
import shutil
import tempfile
import urllib.parse
import urllib.request

from jjkingcode.common.media import MediaError
from .pcm import SAMPLE_RATE
from .streaming_asr import MAX_TRANSCRIPT_CHARS

MAX_TEXT_CHARS = MAX_TRANSCRIPT_CHARS
from .stt import _audio_file_to_pcm, _pcm_to_wav, split_pcm_chunks
from .ws_adapters import DEFAULT_DASHSCOPE_MODEL


ASR_MODEL = DEFAULT_DASHSCOPE_MODEL


def api_key(config: dict | None) -> str:
    return (config or {}).get("dashscope_api_key") or os.environ.get("DASHSCOPE_API_KEY", "")


def readiness(config: dict | None) -> dict:
    configured = bool(api_key(config))
    sdk = importlib.util.find_spec("dashscope") is not None
    return {"configured": configured, "sdk": sdk, "available": configured and sdk,
            "ffmpeg": bool(shutil.which("ffmpeg")), "connection": "unverified"}


def _asr_error(error) -> MediaError:
    status = getattr(error, "status_code", None)
    code = str(getattr(error, "code", "") or "").lower()
    name = type(error).__name__
    if isinstance(error, TimeoutError) or status in {408, 504} or "timeout" in code or name in {
            "ServerTimeoutError", "ConnectionTimeoutError", "ReadTimeout", "ConnectTimeout"}:
        return MediaError("阿里云语音转写超时；原附件已保留，不会自动重试", code="cloud_timeout", status=504)
    if status in {401, 403} or code in {"invalidapikey", "invalid_api_key", "accessdenied", "unauthorized"}:
        return MediaError("阿里云语音授权失败，请核对DashScope Key和模型权限", code="cloud_auth_failed", status=503)
    if status == 429 or code in {"throttling", "quotaexhausted", "arrearage"}:
        return MediaError("阿里云语音额度或频率受限；请稍后手动尝试", code="cloud_rate_limited", status=429)
    return MediaError("阿里云语音转写失败；原附件已保留，可手工校对或稍后重试", code="cloud_unavailable", status=503)


def _asr_sentences(result) -> tuple[str, list[dict]]:
    try:
        sentences = result.get_sentence()
    except (AttributeError, TypeError, ValueError) as exc:
        raise MediaError("云端语音返回格式无效", code="invalid_cloud_output", status=502) from exc
    if sentences is None or sentences == []:
        raise MediaError("云端识别未返回文字，请手工整理", code="empty_recognition")
    if not isinstance(sentences, list):
        raise MediaError("云端语音返回格式无效", code="invalid_cloud_output", status=502)
    segments, texts, total_chars = [], [], 0
    for sentence in sentences:
        if not isinstance(sentence, dict) or not isinstance(sentence.get("text"), str) or sentence.get("sentence_end") is False:
            raise MediaError("云端语音未返回完整有效的句子", code="invalid_cloud_output", status=502)
        raw = sentence["text"]
        if not raw.strip():
            continue
        total_chars += len(raw)
        if total_chars > MAX_TRANSCRIPT_CHARS:
            raise MediaError("识别文字超过 128K 字符，请拆分音频", code="recognition_too_large", status=413)
        segment = {"raw": raw}
        for key, target in (("begin_time", "start_seconds"), ("end_time", "end_seconds")):
            value = sentence.get(key)
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise MediaError("云端语音时间戳无效", code="invalid_cloud_output", status=502)
                segment[target] = value / 1000
        if segment.get("end_seconds", float("inf")) < segment.get("start_seconds", 0):
            raise MediaError("云端语音时间戳无效", code="invalid_cloud_output", status=502)
        texts.append(raw)
        segments.append(segment)
    text = "".join(texts).strip()
    if not text:
        raise MediaError("云端识别未返回文字，请手工整理", code="empty_recognition")
    return text, segments


def _transcribe_single_pcm_chunk(pcm: bytes, config: dict | None, key: str, Recognition) -> tuple[str, list[dict]]:
    with tempfile.TemporaryDirectory(prefix="jjkingcode-asr-") as directory:
        audio = Path(directory) / "audio.wav"
        audio.write_bytes(_pcm_to_wav(pcm))
        audio.chmod(0o600)
        timeout = max(60, math.ceil(len(pcm) / (SAMPLE_RATE * 2)) + 30)
        model = (config or {}).get("dashscope_model") or ASR_MODEL
        phrase_id = (config or {}).get("dashscope_vocabulary_id") or (config or {}).get("dashscope_phrase_id")
        kwargs = {}
        if phrase_id:
            kwargs["phrase_id"] = phrase_id
        recognition = Recognition(
            model=model, format="wav", sample_rate=SAMPLE_RATE,
            callback=None, api_key=key,
            request_timeout=timeout,
        )
        result = recognition.call(str(audio), **kwargs)
        if result is None or getattr(result, "status_code", None) is None:
            raise MediaError("云端语音返回格式无效", code="invalid_cloud_output", status=502)
        if result.status_code != 200:
            raise _asr_error(result)
        return _asr_sentences(result)


def _ensure_wss_proxy_env(target_url: str | None = None) -> None:
    """Propagate an http:// HTTPS_PROXY to wss_proxy so aiohttp ws_connect honors it."""
    if os.environ.get("wss_proxy") or os.environ.get("WSS_PROXY"):
        return
    https_proxy = (os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or "").strip()
    if not https_proxy.lower().startswith("http://"):
        return
    host = urllib.parse.urlparse(target_url or "").hostname or "dashscope.aliyuncs.com"
    if urllib.request.proxy_bypass(host):
        return
    os.environ["wss_proxy"] = https_proxy


def transcribe_pcm(pcm: bytes, config: dict | None = None) -> tuple[str, list[dict]]:
    """Transcribe raw PCM bytes using Qwen-ASR, chunking long audio automatically."""
    key = api_key(config)
    if not key:
        raise MediaError("请配置DashScope Key后再转写录音", code="cloud_not_configured", status=503)
    try:
        import dashscope
        from dashscope.audio.asr import Recognition
    except ImportError as exc:
        raise MediaError("缺少DashScope SDK，请安装网页媒体依赖后重试", code="asr_not_ready", status=503) from exc
    if not pcm:
        raise MediaError("音频没有可解码内容", code="invalid_audio")
    _ensure_wss_proxy_env(getattr(dashscope, "base_websocket_api_url", None))
    try:
        chunks = split_pcm_chunks(pcm, chunk_seconds=50, min_chunk_seconds=20)
        texts: list[str] = []
        segments: list[dict] = []
        total_chars = 0
        offset_seconds = 0.0
        for chunk in chunks:
            chunk_text, chunk_segs = _transcribe_single_pcm_chunk(chunk, config, key, Recognition)
            if chunk_text:
                total_chars += len(chunk_text) + (1 if texts else 0)
                if total_chars > MAX_TRANSCRIPT_CHARS:
                    raise MediaError("识别文字超过 128K 字符，请拆分音频", code="recognition_too_large", status=413)
                texts.append(chunk_text)
            for seg in chunk_segs:
                shifted = dict(seg)
                if "start_seconds" in shifted:
                    shifted["start_seconds"] = shifted["start_seconds"] + offset_seconds
                if "end_seconds" in shifted:
                    shifted["end_seconds"] = shifted["end_seconds"] + offset_seconds
                segments.append(shifted)
            offset_seconds += len(chunk) / float(SAMPLE_RATE * 2)
    except MediaError:
        raise
    except Exception as exc:
        raise _asr_error(exc) from exc
    return "\n".join(texts).strip(), segments


def transcribe(filename: str, data: bytes, config: dict) -> dict:
    pcm = _audio_file_to_pcm(data, Path(filename).suffix)
    text, segments = transcribe_pcm(pcm, config)
    model = (config or {}).get("dashscope_model") or ASR_MODEL
    return {"text": text, "segments": segments, "processor": "cloud_asr", "model": model,
            "complete": True, "status": "transcribed_unreviewed"}
