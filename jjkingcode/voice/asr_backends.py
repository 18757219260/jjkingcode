"""Server-owned multi-vendor speech adapters; credentials never auto-select cloud."""
from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import inspect
import os
from pathlib import Path
from typing import Callable

from jjkingcode.common.media import MediaError

from . import qwen_asr, stt, ws_adapters
from .keyterms import resolve_speech_keyterms
from .local_live import LOCAL_WHISPER_SLOT, LocalWhisperLiveWorker

SPEECH_SETTING = "speech_backend"
RECORDING_SETTING = "speech_recording_backend"
LIVE_SETTING = "speech_live_backend"
_LOCAL_SLOT = LOCAL_WHISPER_SLOT


@dataclass(frozen=True)
class CredentialField:
    name: str
    label: str
    secret: bool = True
    required: bool = True
    placeholder: str = ""
    default: str = ""


@dataclass(frozen=True)
class SpeechBackend:
    id: str
    label: str
    cloud: bool
    probe: Callable[[dict], dict]
    transcribe: Callable[[str, bytes, dict], dict] | None = None
    live_factory: Callable | None = None
    key: Callable[[dict], str] | None = None
    supports_live: bool = True
    supports_file: bool = False
    supports_partial: bool = False
    hotword_mode: str = "none"  # prompt | vocabulary | keywords | none
    hotword_limit: int = 50
    credential_fields: tuple[CredentialField, ...] = ()
    reuse_llm_provider: str | None = None
    verified: bool = False

    def _reuse_allowed(self, config: dict | None) -> bool:
        raw = (config or {}).get("speech_reuse_llm_keys")
        return isinstance(raw, (list, tuple, set)) and self.id in raw

    def _llm_key_available(self, config: dict | None) -> bool:
        cfg = config or {}
        if self.reuse_llm_provider == "qwen":
            return bool(isinstance(cfg.get("qwen_api_key"), str) and cfg.get("qwen_api_key"))
        if self.reuse_llm_provider == "openai":
            ok = cfg.get("openai_api_key") or os.environ.get("OPENAI_API_KEY", "")
            return bool(isinstance(ok, str) and ok)
        if self.reuse_llm_provider == "gemini":
            gk = cfg.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY", "")
            return bool(isinstance(gk, str) and gk)
        return False

    def resolve_credentials(self, config: dict | None) -> tuple[dict[str, str], bool]:
        """Resolve stored multi-field credentials and explicit opt-in LLM key fallback."""
        cfg = config or {}
        if not self.cloud:
            return {}, False
        stored_map = cfg.get("_speech_credentials")
        stored = stored_map.get(self.id, {}) if isinstance(stored_map, dict) else {}
        if not isinstance(stored, dict):
            stored = {}
        creds: dict[str, str] = {}
        for field in self.credential_fields:
            if field.default:
                creds[field.name] = field.default
            val = stored.get(field.name)
            if isinstance(val, str) and val:
                creds[field.name] = val

        reused = False
        reuse_allowed = self._reuse_allowed(cfg)
        if self.id == "dashscope" and not creds.get("api_key"):
            ds_key = qwen_asr.api_key(cfg)
            if ds_key:
                creds["api_key"] = ds_key
            elif reuse_allowed:
                qwen_key = cfg.get("qwen_api_key") or ""
                if isinstance(qwen_key, str) and qwen_key:
                    creds["api_key"] = qwen_key
                    reused = True
        elif self.id == "openai_asr" and not creds.get("api_key") and reuse_allowed:
            ok = cfg.get("openai_api_key") or os.environ.get("OPENAI_API_KEY", "")
            if isinstance(ok, str) and ok:
                creds["api_key"] = ok
                reused = True
        elif self.id == "gemini_live" and not creds.get("api_key") and reuse_allowed:
            gk = cfg.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY", "")
            if isinstance(gk, str) and gk:
                creds["api_key"] = gk
                reused = True
        return creds, reused

    def target_info(self, config: dict | None) -> tuple[str, str]:
        """Return safe display endpoint and target fingerprint without any secrets."""
        if not self.cloud:
            return "local", ""
        creds, _ = self.resolve_credentials(config)
        if self.id == "dashscope":
            ws = creds.get("workspace_id", "").strip()
            host = f"{ws}.cn-beijing.maas.aliyuncs.com" if ws else "dashscope.aliyuncs.com"
            model = creds.get("model") or "qwen-audio-3.1-asr-flash-streaming"
            endpoint = f"{host} · {model}"
            vid = creds.get("vocabulary_id", "").strip()
            if vid:
                endpoint += f" · vid:{vid}"
        elif self.id == "volcengine":
            res = creds.get("resource_id") or "volc.bigasr.sauc.duration"
            endpoint = f"openspeech.bytedance.com/api/v3/sauc/bigmodel_async · {res}"
        elif self.id == "iflytek_rtasr":
            endpoint = "rtasr.xfyun.cn/v1/ws"
        elif self.id == "iflytek_llm":
            endpoint = "office-api-ast-dx.iflyaisol.com/ast/communicate/v1"
        elif self.id == "baidu_llm":
            endpoint = "aip.baidubce.com/ws/2.0/speech/publiccloudspeech/v1/asr · qianfan-asr-v1"
        elif self.id == "deepgram":
            model = creds.get("model") or "nova-3"
            lang = creds.get("language") or "multi"
            endpoint = f"api.deepgram.com/v1/listen · {model} · {lang}"
        elif self.id == "openai_asr":
            lm = creds.get("live_model") or "gpt-live-transcribe"
            fm = creds.get("file_model") or "gpt-transcribe"
            endpoint = f"api.openai.com/v1/realtime · {lm} / {fm}"
        elif self.id == "gemini_live":
            model = creds.get("model") or "models/gemini-3.5-transcribe-live"
            endpoint = f"generativelanguage.googleapis.com · {model}"
        else:
            endpoint = self.id
        return endpoint, f"{self.id}|{endpoint}"

    def public(self, config: dict) -> dict:
        status = self.probe(config)
        creds, reused = self.resolve_credentials(config)
        reuse_enabled = self._reuse_allowed(config)
        endpoint_display, fingerprint = self.target_info(config)
        consent_granted = (not self.cloud) or (
            bool(fingerprint) and (config or {}).get("speech_cloud_consent_target") == fingerprint
        )
        fields_view = [
            {
                "name": field.name,
                "label": field.label,
                "secret": field.secret,
                "required": field.required,
                "placeholder": field.placeholder,
                "default": field.default,
                "configured": bool(creds.get(field.name)),
            }
            for field in self.credential_fields
        ]
        return {
            "id": self.id,
            "label": self.label,
            "cloud": self.cloud,
            "configured": bool(status.get("configured")),
            "reused_llm_key": reused,
            "reuse_llm_enabled": reuse_enabled,
            "llm_key_available": self._llm_key_available(config),
            "sdk_available": bool(status.get("sdk")),
            "ready": bool(status.get("available")),
            "supports_live": self.supports_live,
            "supports_file": self.supports_file,
            "supports_partial": self.supports_partial,
            "hotword_mode": self.hotword_mode,
            "hotword_limit": self.hotword_limit,
            "credential_fields": fields_view,
            "reuse_llm_provider": self.reuse_llm_provider,
            "target_endpoint": endpoint_display,
            "target_fingerprint": fingerprint,
            "cloud_consent_granted": consent_granted,
            "verified": self.verified,
            "connection_verified": False,
        }


def _has_websockets() -> bool:
    return importlib.util.find_spec("websockets") is not None


def _has_httpx() -> bool:
    return importlib.util.find_spec("httpx") is not None


def _local_probe(_config: dict) -> dict:
    sdk = any(importlib.util.find_spec(name) is not None for name in ("faster_whisper", "whisper"))
    # Dependency detection is not a guarantee that model weights are cached.
    return {"configured": True, "sdk": sdk, "available": sdk}


def _local_transcribe(filename: str, data: bytes, config: dict) -> dict:
    if not _LOCAL_SLOT.acquire(blocking=False):
        raise MediaError("本地转写正忙，请稍后重试。", code="speech_busy", status=409)
    try:
        pcm = stt._audio_file_to_pcm(data, Path(filename).suffix)
        keyterms = resolve_speech_keyterms(config, cloud=False, limit=40)
        try:
            params = inspect.signature(stt.transcribe).parameters
            if "keyterms" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                text = stt.transcribe(pcm, keyterms=keyterms, local_files_only=True, config=config).strip()
            else:
                text = stt.transcribe(pcm, local_files_only=True, config=config).strip()
        except Exception as exc:
            raise MediaError(
                "本地 Whisper 未就绪或转写失败；请检查已安装的依赖与本地模型缓存。原录音已保留。",
                code="asr_not_ready",
                status=503,
            ) from exc
        if not text:
            raise MediaError("录音没有可转写的文字。", code="empty_recognition", status=400)
        if len(text) > qwen_asr.MAX_TEXT_CHARS:
            raise MediaError("转写文字超过上限，请拆分录音。", code="recognition_too_large", status=413)
        return {
            "text": text,
            "segments": [{"raw": text}],
            "processor": "local_asr",
            "complete": True,
            "status": "transcribed_unreviewed",
        }
    finally:
        _LOCAL_SLOT.release()


def _ws_probe(backend_id: str, config: dict) -> dict:
    backend = BACKENDS[backend_id]
    creds, _ = backend.resolve_credentials(config)
    configured = all(bool(creds.get(f.name)) for f in backend.credential_fields if f.required)
    sdk = _has_websockets()
    return {"configured": configured, "sdk": sdk, "available": configured and sdk}


def _dashscope_probe(config: dict) -> dict:
    r = qwen_asr.readiness(config)
    creds, _ = BACKENDS["dashscope"].resolve_credentials(config)
    configured = bool(r.get("configured") or creds.get("api_key"))
    sdk = bool(r.get("sdk") or _has_websockets())
    return {"configured": configured, "sdk": sdk, "available": configured and sdk}


def _dashscope_file(filename: str, data: bytes, config: dict) -> dict:
    creds, _ = BACKENDS["dashscope"].resolve_credentials(config)
    scoped = dict(config or {})
    if creds.get("api_key"):
        scoped["dashscope_api_key"] = creds["api_key"]
    return qwen_asr.transcribe(filename, data, scoped)


def _baidu_probe(config: dict) -> dict:
    creds, _ = BACKENDS["baidu_llm"].resolve_credentials(config)
    configured = bool(creds.get("api_key") or (creds.get("client_id") and creds.get("client_secret")))
    sdk = _has_websockets() and _has_httpx()
    return {"configured": configured, "sdk": sdk, "available": configured and sdk}


def _baidu_file(filename: str, data: bytes, config: dict) -> dict:
    creds, _ = BACKENDS["baidu_llm"].resolve_credentials(config)
    return ws_adapters.transcribe_baidu_file(filename, data, config, creds)


def _deepgram_file(filename: str, data: bytes, config: dict) -> dict:
    creds, _ = BACKENDS["deepgram"].resolve_credentials(config)
    terms = resolve_speech_keyterms(config, cloud=True, limit=100)
    return ws_adapters.transcribe_deepgram_file(filename, data, config, creds, terms)


def _openai_file(filename: str, data: bytes, config: dict) -> dict:
    creds, _ = BACKENDS["openai_asr"].resolve_credentials(config)
    terms = resolve_speech_keyterms(config, cloud=True, limit=100)
    return ws_adapters.transcribe_openai_file(filename, data, config, creds, terms)


BACKENDS: dict[str, SpeechBackend] = {
    "whisper_local": SpeechBackend(
        id="whisper_local",
        label="本地 Whisper（离线默认）",
        cloud=False,
        probe=_local_probe,
        transcribe=_local_transcribe,
        live_factory=LocalWhisperLiveWorker,
        supports_live=True,
        supports_file=True,
        supports_partial=True,
        hotword_mode="prompt",
        hotword_limit=40,
    ),
    "dashscope": SpeechBackend(
        id="dashscope",
        label="阿里云 DashScope",
        cloud=True,
        probe=_dashscope_probe,
        transcribe=_dashscope_file,
        live_factory=lambda: ws_adapters.CloudWebSocketWorker("dashscope"),
        key=lambda cfg: BACKENDS["dashscope"].resolve_credentials(cfg)[0].get("api_key", ""),
        supports_live=True,
        supports_file=True,
        supports_partial=True,
        hotword_mode="vocabulary",
        hotword_limit=50,
        reuse_llm_provider="qwen",
        credential_fields=(
            CredentialField("api_key", "DashScope API Key", secret=True, required=True, placeholder="sk-..."),
            CredentialField("workspace_id", "Workspace ID（可选）", secret=False, required=False, placeholder="新百炼端点可选"),
            CredentialField("model", "实时模型 ID", secret=False, required=False, default="qwen-audio-3.1-asr-flash-streaming"),
            CredentialField("vocabulary_id", "预建热词表 ID（可选）", secret=False, required=False),
        ),
    ),
    "volcengine": SpeechBackend(
        id="volcengine",
        label="火山引擎 / 豆包语音 v3",
        cloud=True,
        probe=lambda cfg: _ws_probe("volcengine", cfg),
        live_factory=lambda: ws_adapters.CloudWebSocketWorker("volcengine"),
        key=lambda cfg: BACKENDS["volcengine"].resolve_credentials(cfg)[0].get("access_key", ""),
        supports_live=True,
        supports_file=False,
        supports_partial=True,
        hotword_mode="vocabulary",
        hotword_limit=40,
        credential_fields=(
            CredentialField("app_id", "App Key (X-Api-App-Key)", secret=False, required=True),
            CredentialField("access_key", "Access Key (X-Api-Access-Key)", secret=True, required=True),
            CredentialField("resource_id", "Resource ID", secret=False, required=False, default="volc.bigasr.sauc.duration"),
        ),
    ),
    "iflytek_rtasr": SpeechBackend(
        id="iflytek_rtasr",
        label="科大讯飞（标准实时转写）",
        cloud=True,
        probe=lambda cfg: _ws_probe("iflytek_rtasr", cfg),
        live_factory=lambda: ws_adapters.CloudWebSocketWorker("iflytek_rtasr"),
        key=lambda cfg: BACKENDS["iflytek_rtasr"].resolve_credentials(cfg)[0].get("api_key", ""),
        supports_live=True,
        supports_file=False,
        supports_partial=True,
        hotword_mode="none",
        hotword_limit=0,
        credential_fields=(
            CredentialField("app_id", "AppID", secret=False, required=True),
            CredentialField("api_key", "APIKey", secret=True, required=True),
        ),
    ),
    "iflytek_llm": SpeechBackend(
        id="iflytek_llm",
        label="科大讯飞（大模型实时转写）",
        cloud=True,
        probe=lambda cfg: _ws_probe("iflytek_llm", cfg),
        live_factory=lambda: ws_adapters.CloudWebSocketWorker("iflytek_llm"),
        key=lambda cfg: BACKENDS["iflytek_llm"].resolve_credentials(cfg)[0].get("access_key_secret", ""),
        supports_live=True,
        supports_file=False,
        supports_partial=True,
        hotword_mode="none",
        hotword_limit=0,
        credential_fields=(
            CredentialField("app_id", "AppID", secret=False, required=True),
            CredentialField("access_key_id", "AccessKeyId (APIKey)", secret=False, required=True),
            CredentialField("access_key_secret", "AccessKeySecret", secret=True, required=True),
        ),
    ),
    "baidu_llm": SpeechBackend(
        id="baidu_llm",
        label="百度千帆语音识别",
        cloud=True,
        probe=_baidu_probe,
        transcribe=_baidu_file,
        live_factory=lambda: ws_adapters.CloudWebSocketWorker("baidu_llm"),
        key=lambda cfg: (
            BACKENDS["baidu_llm"].resolve_credentials(cfg)[0].get("api_key")
            or BACKENDS["baidu_llm"].resolve_credentials(cfg)[0].get("client_secret", "")
        ),
        supports_live=True,
        supports_file=True,
        supports_partial=True,
        hotword_mode="none",
        hotword_limit=0,
        credential_fields=(
            CredentialField("api_key", "Bearer API Key（与 OAuth 二选一）", secret=True, required=False),
            CredentialField("client_id", "OAuth API Key (client_id)", secret=False, required=False),
            CredentialField("client_secret", "OAuth Secret Key (client_secret)", secret=True, required=False),
        ),
    ),
    "deepgram": SpeechBackend(
        id="deepgram",
        label="Deepgram (Nova-3 / Flux)",
        cloud=True,
        probe=lambda cfg: _ws_probe("deepgram", cfg),
        transcribe=_deepgram_file,
        live_factory=lambda: ws_adapters.CloudWebSocketWorker("deepgram"),
        key=lambda cfg: BACKENDS["deepgram"].resolve_credentials(cfg)[0].get("api_key", ""),
        supports_live=True,
        supports_file=True,
        supports_partial=True,
        hotword_mode="keywords",
        hotword_limit=100,
        credential_fields=(
            CredentialField("api_key", "Deepgram API Key", secret=True, required=True),
            CredentialField("model", "模型", secret=False, required=False, default="nova-3"),
            CredentialField("language", "语言", secret=False, required=False, default="multi"),
        ),
    ),
    "openai_asr": SpeechBackend(
        id="openai_asr",
        label="OpenAI Speech / Realtime",
        cloud=True,
        probe=lambda cfg: _ws_probe("openai_asr", cfg),
        transcribe=_openai_file,
        live_factory=lambda: ws_adapters.CloudWebSocketWorker("openai_asr"),
        key=lambda cfg: BACKENDS["openai_asr"].resolve_credentials(cfg)[0].get("api_key", ""),
        supports_live=True,
        supports_file=True,
        supports_partial=True,
        hotword_mode="keywords",
        hotword_limit=100,
        reuse_llm_provider="openai",
        credential_fields=(
            CredentialField("api_key", "OpenAI API Key", secret=True, required=True),
            CredentialField("live_model", "实时模型", secret=False, required=False, default="gpt-live-transcribe"),
            CredentialField("file_model", "文件模型", secret=False, required=False, default="gpt-transcribe"),
        ),
    ),
    "gemini_live": SpeechBackend(
        id="gemini_live",
        label="Google Gemini Live",
        cloud=True,
        probe=lambda cfg: _ws_probe("gemini_live", cfg),
        live_factory=lambda: ws_adapters.CloudWebSocketWorker("gemini_live"),
        key=lambda cfg: BACKENDS["gemini_live"].resolve_credentials(cfg)[0].get("api_key", ""),
        supports_live=True,
        supports_file=False,
        supports_partial=True,
        hotword_mode="vocabulary",
        hotword_limit=100,
        reuse_llm_provider="gemini",
        credential_fields=(
            CredentialField("api_key", "Gemini API Key", secret=True, required=True),
            CredentialField("model", "Live 模型", secret=False, required=False, default="models/gemini-3.5-transcribe-live"),
        ),
    ),
}


def choices(setting: str) -> tuple[SpeechBackend, ...]:
    if setting == SPEECH_SETTING:
        return tuple(BACKENDS.values())
    if setting == RECORDING_SETTING:
        return tuple(item for item in BACKENDS.values() if item.transcribe is not None)
    if setting == LIVE_SETTING:
        return tuple(item for item in BACKENDS.values() if item.live_factory is not None)
    raise ValueError("Invalid speech setting")


def active_backend(config: dict | None, *, mode: str = "live") -> SpeechBackend | None:
    """Resolve the active speech backend; unset defaults to whisper_local, never cloud."""
    cfg = config or {}
    raw = cfg.get(SPEECH_SETTING)
    if raw is None or raw == "":
        legacy_key = LIVE_SETTING if mode == "live" else RECORDING_SETTING
        raw = cfg.get(legacy_key)
        if raw is None or raw == "":
            other_key = RECORDING_SETTING if mode == "live" else LIVE_SETTING
            raw = cfg.get(other_key)
    if raw == "none":
        return None
    if raw is None or raw == "":
        backend = BACKENDS["whisper_local"]
    else:
        backend = BACKENDS.get(raw)
        if backend is None:
            return None
    if mode == "live" and backend.live_factory is None:
        return None
    if mode == "recording" and backend.transcribe is None:
        return None
    return backend


def selected(config: dict, setting: str) -> SpeechBackend | None:
    if setting == SPEECH_SETTING:
        return active_backend(config, mode="live")
    if setting == LIVE_SETTING:
        return active_backend(config, mode="live")
    if setting == RECORDING_SETTING:
        return active_backend(config, mode="recording")
    raise ValueError("Invalid speech setting")


def validate_updates(updates: dict) -> None:
    if SPEECH_SETTING in updates:
        val = updates[SPEECH_SETTING]
        if not isinstance(val, str) or (val not in ("", "none") and val not in BACKENDS):
            raise ValueError("请选择有效的语音引擎，留空使用本地 Whisper，或设为 none 关闭。")
    for setting in (RECORDING_SETTING, LIVE_SETTING):
        if setting in updates:
            val = updates[setting]
            if not isinstance(val, str) or (
                val not in ("", "none") and not any(item.id == val for item in choices(setting))
            ):
                raise ValueError("请选择该语音模式支持的后端，留空可关闭。")


def mode_view(config: dict, setting: str) -> dict:
    active = selected(config, setting)
    return {
        "selected": active.id if active else None,
        "backends": [item.public(config) for item in choices(setting)],
    }
