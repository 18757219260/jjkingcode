from __future__ import annotations

import base64
import importlib.util
import io
import os
import shutil
import subprocess
import warnings
import wave
from pathlib import Path

from .models import AgriError

BASE_URL = "https://open.bigmodel.cn/api/paas/v4/"
ASR_MODEL = "glm-asr-2512"
VISION_MODEL = "glm-4v-flash"
MAX_AUDIO_SECONDS = 900
SEGMENT_SECONDS = 30
SAMPLE_RATE = 16_000
MAX_TEXT_CHARS = 32 * 1024
MAX_IMAGE_PIXELS = 20_000_000


def api_key(config: dict | None) -> str:
    return (config or {}).get("zhipu_api_key") or os.environ.get("ZHIPU_API_KEY", "")


def readiness(config: dict | None) -> dict:
    sdk = importlib.util.find_spec("openai") is not None
    key = bool(api_key(config))
    return {"configured": key, "sdk": sdk, "ffmpeg": bool(shutil.which("ffmpeg")),
            "vision": key and sdk and importlib.util.find_spec("PIL") is not None,
            "asr": key and sdk and bool(shutil.which("ffmpeg")), "connection": "unverified"}


def _client(config: dict):
    from openai import OpenAI

    key = api_key(config)
    if not key:
        raise AgriError("请在连接设置中配置智谱API Key", code="cloud_not_configured", status=503)
    return OpenAI(api_key=key, base_url=BASE_URL, timeout=60, max_retries=0)


def _cloud_error(exc: Exception) -> AgriError:
    name = type(exc).__name__
    if name in {"APITimeoutError", "ConnectTimeout", "ReadTimeout"}:
        return AgriError("云端识别连接超时；原附件已保留，不会自动重试", code="cloud_timeout", status=504)
    if name in {"AuthenticationError", "PermissionDeniedError"}:
        return AgriError("云端识别授权失败，请核对智谱Key和账户模型权限", code="cloud_auth_failed", status=503)
    if name == "RateLimitError":
        return AgriError("云端识别额度或频率受限；请稍后手动尝试", code="cloud_rate_limited", status=429)
    return AgriError("云端识别失败；原附件已保留，不会自动重试", code="cloud_unavailable", status=503)


def _audio_pcm(filename: str, data: bytes) -> bytes:
    if Path(filename).suffix.lower() == ".wav":
        try:
            with wave.open(io.BytesIO(data), "rb") as audio:
                if audio.getframerate() == SAMPLE_RATE and audio.getnchannels() == 1 and audio.getsampwidth() == 2:
                    frames = audio.getnframes()
                    if frames > SAMPLE_RATE * MAX_AUDIO_SECONDS:
                        raise AgriError("音频超过15分钟，请拆分文件", code="audio_too_long", status=413)
                    pcm = audio.readframes(frames)
                    if len(pcm) != frames * 2:
                        raise AgriError("WAV音频不完整", code="invalid_audio", status=422)
                    return pcm
        except (wave.Error, EOFError):
            pass
    executable = shutil.which("ffmpeg")
    if not executable:
        raise AgriError("缺少FFmpeg，无法转换此音频；可上传16kHz单声道PCM WAV或手工转写",
                        code="asr_not_ready", status=503)
    demuxers = {".wav": "wav", ".mp3": "mp3", ".webm": "matroska", ".ogg": "ogg",
                ".m4a": "mov", ".mp4": "mov"}
    demuxer = demuxers.get(Path(filename).suffix.lower())
    if not demuxer:
        raise AgriError("不支持此音频格式", code="invalid_audio", status=415)
    command = [executable, "-v", "error", "-nostdin", "-protocol_whitelist", "pipe",
               "-f", demuxer, "-i", "pipe:0", "-t", str(MAX_AUDIO_SECONDS + 1),
               "-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "pipe:1"]
    try:
        result = subprocess.run(command, input=data, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30)
    except subprocess.TimeoutExpired as exc:
        raise AgriError("音频转换超时，请拆分文件", code="audio_timeout", status=422) from exc
    if result.returncode or not result.stdout:
        raise AgriError("无法解码音频，请核对文件格式", code="invalid_audio", status=422)
    if len(result.stdout) > SAMPLE_RATE * 2 * MAX_AUDIO_SECONDS:
        raise AgriError("音频超过15分钟，请拆分文件", code="audio_too_long", status=413)
    return result.stdout


def _wav(pcm: bytes) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(SAMPLE_RATE)
        audio.writeframes(pcm)
    return output.getvalue()


def transcribe(filename: str, data: bytes, config: dict) -> dict:
    if not api_key(config):
        raise AgriError("云端语音未配置智谱Key", code="cloud_not_configured", status=503)
    pcm = _audio_pcm(filename, data)
    if not pcm:
        raise AgriError("音频没有可解码内容", code="invalid_audio", status=422)
    step = SAMPLE_RATE * 2 * SEGMENT_SECONDS
    segments = []
    text = ""
    try:
        with _client(config) as client:
            for offset in range(0, len(pcm), step):
                chunk = pcm[offset:offset + step]
                response = client.audio.transcriptions.create(model=ASR_MODEL,
                    file=("segment.wav", _wav(chunk), "audio/wav"))
                raw = response.text
                if not isinstance(raw, str):
                    raise AgriError("云端语音返回格式无效", code="invalid_cloud_output", status=502)
                raw = raw.strip()
                text += ("\n" if text and raw else "") + raw
                if len(text) > MAX_TEXT_CHARS:
                    raise AgriError("识别文字超过32K字符，请拆分音频", code="recognition_too_large", status=413)
                segments.append({"raw": raw, "start_seconds": offset / (SAMPLE_RATE * 2),
                                 "end_seconds": (offset + len(chunk)) / (SAMPLE_RATE * 2)})
    except Exception as exc:
        error = exc if isinstance(exc, AgriError) else _cloud_error(exc)
        if segments:
            error.details = {"partial_text": "\n".join(item["raw"] for item in segments),
                             "segments": segments, "failed_segment": len(segments) + 1,
                             "processor": "cloud_asr", "model": ASR_MODEL, "complete": False}
        raise error from (exc if error is not exc else None)
    if not text:
        raise AgriError("云端识别未返回文字，请手工整理", code="empty_recognition", status=422)
    return {"text": text, "segments": segments, "processor": "cloud_asr", "model": ASR_MODEL,
            "complete": True, "status": "transcribed_unreviewed"}


def _image_png(data: bytes) -> bytes:
    from PIL import Image

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.format not in {"PNG", "JPEG"} or image.width * image.height > MAX_IMAGE_PIXELS:
                    raise AgriError("图片格式不支持或超过2000万像素", code="invalid_image", status=422)
                image.load()
                normalized = image.convert("RGB")
                normalized.info.clear()
                normalized.thumbnail((4096, 4096))
                output = io.BytesIO()
                normalized.save(output, format="PNG")
        png = output.getvalue()
        if len(png) > 8 * 1024 * 1024:
            raise AgriError("转换后的图片超过8MB，请缩小图片", code="image_too_large", status=413)
        return png
    except AgriError:
        raise
    except Exception as exc:
        raise AgriError("图片损坏、格式不符或像素超限", code="invalid_image", status=422) from exc


def understand_image(data: bytes, config: dict) -> dict:
    from cheetahclaws.providers import messages_to_openai

    png = _image_png(data)
    instruction = ("只提取图片中直接可见的文字，保留原始数字、单位和换行；模糊处标记为不清楚。"
                   "若是田间照片，只描述可见现象并标记需农户核对，不推断日期、地块、品种、"
                   "施肥灌水量或确定病害诊断。仅返回待人工核对的文字，不调用工具。")
    messages = messages_to_openai([{"role": "user", "content": instruction,
                                    "images": [base64.b64encode(png).decode("ascii")]}])
    try:
        with _client(config) as client:
            response = client.chat.completions.create(model=VISION_MODEL, messages=messages,
                                                       max_tokens=2048, stream=False)
        choice = response.choices[0]
        if choice.message.tool_calls:
            raise AgriError("图片识别请求了工具，已拒绝", code="invalid_cloud_output", status=502)
        if choice.finish_reason == "length":
            raise AgriError("图片识别回复被截断，请分开上传图片", code="recognition_too_large", status=422)
        text = choice.message.content
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
            raise AgriError("图片识别未返回有效完整文字", code="invalid_cloud_output", status=502)
    except AgriError:
        raise
    except Exception as exc:
        raise _cloud_error(exc) from exc
    return {"text": text.strip(), "segments": [{"raw": text.strip()}], "processor": "cloud_vision",
            "model": VISION_MODEL, "complete": True, "status": "vision_unreviewed"}
