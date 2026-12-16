"""Reviewed image-input capability catalog. Offline lookup; never probes models.

Populate IMAGE_INPUT with verified rows only: key = (provider, endpoint,
upstream model ID including any routing suffix). Use an endpoint without a
trailing slash, query or credentials. `with_tools` must be verified separately
from plain image input; an unverified value is None. Record the source URL
and verification date in each row. An omitted row means unknown.

Adapter gaps & unverified channels (do not mark supported via table entries):
- litellm (type="litellm"): no fixed endpoint and adapter not wired into
  image_input_support(); returns None.
- minimax (https://api.minimaxi.chat/v1): legacy host not verified in current
  MiniMax docs; only https://api.minimax.cn/v1 and https://api.minimax.io/v1 are
  verified for MiniMax-M4 / MiniMax-M3.1-Flash.
- requesty / runcrate / lmstudio / custom: dynamic or user-defined catalogs;
  stay omitted from static rows and resolve only via cached gateway metadata or
  explicit user `custom_image_input=True`.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from jjkingcode.core.providers import DEFAULT_OLLAMA_BASE_URL


@dataclass(frozen=True)
class ImageCapability:
    image_input: bool | None
    with_tools: bool | None
    source: str
    checked_on: str


def _rows(
    provider: str,
    endpoint: str,
    specs: list[tuple[str, bool | None, bool | None, str, str]],
) -> dict[tuple[str, str, str], ImageCapability]:
    return {
        (provider, endpoint, model_id): ImageCapability(image_input, with_tools, source, checked_on)
        for model_id, image_input, with_tools, source, checked_on in specs
    }


IMAGE_INPUT: dict[tuple[str, str, str], ImageCapability] = {
    **_rows("openai", "https://api.openai.com/v1", [
        ("gpt-6.3-astra", True, None, "https://developers.openai.com/api/docs/models", "2026-12-16"),
        ("gpt-6.2-sol", True, False, "https://developers.openai.com/api/docs/models/gpt-6.2-sol", "2026-12-16"),
        ("gpt-6.1-terra", True, False, "https://developers.openai.com/api/docs/models/gpt-6.1-terra", "2026-12-16"),
        # GPT-6 Luna allows Chat Completions function calling only with reasoning_effort="none" (not forced here).
        ("gpt-6-luna", True, None, "https://developers.openai.com/api/docs/models/gpt-6-luna", "2026-12-16"),
    ]),
    **_rows("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", [
        # Gemini OpenAI-compat documents image_url and tools on chat.completions.create (beta);
        # model pages confirm Image input + Function calling.
        ("gemini-4-carbon", True, True, "https://aistudio.google.com/docs/models/gemini-4-carbon.md", "2026-12-16"),
        ("gemini-4-hydrogen", True, True, "https://aistudio.google.com/docs/openai", "2026-12-16"),
        ("gemini-4-neon", True, True, "https://aistudio.google.com/docs/models/gemini-4-neon.md", "2026-12-16"),
        ("gemini-3.8-flash", True, True, "https://aistudio.google.com/docs/models/gemini-3.8-flash.md", "2026-12-16"),
        ("gemini-3.5-flash-lite", True, True, "https://aistudio.google.com/docs/models/gemini-3.5-flash-lite.md", "2026-12-16"),
    ]),
    **_rows("zhipu", "https://open.bigmodel.cn/api/paas/v4", [
        ("glm-5.4", True, True, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-12-16"),
        ("glm-5.3-flash", True, True, "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5.3-flash", "2026-12-16"),
        ("glm-5.3-flashx", True, True, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-12-16"),
        ("glm-5v-turbo", True, True, "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5v-turbo", "2026-12-16"),
    ]),
    **_rows("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", [
        ("qwen4-max", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-12-16"),
        ("qwen4-35b-a3b", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-12-16"),
        ("qwen3.8-flash", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-12-16"),
        ("qwen3.8-omni-flash", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-12-16"),
    ]),
    **_rows("deepseek", "https://api.deepseek.com/v1", [
        ("deepseek-flash", True, True, "https://api-docs.deepseek.com/guides/vision", "2026-12-16"),
        ("deepseek-v4-pro", False, False, "https://api-docs.deepseek.com/", "2026-12-16"),
    ]),
    **_rows("kimi", "https://api.moonshot.cn/v1", [
        ("kimi-k3.1-pro", True, True, "https://platform.kimi.com/docs/guide/use-kimi-vision-model", "2026-12-16"),
        ("kimi-k3.1-pro-highspeed", True, True, "https://platform.kimi.com/docs/models", "2026-12-16"),
    ]),
    **_rows("openrouter", "https://openrouter.ai/api/v1", [
        # Verified directly against https://openrouter.ai/api/v1/models (input_modalities + supported_parameters).
        ("deepseek/deepseek-v4.1-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("anthropic/claude-fable-5.2", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("anthropic/claude-opus-5.5", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("anthropic/claude-sonnet-5.5", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("anthropic/claude-haiku-5.5", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("openai/gpt-6.3-astra", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("openai/gpt-6.2-sol", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("openai/gpt-6.1-terra", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("openai/gpt-6-luna", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("google/gemini-4-carbon", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("google/gemini-4-neon", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("google/gemini-4-hydrogen", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("google/gemini-3.8-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("google/gemini-3.5-flash-lite", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("qwen/qwen4-max", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("qwen/qwen4-35b-a3b", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("qwen/qwen3.8-omni-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("qwen/qwen3.8-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("moonshotai/kimi-k3.1-pro", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("minimax/minimax-m4", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("minimax/minimax-m3.1-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("z-ai/glm-5.4", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("z-ai/glm-5.3-flashx", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("z-ai/glm-5.3-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("x-ai/grok-4.7", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("meta-llama/llama-4-maverick", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("meta-llama/llama-4-scout", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        ("mistralai/mistral-large-4-0", True, True, "https://openrouter.ai/api/v1/models", "2026-12-16"),
        # Confirmed text-only on OpenRouter.
        ("deepseek/deepseek-v4-pro", False, False, "https://openrouter.ai/api/v1/models", "2026-12-16"),
    ]),
    **_rows("ollama", DEFAULT_OLLAMA_BASE_URL, [
        ("qwen4", True, True, "https://ollama.com/library/qwen4", "2026-12-16"),
        ("qwen4:latest", True, True, "https://ollama.com/library/qwen4/tags", "2026-12-16"),
        ("qwen4:35b-a3b", True, True, "https://ollama.com/library/qwen4/tags", "2026-12-16"),
        ("gemma4", True, True, "https://ollama.com/library/gemma4", "2026-12-16"),
        ("gemma4:latest", True, True, "https://ollama.com/library/gemma4/tags", "2026-12-16"),
        ("gemma4:e4b", True, True, "https://ollama.com/library/gemma4/tags", "2026-12-16"),
        ("gemma4:e2b", True, True, "https://ollama.com/library/gemma4/tags", "2026-12-16"),
        ("gemma4:12b", True, True, "https://ollama.com/library/gemma4/tags", "2026-12-16"),
        ("gemma4:26b", True, True, "https://ollama.com/library/gemma4/tags", "2026-12-16"),
        ("gemma4:31b", True, True, "https://ollama.com/library/gemma4/tags", "2026-12-16"),
    ]),
    **_rows("anthropic", "https://api.anthropic.com", [
        ("claude-fable-5-2", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-12-16"),
        ("claude-opus-5-5", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-12-16"),
        ("claude-sonnet-5-5", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-12-16"),
        ("claude-haiku-5-5", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-12-16"),
    ]),
    **_rows("minimax", "https://api.minimax.cn/v1", [
        ("MiniMax-M4", True, True, "https://platform.minimax.cn/docs/api-reference/text-chat-openai", "2026-12-16"),
        ("MiniMax-M3.1-Flash", True, True, "https://platform.minimax.cn/docs/api-reference/text-chat-openai", "2026-12-16"),
    ]),
    **_rows("minimax", "https://api.minimax.io/v1", [
        ("MiniMax-M4", True, True, "https://platform.minimax.io/docs/api-reference/text-chat-openai", "2026-12-16"),
        ("MiniMax-M3.1-Flash", True, True, "https://platform.minimax.io/docs/api-reference/text-chat-openai", "2026-12-16"),
    ]),
    **_rows("nim", "https://integrate.api.nvidia.com/v1", [
        ("nvidia/nemotron-3.5-super-vl-120b-a12b", True, None, "https://ollama.com/library/nemotron-3.5-super", "2026-12-16"),
        ("google/gemma-3-12b-it", True, False, "https://ollama.com/library/gemma3", "2026-12-16"),
    ]),
}


def normalize_custom_vision_declaration(value: object) -> dict | None:
    """Validate and normalize a route-bound custom/lmstudio vision declaration."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("custom_vision_declaration must be an object or null")
    if not value:
        return None
    allowed = {"provider", "endpoint", "model", "image_input", "with_tools"}
    extra = set(value) - allowed
    if extra:
        raise ValueError(f"Unsupported custom_vision_declaration fields: {', '.join(sorted(extra))}")
    provider = value.get("provider")
    if provider not in {"custom", "lmstudio"}:
        raise ValueError("custom_vision_declaration provider must be 'custom' or 'lmstudio'")
    endpoint = value.get("endpoint")
    if not isinstance(endpoint, str) or not 1 <= len(endpoint) <= 512:
        raise ValueError("custom_vision_declaration endpoint must be a non-empty HTTP/HTTPS URL")
    try:
        parsed = urlsplit(endpoint.strip().rstrip("/"))
    except ValueError as exc:
        raise ValueError("Invalid custom_vision_declaration endpoint URL") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("custom_vision_declaration endpoint must be a clean HTTP/HTTPS URL")
    norm_endpoint = endpoint.strip().rstrip("/")
    model = value.get("model")
    if (
        not isinstance(model, str)
        or not model.strip()
        or len(model) > 512
        or any(ord(c) < 32 or ord(c) == 127 for c in model)
    ):
        raise ValueError("custom_vision_declaration model must be a non-empty model ID")
    norm_model = model.strip()
    prefix = f"{provider}/"
    if norm_model.startswith(prefix):
        norm_model = norm_model[len(prefix) :].strip()
    if not norm_model:
        raise ValueError("custom_vision_declaration model must include an upstream model ID")
    image_input = value.get("image_input")
    if type(image_input) is not bool:
        raise ValueError("custom_vision_declaration image_input must be a boolean")
    with_tools = value.get("with_tools", False)
    if type(with_tools) is not bool:
        raise ValueError("custom_vision_declaration with_tools must be a boolean")
    if with_tools and not image_input:
        raise ValueError("custom_vision_declaration cannot enable with_tools without image_input")
    return {
        "provider": provider,
        "endpoint": norm_endpoint,
        "model": norm_model,
        "image_input": image_input,
        "with_tools": with_tools,
    }


def is_explicit_image_model(value: object) -> bool:
    """Backup vision must select a provider and upstream ID, never infer one."""
    from jjkingcode.core.providers import PROVIDERS

    if not isinstance(value, str) or not 1 <= len(value) <= 512 or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value
    ):
        return False
    provider, separator, model_id = value.partition('/')
    return bool(separator and provider in PROVIDERS and model_id and not model_id.startswith('/'))


def image_input_support(config: dict, *, with_tools: bool = False) -> bool | None:
    """Return True, False, or None (unknown) for the effective request route."""
    from jjkingcode.core import gateway_models
    from jjkingcode.core.providers import PROVIDERS, bare_model, detect_provider, get_api_key, provider_endpoint

    model = config.get("model")
    if not isinstance(model, str) or not model:
        return None
    provider = detect_provider(model)
    adapter = PROVIDERS.get(provider, {}).get("type")
    if adapter not in {"anthropic", "openai", "ollama"}:
        return None
    endpoint = provider_endpoint(provider, config).rstrip("/")
    try:
        parsed = urlsplit(endpoint)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment):
            return None
    except ValueError:
        return None
    bare = bare_model(model)
    entry = IMAGE_INPUT.get((provider, endpoint, bare))
    if entry is not None:
        if entry.image_input is not True or not with_tools:
            return entry.image_input
        return entry.with_tools
    if provider in {"requesty", "runcrate"}:
        api_key = get_api_key(provider, config)
        cached = gateway_models.cached_image_capability(provider, api_key, bare) if api_key else None
        if cached is not None:
            img, wt = cached
            if img is not True or not with_tools:
                return img
            return wt
    if provider in {"custom", "lmstudio"}:
        decl = config.get("custom_vision_declaration")
        if (
            isinstance(decl, dict)
            and decl.get("provider") == provider
            and isinstance(decl.get("endpoint"), str)
            and decl["endpoint"].rstrip("/") == endpoint
            and decl.get("model") == bare
        ):
            img = decl.get("image_input")
            if isinstance(img, bool):
                if img is not True or not with_tools:
                    return img
                wt = decl.get("with_tools")
                return wt if isinstance(wt, bool) else False
        # Clean HTTP/HTTPS custom/LM Studio endpoints default to image+tools unless explicitly overridden.
        return True
    return None
