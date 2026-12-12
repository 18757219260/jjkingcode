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
  verified for MiniMax-M3.1-Flash / MiniMax-M3.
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
        # Chat Completions + Vision + Function calling verified on model & migration guides.
        ("gpt-4o", True, True, "https://developers.openai.com/api/docs/models/gpt-4o", "2026-11-19"),
        ("gpt-4o-mini", True, True, "https://developers.openai.com/api/docs/models/gpt-4o-mini", "2026-11-19"),
        ("gpt-4.1", True, True, "https://developers.openai.com/api/docs/models/gpt-4.1", "2026-11-19"),
        ("gpt-4.1-mini", True, True, "https://developers.openai.com/api/docs/models/gpt-4.1-mini", "2026-11-19"),
        ("gpt-5", True, True, "https://developers.openai.com/api/docs/models/gpt-5", "2026-11-19"),
        ("gpt-5-mini", True, True, "https://developers.openai.com/api/docs/models/gpt-5-mini", "2026-11-19"),
        ("o3", True, True, "https://developers.openai.com/api/docs/models/o3", "2026-11-19"),
        # GPT-6.2 / GPT-6 Astra/Sol/Terra support Chat Completions image_url, but tool calling requires Responses API.
        ("gpt-6.2-astra", True, False, "https://developers.openai.com/api/docs/models/gpt-6.2-astra", "2026-11-19"),
        ("gpt-6.2-sol", True, False, "https://developers.openai.com/api/docs/models/gpt-6.2-sol", "2026-11-19"),
        ("gpt-6-astra", True, False, "https://developers.openai.com/api/docs/guides/latest-model?model=gpt-6-astra", "2026-11-19"),
        ("gpt-6.1-sol", True, False, "https://developers.openai.com/api/docs/models/gpt-6.1-sol", "2026-11-19"),
        ("gpt-6.1-terra", True, False, "https://developers.openai.com/api/docs/models/gpt-6.1-terra", "2026-11-19"),
        # GPT-6 Luna allows Chat Completions function calling only with reasoning_effort="none" (not forced here).
        ("gpt-6-luna", True, None, "https://developers.openai.com/api/docs/models/gpt-6-luna", "2026-11-19"),
        # Confirmed text-only models.
        ("o1-mini", False, False, "https://developers.openai.com/api/docs/models/o1-mini", "2026-11-19"),
        ("o3-mini", False, False, "https://developers.openai.com/api/docs/models/o3-mini", "2026-11-19"),
    ]),
    **_rows("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", [
        # Gemini OpenAI-compat documents image_url and tools on chat.completions.create (beta);
        # model pages confirm Image input + Function calling.
        ("gemini-4-carbon", True, True, "https://aistudio.google.com/docs/models/gemini-4-carbon.md", "2026-11-19"),
        ("gemini-4-argon", True, True, "https://aistudio.google.com/docs/models/gemini-4-argon.md", "2026-11-19"),
        ("gemini-4-hydrogen", True, True, "https://aistudio.google.com/docs/openai", "2026-11-19"),
        ("gemini-4-neon", True, True, "https://aistudio.google.com/docs/models/gemini-4-neon.md", "2026-11-19"),
        ("gemini-3.8-flash", True, True, "https://aistudio.google.com/docs/models/gemini-3.8-flash.md", "2026-11-19"),
        ("gemini-3.5-flash-lite", True, True, "https://aistudio.google.com/docs/models/gemini-3.5-flash-lite.md", "2026-11-19"),
        ("gemini-2.5-pro", True, True, "https://aistudio.google.com/docs/models/gemini-2.5-pro.md", "2026-11-19"),
        ("gemini-2.5-flash", True, True, "https://aistudio.google.com/docs/models/gemini-2.5-flash.md", "2026-11-19"),
    ]),
    **_rows("zhipu", "https://open.bigmodel.cn/api/paas/v4", [
        # Verified via BigModel Chat Completions docs and live API calls.
        ("glm-5.4", True, True, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-12-06"),
        ("glm-5.3-flash", True, True, "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5.3-flash", "2026-11-19"),
        ("glm-5.3-flashx", True, True, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-5.3-flashx-legal", True, True, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-5v-turbo", True, True, "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5v-turbo", "2026-11-19"),
        ("glm-4.6v", True, True, "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-4.6v", "2026-11-19"),
        ("glm-4.6v-flash", True, True, "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-4.6v", "2026-11-19"),
        ("glm-4.6v-flashx", True, True, "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-4.6v", "2026-11-19"),
        ("autoglm-phone", True, True, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        # Vision models excluded from Chat Completions `tools` parameter in BigModel docs.
        ("glm-4v-flash", True, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.1v-thinking-flash", True, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.1v-thinking-flashx", True, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        # Doc excludes glm-4.5v from Chat Completions `tools`, though a live probe returned a tool call; keep unknown.
        ("glm-4.5v", True, None, "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-4.5v", "2026-11-19"),
        # Confirmed text-only GLM models.
        ("glm-5.3", False, False, "https://docs.bigmodel.cn/cn/guide/models/text/glm-5.3", "2026-11-19"),
        ("glm-5.2", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-5.1", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-5", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-5-turbo", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.7", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.7-flash", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.7-flashx", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.6", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.5", False, False, "https://docs.bigmodel.cn/cn/guide/start/pricing", "2026-11-19"),
        ("glm-4.5-air", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.5-airx", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4.5-flash", False, False, "https://docs.bigmodel.cn/api-reference/%E6%A8%A1%E5%9E%8B-api/%E5%AF%B9%E8%AF%9D%E8%A1%A5%E5%85%A8", "2026-11-19"),
        ("glm-4-plus", False, False, "https://docs.bigmodel.cn/cn/guide/start/pricing", "2026-11-19"),
        ("glm-4", False, False, "https://docs.bigmodel.cn/cn/guide/start/pricing", "2026-11-19"),
    ]),
    **_rows("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", [
        # Qwen3.5+ multimodal text-generation series and Qwen3-VL support Image input + Function Calling.
        ("qwen4-max", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen4-35b-a3b", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-12-06"),
        ("qwen3.8-max", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.8-flash", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.8-omni-flash", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-29"),
        ("qwen3.7-max", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.7-plus", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.7-flash", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.6-plus", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.6-flash", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.6-35b-a3b", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.5-plus", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.5-flash", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.5-397b-a17b", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.5-122b-a10b", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.5-27b", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3.5-35b-a3b", True, True, "https://help.aliyun.com/zh/model-studio/text-generation-model/", "2026-11-19"),
        ("qwen3-vl-plus", True, True, "https://help.aliyun.com/zh/model-studio/qwen3-vl-plus", "2026-11-19"),
        # Confirmed text-only legacy Qwen models.
        ("qwen-max", False, False, "https://help.aliyun.com/zh/model-studio/qwen-max", "2026-11-19"),
        ("qwen-plus", False, False, "https://help.aliyun.com/zh/model-studio/qwen-plus", "2026-11-19"),
        ("qwen-flash", False, False, "https://help.aliyun.com/zh/model-studio/qwen-flash", "2026-11-19"),
        ("qwen-long", False, False, "https://help.aliyun.com/zh/model-studio/qwen-long", "2026-11-19"),
    ]),
    **_rows("deepseek", "https://api.deepseek.com/v1", [
        ("deepseek-flash", True, True, "https://api-docs.deepseek.com/guides/vision", "2026-11-19"),
        ("deepseek-v4-flash", True, True, "https://api-docs.deepseek.com/updates/", "2026-11-19"),
        ("deepseek-v4-pro", False, False, "https://api-docs.deepseek.com/quick_start/pricing", "2026-11-19"),
    ]),
    **_rows("kimi", "https://api.moonshot.cn/v1", [
        ("kimi-k3.1-pro", True, True, "https://platform.kimi.com/docs/guide/use-kimi-vision-model", "2026-11-19"),
        ("kimi-k3.1-pro-highspeed", True, True, "https://platform.kimi.com/docs/models", "2026-11-19"),
        ("kimi-k3", True, True, "https://platform.kimi.com/docs/guide/use-kimi-vision-model", "2026-11-19"),
        ("kimi-k2.7-code", False, False, "https://platform.kimi.com/docs/models", "2026-11-19"),
        ("kimi-k2.7-code-highspeed", False, False, "https://platform.kimi.com/docs/models", "2026-11-19"),
        ("kimi-k2.6", False, False, "https://platform.kimi.com/docs/models", "2026-11-19"),
    ]),
    **_rows("openrouter", "https://openrouter.ai/api/v1", [
        # Verified directly against https://openrouter.ai/api/v1/models (input_modalities + supported_parameters).
        ("deepseek/deepseek-v4.1-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("deepseek/deepseek-v4.1-flash-1017", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("anthropic/claude-fable-5.2", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("anthropic/claude-opus-5.5", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("anthropic/claude-sonnet-5.5", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("anthropic/claude-haiku-5.5", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("anthropic/claude-sonnet-4.6", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("anthropic/claude-opus-4.6", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("openai/gpt-6.2-astra-pro", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("openai/gpt-6.2-astra", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("openai/gpt-6.2-sol-pro", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("openai/gpt-6.2-sol", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("openai/gpt-6-astra", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("openai/gpt-6.1-sol", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("openai/gpt-4o", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("openai/gpt-4o-mini", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("google/gemini-2.5-pro", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("google/gemini-2.5-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("google/gemini-3.8-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("google/gemini-4-hydrogen", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("google/gemini-4-carbon", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("google/gemini-4-neon", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("google/gemini-4-argon", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("qwen/qwen4-max", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("qwen/qwen4-35b-a3b", True, True, "https://openrouter.ai/api/v1/models", "2026-12-06"),
        ("qwen/qwen3.8-max-prime", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("qwen/qwen3.8-omni-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("qwen/qwen3.8-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("moonshotai/kimi-k3.1-pro", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("minimax/minimax-m4", True, True, "https://openrouter.ai/api/v1/models", "2026-12-06"),
        ("minimax/minimax-m3.1-flash", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("z-ai/glm-5.4", True, True, "https://openrouter.ai/api/v1/models", "2026-12-06"),
        ("z-ai/glm-5.3-flashx", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("meta-llama/llama-4-maverick", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("meta-llama/llama-4-scout", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("x-ai/grok-4.7", True, True, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("mistralai/mistral-large-4-0", True, True, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        # Confirmed text-only on OpenRouter (note deepseek/deepseek-v4-flash is text-only on OpenRouter).
        ("deepseek/deepseek-v4-pro", False, False, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("deepseek/deepseek-v4-flash", False, False, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("deepseek/deepseek-chat", False, False, "https://openrouter.ai/api/v1/models", "2026-11-19"),
        ("z-ai/glm-5.3-prime", False, False, "https://openrouter.ai/api/v1/models", "2026-11-29"),
        ("meta-llama/llama-3.3-70b-instruct", False, False, "https://openrouter.ai/api/v1/models", "2026-11-19"),
    ]),
    **_rows("ollama", DEFAULT_OLLAMA_BASE_URL, [
        ("qwen4", True, True, "https://ollama.com/library/qwen4", "2026-12-06"),
        ("qwen4:latest", True, True, "https://ollama.com/library/qwen4/tags", "2026-12-06"),
        ("qwen4:35b-a3b", True, True, "https://ollama.com/library/qwen4/tags", "2026-12-06"),
        ("gemma4", True, True, "https://ollama.com/library/gemma4", "2026-11-19"),
        ("gemma4:latest", True, True, "https://ollama.com/library/gemma4/tags", "2026-11-19"),
        ("gemma4:e4b", True, True, "https://ollama.com/library/gemma4/tags", "2026-11-19"),
        ("gemma4:e2b", True, True, "https://ollama.com/library/gemma4/tags", "2026-11-19"),
        ("gemma4:12b", True, True, "https://ollama.com/library/gemma4/tags", "2026-11-19"),
        ("gemma4:26b", True, True, "https://ollama.com/library/gemma4/tags", "2026-11-19"),
        ("gemma4:31b", True, True, "https://ollama.com/library/gemma4/tags", "2026-11-19"),
        ("qwen3.8", True, True, "https://ollama.com/library/qwen3.8", "2026-11-29"),
        ("qwen3.8:latest", True, True, "https://ollama.com/library/qwen3.8/tags", "2026-11-29"),
        ("qwen3.8:27b", True, True, "https://ollama.com/library/qwen3.8/tags", "2026-11-29"),
        ("qwen3.8-flash-next", True, True, "https://ollama.com/library/qwen3.8-flash-next", "2026-11-29"),
        ("qwen3-vl", True, True, "https://ollama.com/library/qwen3-vl", "2026-11-19"),
        # Vision-only Ollama models (no `tools` capability badge on Ollama Library).
        ("gemma3", True, False, "https://ollama.com/library/gemma3", "2026-11-19"),
        ("gemma3:latest", True, False, "https://ollama.com/library/gemma3", "2026-11-19"),
        ("gemma3:4b", True, False, "https://ollama.com/library/gemma3", "2026-11-19"),
        ("gemma3:12b", True, False, "https://ollama.com/library/gemma3", "2026-11-19"),
        ("gemma3:27b", True, False, "https://ollama.com/library/gemma3", "2026-11-19"),
        ("llama3.2-vision", True, False, "https://ollama.com/library/llama3.2-vision", "2026-11-19"),
        ("qwen2.5vl", True, False, "https://ollama.com/library/qwen2.5vl", "2026-11-19"),
        # Confirmed text-only Ollama models.
        ("gemma3:1b", False, False, "https://ollama.com/library/gemma3", "2026-11-19"),
        ("gemma3:270m", False, False, "https://ollama.com/library/gemma3", "2026-11-19"),
        ("llama3.3", False, False, "https://ollama.com/library/llama3.3", "2026-11-19"),
        ("llama3.2", False, False, "https://ollama.com/library/llama3.2", "2026-11-19"),
        ("phi4", False, False, "https://ollama.com/library/phi4", "2026-11-19"),
        ("mistral", False, False, "https://ollama.com/library/mistral", "2026-11-19"),
        ("mixtral", False, False, "https://ollama.com/library/mixtral", "2026-11-19"),
        ("qwen2.5-coder", False, False, "https://ollama.com/library/qwen2.5-coder", "2026-11-19"),
        ("deepseek-r1", False, False, "https://ollama.com/library/deepseek-r1", "2026-11-19"),
    ]),
    **_rows("anthropic", "https://api.anthropic.com", [
        ("claude-fable-5-2", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-29"),
        ("claude-opus-5-5", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-29"),
        ("claude-sonnet-5-5", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-29"),
        ("claude-haiku-5-5", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-29"),
        ("claude-5-1-opus-20260805", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-5-1-sonnet-20260630", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-5-haiku-20260310", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-4-5-sonnet-20250929", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-opus-4-6", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-sonnet-4-6", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-haiku-4-5-20251001", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-3-7-sonnet-20250219", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-3-7-sonnet-latest", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-3-5-sonnet-20241022", True, True, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
        ("claude-3-5-haiku-20241022", False, False, "https://docs.anthropic.com/en/docs/build-with-claude/vision", "2026-11-19"),
    ]),
    **_rows("minimax", "https://api.minimax.cn/v1", [
        ("MiniMax-M4", True, True, "https://platform.minimax.cn/docs/api-reference/text-chat-openai", "2026-12-06"),
        ("MiniMax-M3.1-Flash", True, True, "https://platform.minimax.cn/docs/api-reference/text-chat-openai", "2026-11-19"),
        ("MiniMax-M3", True, True, "https://platform.minimax.cn/docs/api-reference/text-chat-openai", "2026-11-19"),
    ]),
    **_rows("minimax", "https://api.minimax.io/v1", [
        ("MiniMax-M4", True, True, "https://platform.minimax.io/docs/api-reference/text-chat-openai", "2026-12-06"),
        ("MiniMax-M3.1-Flash", True, True, "https://platform.minimax.cn/docs/api-reference/text-chat-openai", "2026-11-19"),
        ("MiniMax-M3", True, True, "https://platform.minimax.cn/docs/api-reference/text-chat-openai", "2026-11-19"),
    ]),
    **_rows("nim", "https://integrate.api.nvidia.com/v1", [
        ("deepseek-ai/deepseek-r1", False, False, "https://build.nvidia.com/deepseek-ai/deepseek-r1", "2026-11-19"),
        ("meta/llama-3.3-70b-instruct", False, False, "https://docs.api.nvidia.com/nim/reference/meta-llama-3_3-70b-instruct", "2026-11-19"),
        ("qwen/qwen2.5-coder-32b-instruct", False, False, "https://docs.api.nvidia.com/nim/reference/qwen-qwen2_5-coder-32b-instruct", "2026-11-19"),
        ("google/gemma-2-27b-it", False, False, "https://build.nvidia.com/google/gemma-2-27b-it", "2026-11-19"),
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
        owner = config.get("_authenticated_user_id")
        api_key = get_api_key(provider, config) if owner is not None else ""
        cached = gateway_models.cached_image_capability(owner, provider, api_key, bare) if api_key else None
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
