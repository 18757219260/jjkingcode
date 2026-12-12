"""Declarative capability-driven routing for uploaded audio attachments."""
from __future__ import annotations

from jjkingcode.core.audio_capabilities import audio_capability, audio_input_support
from jjkingcode.voice.asr_backends import (
    BACKENDS,
    LOCAL_BACKEND_ID,
    SPEECH_SETTING,
    SpeechBackend,
    active_backend,
)

_CLOUD_FILE_FALLBACK_ORDER = ("dashscope", "openai_asr", "gemini_live", "deepgram", "baidu_llm")


def _cloud_backend_has_explicit_auth(backend: SpeechBackend, cfg: dict) -> bool:
    stored = (cfg.get("_speech_credentials") or {}).get(backend.id)
    has_stored = isinstance(stored, dict) and any(bool(v) for v in stored.values())
    has_reuse = backend._reuse_allowed(cfg) and backend._llm_key_available(cfg)
    has_env = backend.id == "dashscope" and bool(cfg.get("dashscope_api_key") or "")
    return has_stored or has_reuse or has_env


def _resolve_file_asr_candidate(cfg: dict) -> tuple[SpeechBackend | None, dict | None]:
    """Select the highest-priority ready file ASR backend honoring user speech selection."""
    raw_setting = str(cfg.get(SPEECH_SETTING) or "").strip()
    if raw_setting == "none":
        return None, None

    selected_rec = active_backend(cfg, mode="recording")
    if selected_rec is not None:
        pub = selected_rec.public(cfg, mode="recording")
        if pub.get("ready"):
            return selected_rec, pub

    selected_live = active_backend(cfg, mode="live")
    if selected_live is not None and selected_live.cloud and not selected_live.supports_file:
        # Selected cloud engine only supports live WS; check other explicitly configured cloud file engines first.
        for candidate_id in _CLOUD_FILE_FALLBACK_ORDER:
            cand = BACKENDS.get(candidate_id)
            if cand is None or cand.transcribe is None:
                continue
            if not _cloud_backend_has_explicit_auth(cand, cfg):
                continue
            pub = cand.public(cfg, mode="recording")
            if pub.get("ready"):
                return cand, pub

    if selected_rec is None or selected_rec.id != LOCAL_BACKEND_ID:
        local_backend = BACKENDS[LOCAL_BACKEND_ID]
        local_pub = local_backend.public(cfg, mode="recording")
        if local_pub.get("ready"):
            return local_backend, local_pub

    return None, None


def resolve_file_audio_plan(config: dict | None, *, with_tools: bool = True) -> dict:
    """Resolve the 6-tier execution plan for audio attachments sent in chat.

    Tiers:
      1. ``audio_and_cloud_asr`` — Audio-capable main model + ready cloud file ASR.
      2. ``audio_and_local_asr`` — Audio-capable main model + ready local file ASR.
      3. ``direct_audio``        — Audio-capable main model only (no file ASR ready).
      4. ``cloud_asr_only``      — Text/non-audio main model + ready cloud file ASR.
      5. ``local_asr_only``      — Text/non-audio main model + ready local file ASR.
      6. ``unavailable``         — Neither main model audio input nor any file ASR is ready.
    """
    cfg = config or {}
    cap = audio_capability(cfg)
    main_supports = audio_input_support(cfg, with_tools=with_tools) is True
    asr_backend, asr_pub = _resolve_file_asr_candidate(cfg)

    cloud_ready = bool(asr_backend and asr_backend.cloud and asr_pub and asr_pub.get("ready"))
    local_ready = bool(asr_backend and not asr_backend.cloud and asr_pub and asr_pub.get("ready"))
    local_engine = (asr_pub or {}).get("file_engine") if local_ready else None

    if main_supports and cloud_ready:
        return {
            "tier": 1,
            "mode": "audio_and_cloud_asr",
            "asr_backend": asr_backend.id,
            "local_engine": None,
            "attach_audio": True,
            "audio_data_uri": cap.data_uri,
            "reason": "",
        }
    if main_supports and local_ready:
        return {
            "tier": 2,
            "mode": "audio_and_local_asr",
            "asr_backend": LOCAL_BACKEND_ID,
            "local_engine": local_engine,
            "attach_audio": True,
            "audio_data_uri": cap.data_uri,
            "reason": "",
        }
    if main_supports:
        return {
            "tier": 3,
            "mode": "direct_audio",
            "asr_backend": None,
            "local_engine": None,
            "attach_audio": True,
            "audio_data_uri": cap.data_uri,
            "reason": "",
        }
    if cloud_ready:
        return {
            "tier": 4,
            "mode": "cloud_asr_only",
            "asr_backend": asr_backend.id,
            "local_engine": None,
            "attach_audio": False,
            "audio_data_uri": False,
            "reason": "",
        }
    if local_ready:
        return {
            "tier": 5,
            "mode": "local_asr_only",
            "asr_backend": LOCAL_BACKEND_ID,
            "local_engine": local_engine,
            "attach_audio": False,
            "audio_data_uri": False,
            "reason": "",
        }

    local_reason = BACKENDS[LOCAL_BACKEND_ID].public(cfg, mode="recording").get("reason") or "本地离线语音识别未就绪"
    return {
        "tier": 6,
        "mode": "unavailable",
        "asr_backend": None,
        "local_engine": None,
        "attach_audio": False,
        "audio_data_uri": False,
        "reason": f"当前模型不支持原生音频输入，且无可用的文件转写后端（{local_reason}）。请在设置中配置云端语音引擎、安装 SenseVoice 本地模型，或切换为支持音频的多模态模型。",
    }
