"""Model capability lookup for direct multimodal audio attachments."""
from __future__ import annotations

from dataclasses import dataclass

from jjkingcode.core.providers import bare_model, detect_provider


@dataclass(frozen=True)
class AudioCapability:
    supported: bool | None
    source: str
    detail: str
    formats: tuple[str, ...] = ("mp3", "wav")
    data_uri: bool = False


_VALID_CUSTOM_AUDIO = {"unknown", "supported", "unsupported"}

# Declarative capability rules keyed by canonical provider ID.
# Each entry lists (prefixes, supported, data_uri, detail) checked in order.
AUDIO_INPUT: dict[str, list[tuple[tuple[str, ...], bool, bool, str]]] = {
    "gemini": [
        (("imagen-", "veo-", "embedding-", "text-embedding"), False, False, "非对话多模态模型不支持音频输入"),
        (("gemini-1.0",), False, False, "Gemini 1.0 不支持原生音频输入"),
        (("gemini-2.", "gemini-3", "gemini-4"), True, False, "Gemini 原生支持多模态音频输入"),
        (("gemini-1.5",), True, False, "Gemini 1.5 原生支持多模态音频输入"),
    ],
    "qwen": [
        (("qwen-omni", "qwen2.5-omni", "qwen3-omni", "qwen3.8-omni"), True, True, "Qwen-Omni 原生支持多模态音频输入"),
        (("qwen", "qwq", "qvq"), False, False, "当前千问文本/视觉模型不接收原生音频输入"),
    ],
    "openai": [
        (("gpt-6.3-astra", "gpt-4o-audio", "gpt-4o-mini-audio", "gpt-audio"), True, False, "OpenAI 多模态/Audio 模型支持原生音频输入"),
        (("gpt-", "o1", "o3", "o4", "chatgpt-"), False, False, "当前 OpenAI 模型未声明原生音频输入"),
    ],
    "openrouter": [
        (
            (
                "google/gemini-2.",
                "google/gemini-3",
                "google/gemini-4",
                "google/gemini-1.5",
                "openai/gpt-6.3-astra",
                "openai/gpt-4o-audio",
                "openai/gpt-4o-mini-audio",
                "openai/gpt-audio",
                "qwen/qwen-omni",
                "qwen/qwen2.5-omni",
                "qwen/qwen3-omni",
                "qwen/qwen3.8-omni",
            ),
            True,
            False,
            "OpenRouter 所选模型支持原生音频输入",
        ),
        (
            ("anthropic/", "deepseek/", "meta-llama/", "mistralai/", "x-ai/", "z-ai/", "moonshotai/", "minimax/"),
            False,
            False,
            "所选 OpenRouter 模型不支持原生音频输入",
        ),
    ],
    "deepseek": [(("",), False, False, "DeepSeek 模型仅接收文本转写结果")],
    "anthropic": [(("",), False, False, "Claude 模型不接收原生音频输入")],
    "zhipu": [(("",), False, False, "GLM 模型不接收原生音频输入")],
    "moonshot": [(("",), False, False, "Moonshot 模型不接收原生音频输入")],
    "kimi": [(("",), False, False, "Kimi 模型不接收原生音频输入")],
    "minimax": [(("",), False, False, "MiniMax 模型不接收原生音频输入")],
    "doubao": [(("",), False, False, "Doubao 文本对话接口不接收原生音频输入")],
    "nim": [(("",), False, False, "NVIDIA NIM 对话模型未启用音频附件直传")],
    "ollama": [(("",), False, False, "Ollama 本地对话接口不支持 input_audio")],
    "lmstudio": [(("",), False, False, "LM Studio 对话接口不支持 input_audio")],
    "bedrock": [(("",), False, False, "Bedrock 当前接入未启用原生音频附件")],
}


def normalize_custom_audio_declaration(value) -> str | None:
    if isinstance(value, bool):
        return "supported" if value else "unsupported"
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return normalized if normalized in _VALID_CUSTOM_AUDIO else None


def _openrouter_audio_override(config: dict | None, model: str) -> AudioCapability | None:
    if not isinstance(config, dict):
        return None
    raw_override = config.get("_openrouter_audio_supported")
    if isinstance(raw_override, bool):
        return AudioCapability(
            supported=raw_override,
            source="openrouter_api",
            detail="OpenRouter 模型元数据声明支持音频" if raw_override else "OpenRouter 模型元数据未声明支持音频",
        )
    return None


def audio_capability(config: dict | None) -> AudioCapability:
    """Resolve whether the configured chat model supports direct `input_audio` attachments."""
    cfg = config or {}
    model = str(cfg.get("model") or "").strip()
    if not model:
        return AudioCapability(None, "unconfigured", "未配置对话模型")

    provider = str(cfg.get("_provider_name") or "").strip().lower() or detect_provider(model)
    bare = bare_model(model).lower()

    if provider == "openrouter":
        api_override = _openrouter_audio_override(cfg, bare)
        if api_override is not None:
            return api_override

    decl = normalize_custom_audio_declaration(cfg.get("custom_audio_declaration"))
    if decl == "supported":
        data_uri = provider == "qwen" or "dashscope.aliyuncs.com" in str(cfg.get("api_base") or "").lower()
        return AudioCapability(True, "custom_declaration", "用户自定义端点声明支持原生音频输入", data_uri=data_uri)
    if decl == "unsupported":
        return AudioCapability(False, "custom_declaration", "用户声明当前端点不支持原生音频输入")

    if provider == "qwen" and "omni" in bare:
        return AudioCapability(True, "registry", "Qwen-Omni 原生支持多模态音频输入", data_uri=True)
    if provider == "openrouter" and bare.startswith("qwen/") and "omni" in bare:
        return AudioCapability(True, "registry", "OpenRouter 所选模型支持原生音频输入", data_uri=False)

    rules = AUDIO_INPUT.get(provider)
    if rules:
        for prefixes, supported, data_uri, detail in rules:
            if any(bare.startswith(prefix) for prefix in prefixes):
                return AudioCapability(supported, "registry", detail, data_uri=data_uri)

    return AudioCapability(None, "unlisted", f"模型 {model} 未明确声明原生音频输入支持")


def audio_input_support(config: dict | None, *, with_tools: bool = False) -> bool | None:
    """Return True/False/None for whether the active chat model accepts raw `input_audio`."""
    del with_tools
    return audio_capability(config).supported
