"""
Multi-provider support for JjKingCode.

PROVIDERS defines the built-in catalogue and transport for each provider.

Model string formats:
  "claude-opus-4-6"          auto-detected → anthropic
  "gpt-4o"                   auto-detected → openai
  "ollama/qwen2.5-coder"     explicit provider prefix
  "custom/my-model"          uses CUSTOM_BASE_URL from config
  "openrouter/<vendor>/<model>"  multi-level path: the first segment is the
  provider, everything after it is passed through as the upstream model ID
  (e.g. "openrouter/deepseek/deepseek-v4-flash"). Also used by nim/ and litellm/.
  "openrouter/<vendor>/<model>@<provider>[/<quant>]"  optional routing suffix:
  pins the secondary OpenRouter provider (and quantization level) via the
  `provider` request body, keeping the model field a real model ID.
  (e.g. "openrouter/deepseek/deepseek-v4-flash@gmicloud/fp8").
"""
from __future__ import annotations
import json
import math
import os
import re
import threading
import time
import urllib.request
from typing import Generator

from jjkingcode.core.inference import accounted_adapter

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_LMSTUDIO_BASE_URL = "http://localhost:1234/v1"
_MODEL_PROBE_MAX_BYTES = 2 * 1024 * 1024
_CUSTOM_CTX_MAX_ENDPOINTS = 64
_CUSTOM_CTX_MAX_SKIPS = 256

# ── Provider registry ──────────────────────────────────────────────────────

PROVIDERS: dict[str, dict] = {
    "anthropic": {
        "type":       "anthropic",
        "api_key_env": "ANTHROPIC_API_KEY",
        "context_limit": 1000000,
        "models": [
            "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
            "claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5-20251001",
        ],
    },
    "openai": {
        "type":       "openai",
        "api_key_env": "OPENAI_API_KEY",
        "base_url":   "https://api.openai.com/v1",
        "context_limit": 1050000,
        "max_completion_tokens": 128000,
        "models": [
            "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna",
            "gpt-4.1", "gpt-4o",
        ],
    },
    "gemini": {
        "type":       "openai",
        "api_key_env": "GEMINI_API_KEY",
        "base_url":   "https://generativelanguage.googleapis.com/v1beta/openai/",
        "context_limit": 2000000,
        "models": [
            "gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen",
            "gemini-3.8-flash", "gemini-3.5-flash-lite",
        ],
    },
    "kimi": {
        "type":       "openai",
        "api_key_env": "MOONSHOT_API_KEY",
        "base_url":   "https://api.moonshot.cn/v1",
        "context_limit": 1048576,
        "models": [
            "kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3",
        ],
    },
    "qwen": {
        "type":       "openai",
        "api_key_env": "DASHSCOPE_API_KEY",
        "base_url":   "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "context_limit": 1000000,
        "models": [
            "qwen4-max", "qwen4-35b-a3b", "qwen3.8-max", "qwen3.8-flash", "qwen3.8-omni-flash",
            "qwen3.5-plus", "qwen3.5-flash", "qwen3-vl-plus",
        ],
    },
    "zhipu": {
        "type":       "openai",
        "api_key_env": "ZHIPU_API_KEY",
        "base_url":   "https://open.bigmodel.cn/api/paas/v4/",
        "context_limit": 32768,  # Unlisted models use the same conservative fallback as an unknown gateway.
        "models": [
            "glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5.3-flashx",
            "glm-5v-turbo", "glm-4.6v", "glm-4.6v-flash",
        ],
    },
    "deepseek": {
        "type":       "openai",
        "api_key_env": "DEEPSEEK_API_KEY",
        "base_url":   "https://api.deepseek.com/v1",
        "context_limit": 1000000,
        "models": [
            "deepseek-flash", "deepseek-v4-pro",
        ],
    },
    # OpenRouter — 400+ models from many vendors behind one OpenAI-compatible
    # endpoint. Get a key at https://openrouter.ai/keys. Model IDs keep the
    # upstream <vendor>/<model> path, so use the double-prefixed form
    #   /model openrouter/deepseek/deepseek-v4-flash
    # The first segment is the provider; the rest is passed through verbatim.
    # To force a secondary provider / quantization, append "@<slug>[/<quant>]"
    # (e.g. openrouter/deepseek/deepseek-v4-flash@gmicloud/fp8) — it is sent as
    # the `provider` request body, not glued into the model ID.
    "openrouter": {
        "type":       "openai",
        "api_key_env": "OPENROUTER_API_KEY",
        "base_url":   "https://openrouter.ai/api/v1",
        "context_limit": 1048576,
        "max_completion_tokens": 16384,
        "models": [
            "deepseek/deepseek-v4.1-flash",
            "deepseek/deepseek-v4.1-flash-1017",
            "deepseek/deepseek-v4-pro",
            "deepseek/deepseek-v4-flash",
            "anthropic/claude-fable-5.2",
            "anthropic/claude-opus-5.5",
            "anthropic/claude-sonnet-5.5",
            "anthropic/claude-haiku-5.5",
            "anthropic/claude-sonnet-4.6",
            "anthropic/claude-opus-4.6",
            "openai/gpt-6.3-astra",
            "openai/gpt-6.2-astra-pro",
            "openai/gpt-6.2-astra",
            "openai/gpt-6.2-sol-pro",
            "openai/gpt-6.2-sol",
            "openai/gpt-6.1-terra",
            "openai/gpt-6-astra",
            "openai/gpt-6.1-sol",
            "openai/gpt-6-luna",
            "openai/gpt-4o",
            "google/gemini-4-carbon",
            "google/gemini-4-neon",
            "google/gemini-4-hydrogen",
            "google/gemini-3.8-flash",
            "google/gemini-3.5-flash-lite",
            "qwen/qwen4-max",
            "qwen/qwen4-35b-a3b",
            "qwen/qwen3.8-max-prime",
            "qwen/qwen3.8-omni-flash",
            "qwen/qwen3.8-flash",
            "moonshotai/kimi-k3.1-pro",
            "minimax/minimax-m4",
            "minimax/minimax-m3.1-flash",
            "minimax/minimax-m3",
            "z-ai/glm-5.4",
            "z-ai/glm-5.3-prime",
            "z-ai/glm-5.3-flashx",
            "z-ai/glm-5.3-flash",
            "x-ai/grok-4.7",
            "meta-llama/llama-4-maverick",
            "meta-llama/llama-4-scout",
            "meta-llama/llama-3.3-70b-instruct",
            "mistralai/mistral-large-4-0",
        ],
    },
    "requesty": {
        "type": "openai", "api_key_env": "REQUESTY_API_KEY",
        "base_url": "https://router.requesty.ai/v1",
        "context_limit": 32768,
        "models": [],  # Explicit refresh returns the account's real catalogue.
    },
    "runcrate": {
        "type": "openai", "api_key_env": "RUNCRATE_API_KEY",
        "base_url": "https://api.runcrate.ai/v1",
        "context_limit": 32768,
        "models": [],
    },
    "minimax": {
        "type":       "openai",
        "api_key_env": "MINIMAX_API_KEY",
        "base_url":   "https://api.minimax.cn/v1",
        "context_limit": 4194304,
        "models": [
            "MiniMax-M4", "MiniMax-M3.1-Flash", "MiniMax-M3", "MiniMax-M2.7", "MiniMax-M2.7-highspeed",
        ],
    },
    "ollama": {
        "type":       "ollama",
        "api_key_env": None,
        "base_url":   DEFAULT_OLLAMA_BASE_URL,
        "api_key":    "ollama",
        "context_limit": 128000,
        "models": [
            "qwen4:35b-a3b",
            "qwen3.8:27b",
            "gemma4:e4b",
        ],
    },
    "lmstudio": {
        "type":       "openai",
        "api_key_env": None,
        "base_url":   DEFAULT_LMSTUDIO_BASE_URL,
        "api_key":    "lm-studio",
        "context_limit": 128000,
        "models": [],   # dynamic, depends on loaded model
    },
    "custom": {
        "type":       "openai",
        "api_key_env": "CUSTOM_API_KEY",
        "base_url":   None,   # read from config["custom_base_url"]
        "context_limit": 128000,
        "models": [],
    },
    # LiteLLM — universal adapter routing to 100+ providers (OpenAI,
    # Anthropic, Azure, Bedrock, Vertex AI, Ollama, …) via one SDK. The
    # real value-add over the existing custom/ + provider-specific entries
    # is auth handling that's painful to do by hand:
    #   • Bedrock SigV4 signing (boto3 chain, region resolution)
    #   • Azure deployment routing (api_version + deployment_id mapping)
    #   • Vertex AI service-account JWT minting
    # For OpenAI-shaped endpoints you can already reach via the "custom"
    # entry, prefer custom/ — it adds no dependency. Use litellm/<provider>/<model>
    # when the upstream needs the auth gymnastics above.
    # Install: pip install jjkingcode[litellm]
    "litellm": {
        "type":          "litellm",
        # litellm reads provider-specific keys (ANTHROPIC_API_KEY,
        # OPENAI_API_KEY, AZURE_API_KEY, AWS_*, …) from env itself, so
        # there is no single env-var fallback. CC_LLM_API_KEY is an
        # explicit override used when callers want to pin one key
        # without leaking it into the provider's canonical env var.
        "api_key_env":   "CC_LLM_API_KEY",
        # Conservative default; the actual cap comes from the real
        # underlying model. dynamic_cap_max_tokens never exceeds this.
        "context_limit": 128000,
        # Curated starting set for the /model picker. LiteLLM supports
        # ~1000 model strings; any valid string works regardless of this list.
        "models": [
            "openrouter/anthropic/claude-sonnet-4.6",
            "openrouter/openai/gpt-4o",
            "openrouter/google/gemini-2.5-flash",
            "openrouter/meta-llama/llama-3.3-70b-instruct",
            "openrouter/x-ai/grok-2-1212",
            "groq/llama-3.3-70b-versatile",
            "groq/mixtral-8x7b-32768",
            "together_ai/meta-llama/Llama-3-70b-chat-hf",
            "perplexity/sonar-large-online",
            "cohere/command-r-plus",
            "mistral/mistral-large-latest",
            "fireworks_ai/accounts/fireworks/models/llama-v3p3-70b-instruct",
        ],
    },
    # NVIDIA NIM (build.nvidia.com) — free tier, no payment info required.
    # OpenAI-compatible. Get a key at https://build.nvidia.com (free signup).
    # Model IDs use the upstream <vendor>/<name> form, so callers must use
    # the double-prefixed `nim/<vendor>/<model>` invocation, e.g.
    #   jjkingcode --model nim/meta/llama-3.3-70b-instruct
    # The catalog evolves — this list is a curated 2026-vintage starting set;
    # any model the catalog still serves works regardless of presence here.
    "nim": {
        "type":       "openai",
        "api_key_env": "NVIDIA_API_KEY",
        "base_url":   "https://integrate.api.nvidia.com/v1",
        "context_limit": 128000,
        "max_completion_tokens": 16384,
        "models": [
            "minimaxai/minimax-m3.1-flash",
            "moonshotai/kimi-k3.1-pro",
            "z-ai/glm-5.3-flash",
            "mistralai/mistral-large-4-1t-a52b",
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            "nvidia/nemotron-3-ultra-550b-a55b",
            "stepfun-ai/step-5-preview",
            "google/gemma-3-12b-it",
        ],
    },
}

# Cost per million tokens (approximate, fallback to 0 for unknown)
COSTS = {
    "claude-fable-5-2":         (8.0,  40.0),
    "claude-opus-5-5":          (4.0,  20.0),
    "claude-sonnet-5-5":        (2.0,  10.0),
    "claude-haiku-5-5":         (0.1,   0.5),
    "claude-opus-4-6":          (5.0,  25.0),
    "claude-sonnet-4-6":        (3.0,  15.0),
    "claude-haiku-4-5-20251001": (1.0,  5.0),
    "gpt-6.3-astra":            (8.0,  40.0),
    "gpt-6.2-astra-pro":        (8.0,  40.0),
    "gpt-6.2-astra":            (8.0,  40.0),
    "gpt-6.2-sol-pro":          (2.0,  10.0),
    "gpt-6.2-sol":              (2.0,  10.0),
    "gpt-6.1-terra-pro":        (1.0,   5.0),
    "gpt-6.1-terra":            (1.0,   5.0),
    "gpt-6-astra":              (3.0,  15.0),
    "gpt-6.1-sol":              (5.0,  25.0),
    "gpt-6-luna-pro":           (0.1,   0.5),
    "gpt-6-luna":               (0.1,   0.5),
    "gpt-4o":                   (2.5,  10.0),
    "gpt-4o-mini":              (0.15,  0.6),
    "o3-mini":                  (1.1,   4.4),
    "gemini-4-carbon":          (4.0,  20.0),
    "gemini-4-neon":            (3.0,  15.0),
    "gemini-4-hydrogen":        (1.5,   7.5),
    "gemini-3.8-flash":         (0.75,  3.75),
    "gemini-3.5-flash-lite":    (0.3,   2.5),
    "kimi-k3.1-pro":            (2.0,  10.0),
    "kimi-k3.1-pro-highspeed":  (4.0,  20.0),
    "kimi-k3":                  (3.0,  15.0),
    "qwen4-max":                (1.425, 4.275),
    "qwen3.8-max-prime":        (4.0,  12.0),
    "qwen3.8-omni-flash":       (0.15,  0.47),
    "qwen4-35b-a3b":            (0.06,  0.36),
    "qwen-max":                 (2.4,   9.6),
    "qwen-plus":                (0.4,   1.2),
    "qwen-flash":               (0.05,  0.2),
    "deepseek-flash":           (0.3,   1.2),
    "deepseek-v4-flash":        (0.3,   1.2),
    "deepseek-v4-pro":          (1.32,  3.96),
    "glm-5.4":                  (1.4,   4.4),
    "glm-5.3-prime":            (1.68,  5.28),
    "glm-5.3":                  (1.0,   1.0),
    "glm-5.3-flash":            (0.11,  0.39),
    "glm-5.3-flashx":           (0.37,  1.25),
    "llama-4-maverick":         (0.35,  1.0),
    "llama-4-scout":            (0.1,   0.3),
    "MiniMax-M4":               (0.8,   3.1),
    "MiniMax-M3.1-Flash":       (0.15,  0.6),
    "MiniMax-M3":               (0.3,   1.2),
    # NVIDIA NIM — free tier (no per-token billing on build.nvidia.com).
    # Listed for completeness so cost displays show $0 instead of "unknown".
    # If NVIDIA later monetises a tier, update only the affected rows.
    "minimaxai/minimax-m3.1-flash":              (0.0, 0.0),
    "moonshotai/kimi-k3.1-pro":                  (0.0, 0.0),
    "z-ai/glm-5.3-flash":                        (0.0, 0.0),
    "mistralai/mistral-large-4-1t-a52b":         (0.0, 0.0),
    "nvidia/nemotron-3.5-super-vl-120b-a12b":    (0.0, 0.0),
    "nvidia/nemotron-3.5-lightning-30b-a3b":     (0.0, 0.0),
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning": (0.0, 0.0),
    "nvidia/nemotron-3-ultra-550b-a55b":         (0.0, 0.0),
    "stepfun-ai/step-5-preview":                 (0.0, 0.0),
    "google/gemma-3-12b-it":                     (0.0, 0.0),
}

# Auto-detection: prefix → provider name
_PREFIXES = [
    ("claude-",       "anthropic"),
    ("gpt-",          "openai"),
    ("o1",            "openai"),
    ("o3",            "openai"),
    ("o4",            "openai"),
    ("gemini-",       "gemini"),
    ("moonshot-",     "kimi"),
    ("kimi-",         "kimi"),
    ("qwen",          "qwen"),  # qwen-max, qwen2.5-...
    ("qwq-",          "qwen"),
    ("glm-",          "zhipu"),
    ("deepseek-",     "deepseek"),
    ("minimax-",      "minimax"),
    ("MiniMax-",      "minimax"),
    ("abab",          "minimax"),
    ("llama",         "ollama"),
    ("mistral",       "ollama"),
    ("phi",           "ollama"),
    ("gemma",         "ollama"),
]


def detect_provider(model: str) -> str:
    """Return provider name for a model string.
    Supports 'provider/model' explicit format, or auto-detect by prefix."""
    if "/" in model:
        return model.split("/", 1)[0]
    m_lower = model.lower()
    if m_lower in PROVIDERS:
        return m_lower
    for prefix, pname in _PREFIXES:
        if m_lower.startswith(prefix):
            return pname
    return "openai"   # fallback


def bare_model(model: str) -> str:
    """Strip 'provider/' prefix if present, or expand bare provider name to default model."""
    if "/" in model:
        return model.split("/", 1)[1]
    m_lower = model.lower()
    if m_lower in PROVIDERS and PROVIDERS[m_lower].get("models"):
        return PROVIDERS[m_lower]["models"][0]
    return model


_INHERIT_MODEL_ALIASES = frozenset({"inherit", "default", "same", "current", "auto", "parent"})
_FAST_MODEL_ALIASES = frozenset({"haiku", "fast", "flash", "mini", "lite", "light", "small", "cheap", "nano", "speed", "highspeed"})
_STANDARD_MODEL_ALIASES = frozenset({"sonnet", "opus", "pro", "max", "flagship", "smart", "reasoning", "strong", "heavy"})
_FAST_TOKEN_RE = re.compile(
    r"(?:^|[-_./:])(haiku|flashx?|mini|lite|luna|highspeed|nano|scout)(?:$|[-_./:])",
    re.IGNORECASE,
)
_MULTIMODAL_ONLY_RE = re.compile(r"(?:^|[-_./])(vl|omni|4\.6v|5v)(?:$|[-_./])", re.IGNORECASE)
_DYNAMIC_CATALOG_PROVIDERS = frozenset({"ollama", "lmstudio", "custom", "requesty", "runcrate", "litellm", "nim"})


def _explicit_provider_for_model(model: str) -> str | None:
    """Detect provider only from explicit prefixes or known model-name rules; never defaults to openai."""
    if "/" in model:
        head = model.split("/", 1)[0]
        return head if head in PROVIDERS else None
    m_lower = model.lower()
    if m_lower in PROVIDERS:
        return m_lower
    for prefix, pname in _PREFIXES:
        if m_lower.startswith(prefix):
            return pname
    return None


def is_provider_ready(provider_name: str, config: dict, *, parent_provider: str = "") -> bool:
    """Return True if *provider_name* can be invoked under *config* without missing credentials."""
    if provider_name not in PROVIDERS:
        return False
    if parent_provider and provider_name == parent_provider:
        return True
    if provider_name == "custom":
        return bool(provider_endpoint("custom", config))
    if provider_name in ("ollama", "lmstudio"):
        return False
    if provider_name == "litellm":
        return bool(get_api_key("litellm", config))
    return bool(get_api_key(provider_name, config))


def _pick_fast_candidate(models: list[str]) -> str | None:
    """Prefer text/general fast-tier models over multimodal-only fast variants."""
    fast_matches = [m for m in models if _FAST_TOKEN_RE.search(m)]
    if not fast_matches:
        return None
    non_mm = [m for m in fast_matches if not _MULTIMODAL_ONLY_RE.search(m)]
    return non_mm[0] if non_mm else fast_matches[0]


def resolve_fast_model(parent_model: str, config: dict) -> str:
    """Resolve the lightweight model within the currently selected provider."""
    parent = (parent_model or config.get("model") or "").strip()
    if not parent:
        return ""
    provider = (config.get("_provider_name") or "").strip().lower() or detect_provider(parent)
    if provider not in PROVIDERS or provider in _DYNAMIC_CATALOG_PROVIDERS:
        return parent

    current_bare = bare_model(parent)
    if provider == "openrouter":
        upstream_id, _ = parse_openrouter_routing(current_bare)
        if _FAST_TOKEN_RE.search(upstream_id):
            return parent
        if "/" in upstream_id:
            vendor_prefix = upstream_id.split("/", 1)[0] + "/"
            vendor_models = [m for m in PROVIDERS["openrouter"].get("models", []) if m.startswith(vendor_prefix)]
            picked = _pick_fast_candidate(vendor_models)
            if picked:
                return f"openrouter/{picked}"
        return parent

    if _FAST_TOKEN_RE.search(current_bare):
        return parent
    picked = _pick_fast_candidate(PROVIDERS[provider].get("models", []))
    return f"{provider}/{picked}" if picked else parent


def resolve_subagent_model(requested_model: str | None, config: dict) -> str:
    """Resolve a sub-agent model override safely against the active provider & credentials."""
    parent = (config.get("model") or "").strip()
    parent_provider = (config.get("_provider_name") or "").strip().lower() or (detect_provider(parent) if parent else "")
    req = (requested_model or "").strip()
    if not req:
        return parent

    req_lower = req.lower()
    if req_lower in _INHERIT_MODEL_ALIASES or req_lower in _STANDARD_MODEL_ALIASES:
        return parent
    if req_lower in _FAST_MODEL_ALIASES:
        return resolve_fast_model(parent, config)

    if "/" not in req and parent_provider in PROVIDERS:
        for canonical in PROVIDERS[parent_provider].get("models", []):
            if canonical.lower() == req_lower:
                return f"{parent_provider}/{canonical}"

    explicit_prov = _explicit_provider_for_model(req)
    if explicit_prov is not None:
        resolved_bare = bare_model(req)
        if not resolved_bare or (req_lower == explicit_prov and not PROVIDERS[explicit_prov].get("models")):
            return parent
        if is_provider_ready(explicit_prov, config, parent_provider=parent_provider):
            return req if "/" in req else f"{explicit_prov}/{resolved_bare}"
        if _FAST_TOKEN_RE.search(req):
            return resolve_fast_model(parent, config)
        return parent

    if _FAST_TOKEN_RE.search(req):
        return resolve_fast_model(parent, config)
    return parent


def lookup_model_key(model: str) -> str:
    """Return the per-model registry key for any model string.

    Gateway providers (openrouter/, nim/, litellm/, custom/) keep the upstream
    ``<vendor>/<model>`` path, and OpenRouter adds an optional
    ``@<provider>[/<quant>]`` routing suffix.  Neither belongs in a *model*
    lookup, so registries keyed by plain model name (COSTS,
    _MODEL_CONTEXT_LIMITS) miss and silently fall back to a default — $0.00
    for a billed gateway, or the wrong context window.

      "openrouter/anthropic/claude-sonnet-4-6"             → "claude-sonnet-4-6"
      "openrouter/deepseek/deepseek-v4-flash@gmicloud/fp8" → "deepseek-v4-flash"
      "gpt-4o"                                             → "gpt-4o"
    """
    return model.partition("@")[0].rsplit("/", 1)[-1]


# Quantization levels OpenRouter accepts in provider.quantizations.
_OR_QUANTIZATIONS = frozenset({"fp4", "fp8", "int4", "int8"})


def parse_openrouter_routing(model_id: str) -> tuple[str, dict | None]:
    """Split an OpenRouter model string into (model ID, provider-routing body).

    OpenRouter model IDs are always the upstream ``<vendor>/<model>`` path,
    e.g. ``deepseek/deepseek-v4-flash``. Provider selection and quantization
    are *request-body* elements (the ``provider`` object), not part of the
    model ID — gluing them in ("gmicloud/fp8") makes OpenRouter reject the
    request as an unknown model. To pin the secondary provider (and optionally
    a quantization level), append ``@<provider-slug>[/<quantization>]`` to the
    real model ID:

      openrouter/deepseek/deepseek-v4-flash              → model only
      openrouter/deepseek/deepseek-v4-flash@gmicloud     → provider.order=["gmicloud"]
      openrouter/deepseek/deepseek-v4-flash@gmicloud/fp8 → + provider.quantizations=["fp8"]
      openrouter/deepseek/deepseek-v4-flash@fp8          → quantizations only

    Returns (clean model ID, provider body dict or None). ``@`` never appears
    in OpenRouter catalog IDs, so the suffix is unambiguous with plain
    passthrough.
    """
    model_id, _, routing = model_id.partition("@")
    if not routing:
        return model_id, None
    parts = routing.split("/")
    body: dict = {}
    if parts[0] in _OR_QUANTIZATIONS:
        body["quantizations"] = parts
    else:
        body["order"] = [parts[0]]
        body["allow_fallbacks"] = False
        if len(parts) > 1:
            body["quantizations"] = parts[1:]
    return model_id, body


def nim_next_model(current: str) -> str | None:
    """Return the next NIM model after `current` in the curated chain, or None.

    Used by the agent loop's 429 cascade: when one NIM model is rate-limited,
    try the next one. Wraps around to the first model after the last so a
    long-running session can keep cycling, but the agent's per-turn fallback
    counter caps total attempts to prevent a busy loop when the whole tier
    is throttled.

    Accepts either bare ('meta/llama-3.3-70b-instruct') or fully prefixed
    ('nim/meta/llama-3.3-70b-instruct') input; returns the same form as input.
    """
    had_nim_prefix = current.startswith("nim/")
    bare = current[4:] if had_nim_prefix else current
    chain = PROVIDERS["nim"]["models"]
    if bare not in chain:
        # Unknown model — start from the head so user-supplied IDs at least
        # cycle into a known-good chain on the first 429.
        nxt = chain[0]
    else:
        idx = chain.index(bare)
        nxt = chain[(idx + 1) % len(chain)]
    return f"nim/{nxt}" if had_nim_prefix else nxt


# ── Auto max_tokens cap ────────────────────────────────────────────────────

# Per-model output limits for well-known models (output tokens, not context)
_MODEL_OUTPUT_LIMITS: dict[str, int] = {
    # Anthropic
    "claude-fable-5-2":           128000,
    "claude-opus-5-5":            128000,
    "claude-sonnet-5-5":          128000,
    "claude-haiku-5-5":           128000,
    "claude-opus-4-6":            128000,
    "claude-sonnet-4-6":          128000,
    "claude-haiku-4-5-20251001":  64000,
    # OpenAI
    "gpt-6.3-astra":     128000,
    "gpt-6.2-astra-pro": 128000,
    "gpt-6.2-astra":     128000,
    "gpt-6.2-sol-pro":   128000,
    "gpt-6.2-sol":       128000,
    "gpt-6-astra":   128000,
    "gpt-6.1-sol":  128000,
    "gpt-6.1-terra": 128000,
    "gpt-6-luna":   128000,
    "gpt-4o":       16384,
    "gpt-4o-mini":  16384,
    "gpt-4.1":      32768,
    "gpt-4.1-mini": 32768,
    "o3-mini":      100000,
    # Gemini
    "gemini-4-carbon":              65536,
    "gemini-4-neon":                65536,
    "gemini-4-hydrogen":            65536,
    "gemini-3.8-flash":             65536,
    "gemini-3.5-flash-lite":        65536,
    # DeepSeek
    "deepseek-flash":      384000,
    "deepseek-v4-flash":   384000,
    "deepseek-v4-pro":     384000,
    # Qwen & Zhipu & Kimi & MiniMax
    "qwen4-max":           131072,
    "qwen4-35b-a3b":       131072,
    "qwen3.8-max-prime":   131072,
    "qwen3.8-max":         131072,
    "qwen3.8-omni-flash":  131072,
    "qwen3.5-plus":         65536,
    "qwen3.5-flash":        65536,
    "qwen3-vl-plus":        32768,
    "glm-5.4":             131072,
    "glm-5.3-prime":       131072,
    "glm-5.3":             131072,
    "glm-5.3-flash":       131072,
    "glm-5.3-flashx":      131072,
    "glm-5v-turbo":        131072,
    "glm-4.6v":            32768,
    "llama-4-maverick":    32768,
    "llama-4-scout":       16384,
    "kimi-k3.1-pro":       131072,
    "MiniMax-M4":          262144,
}

# Per-model TOTAL context window (input+output), separate from output limit above.
# Used by get_model_context_window to drive both compaction trigger and dynamic
# max_tokens cap. Keys are bare model IDs; lookup also tries lowercase prefix
# match for variants like "qwen2.5-72b-instruct-vllm-build".
_MODEL_CONTEXT_LIMITS: dict[str, int] = {
    # Qwen 2.5 family
    "qwen2.5-7b":                  32768,
    "qwen2.5-14b":                 32768,
    "qwen2.5-32b":                 32768,
    "qwen2.5-72b":                 32768,
    "qwen2.5-72b-instruct":        131072,
    "qwen2.5-coder":               32768,
    "qwen2.5-coder-7b":            32768,
    "qwen2.5-coder-32b":           131072,
    "qwen2.5-coder-32b-instruct":  131072,
    "qwen2.5-7b-instruct-1m":      1048576,
    # Qwen 3 / 4 family
    "qwen4":                       1048576,
    "qwen4-max":                   1000000,
    "qwen4-35b-a3b":               1000000,
    "qwen4-max-preview":           1048576,
    "qwen-plus":                   1048576,
    "qwen-flash":                  1048576,
    "qwen3.8":                     262144,
    "qwen3.8-flash-next":          262144,
    "qwen3.8-max":                 1000000,
    "qwen3.8-max-prime":           1000000,
    "qwen3.8-omni-flash":          1000000,
    "qwen3.8-flash":               1048576,
    "qwen3.5-plus":                1000000,
    "qwen3.5-flash":               1000000,
    "qwen3-vl-plus":               262144,
    "qwen-turbo":                  1048576,
    "qwen-long":                   10000000,
    "qwen3-7b":                    32768,
    "qwen3-32b":                   32768,
    "qwen3-72b":                   32768,
    # QwQ
    "qwq-32b":                     131072,
    "qwq-32b-preview":             131072,
    # Llama family
    "llama3.3":                    131072,
    "llama3.2":                    131072,
    "llama3.1":                    131072,
    "llama-3.3-70b-instruct":      131072,
    "llama-4-maverick":            524288,
    "llama-4-scout":               1310720,
    "llama-3.1-405b-instruct":     131072,
    # Mistral / Mixtral
    "mistral":                     32768,
    "mistral-7b":                  32768,
    "mixtral":                     32768,
    "mixtral-8x7b":                32768,
    "mixtral-8x22b":               65536,
    # Phi
    "phi-3-medium-128k-instruct":  131072,
    "phi4":                        16384,
    # Gemma
    "gemma-2-27b-it":              8192,
    "gemma3":                      8192,
    "gemma4":                      8192,
    # DeepSeek
    "deepseek-flash":              1000000,
    "deepseek-v4-flash":           1000000,
    "deepseek-v4-pro":             1000000,
    "deepseek-r1":                 65536,
    "deepseek-coder-v2":           128000,
    # CodeLlama
    "codellama":                   16384,
    # Llava (vision)
    "llava":                       4096,
    # Current GLM entries only; unlisted routes can declare model_limits.
    "glm-5.4":                     1048576,
    "glm-5.3-prime":               1000000,
    "glm-5.3":                     1048576,
    "glm-5.3-flash":               1048576,
    "glm-5.3-flashx":              1048576,
    "glm-5v-turbo":                200000,
    "glm-4.6v":                    131072,
    "glm-5":                       1048576,
    # Kimi
    "kimi-k3.1-pro":               1048576,
    "kimi-k3.1-pro-highspeed":     1048576,
    "kimi-k3":                     1048576,
    # MiniMax
    "MiniMax-M4":                  1000000,
    "MiniMax-M3.1-Flash":          1000000,
    "MiniMax-M3":                  1000000,
    # Anthropic & OpenAI
    "claude-fable-5-2":            1000000,
    "claude-opus-5-5":             1000000,
    "claude-sonnet-5-5":           1000000,
    "claude-haiku-5-5":            1000000,
    "claude-opus-4-6":             1000000,
    "claude-sonnet-4-6":           1000000,
    "claude-haiku-4-5-20251001":   200000,
    "gpt-6.3-astra":               1050000,
    "gpt-6.2-astra-pro":           1050000,
    "gpt-6.2-astra":               1050000,
    "gpt-6.2-sol-pro":             1050000,
    "gpt-6.2-sol":                 1050000,
    "gpt-6.1-terra":               1050000,
    "gpt-6-astra":                 1048576,
    "gpt-6.1-sol":                 2097152,
    "gpt-6-luna":                  1050000,
    # Gemini
    "gemini-4-carbon":             1048576,
    "gemini-4-neon":               1048576,
    "gemini-4-hydrogen":           1048576,
    "gemini-3.8-flash":            1048576,
    "gemini-3.5-flash-lite":       1048576,
}

# Cache: base_url → {model_id → max_model_len}
_custom_ctx_lock = threading.Lock()
_custom_ctx_cache: dict[str, dict[str, int]] = {}
# (base_url, model) → time.monotonic() before which /models is not asked again.
# Kept apart from the cache above so that one only ever holds real limits.
# An endpoint that answered without a limit for the model won't grow one, so
# that is remembered for the process (math.inf); a failed request is retried,
# but not before every model and tool call while the endpoint is down or slow.
_custom_ctx_skip_until: dict[tuple[str, str], float] = {}
_CUSTOM_CTX_FAILURE_RETRY_S = 30.0


def _read_bounded_response(resp, max_bytes: int = _MODEL_PROBE_MAX_BYTES) -> bytes:
    """Read an HTTP response body up to ``max_bytes``, supporting 0-arg test doubles."""
    try:
        raw = resp.read(max_bytes + 1)
    except TypeError:
        raw = resp.read()
    if len(raw) > max_bytes:
        raise ValueError("response exceeds size limit")
    return raw


def _cached_custom_limit(cache: dict[str, int], model: str) -> int | None:
    """Look up `model` among the ids an endpoint listed.

    Callers disagree on the form: stream_openai_compat passes the id with the
    provider prefix already stripped, compaction passes "custom/<id>". Try the
    string as given first and only then drop a leading "custom/" — bare_model()
    would also eat the vendor segment of an already-bare "Qwen/Qwen3-Coder".
    """
    if model in cache:
        return cache[model]
    if model.startswith("custom/"):
        return cache.get(model[len("custom/"):])
    return None


def _fetch_custom_model_limit(base_url: str, model: str, api_key: str) -> int | None:
    """Query /v1/models on a custom (vLLM/etc.) endpoint for the TOTAL context
    window (max_model_len). Returns None on any failure. Results cached per
    base_url without mutating the global PROVIDERS['custom'] fallback.
    """
    with _custom_ctx_lock:
        cache = _custom_ctx_cache.get(base_url)
        if cache is not None:
            cached = _cached_custom_limit(cache, model)
            if cached is not None:
                return cached
        skip_until = _custom_ctx_skip_until.get((base_url, model), 0.0)
    if time.monotonic() < skip_until:
        return None
    try:
        url = base_url.rstrip("/") + "/models"
        req = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {api_key or 'dummy'}"}
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(_read_bounded_response(resp))
        parsed_limits: dict[str, int] = {}
        for entry in data.get("data", []):
            mid = entry.get("id", "")
            limit = entry.get("max_model_len") or entry.get("context_window")
            if limit:
                parsed_limits[mid] = int(limit)
        with _custom_ctx_lock:
            _custom_ctx_cache.pop(base_url, None)
            _custom_ctx_cache[base_url] = parsed_limits
            while len(_custom_ctx_cache) > _CUSTOM_CTX_MAX_ENDPOINTS:
                _custom_ctx_cache.pop(next(iter(_custom_ctx_cache)))
            result = _cached_custom_limit(parsed_limits, model)
            if result is None:
                # The endpoint answered but doesn't describe this model (llama-server
                # and LiteLLM report no max_model_len): remember that, or /models is
                # re-fetched before every call.
                skip_key = (base_url, model)
                _custom_ctx_skip_until.pop(skip_key, None)
                _custom_ctx_skip_until[skip_key] = math.inf
                while len(_custom_ctx_skip_until) > _CUSTOM_CTX_MAX_SKIPS:
                    _custom_ctx_skip_until.pop(next(iter(_custom_ctx_skip_until)))
        return result
    except Exception:
        with _custom_ctx_lock:
            skip_key = (base_url, model)
            _custom_ctx_skip_until.pop(skip_key, None)
            _custom_ctx_skip_until[skip_key] = (
                time.monotonic() + _CUSTOM_CTX_FAILURE_RETRY_S
            )
            while len(_custom_ctx_skip_until) > _CUSTOM_CTX_MAX_SKIPS:
                _custom_ctx_skip_until.pop(next(iter(_custom_ctx_skip_until)))
        return None


def get_model_context_window(provider: str, model: str,
                              base_url: str = "", api_key: str = "") -> int:
    """Return the TOTAL context window (input + output) for a model.

    Single source of truth for compaction trigger and dynamic max_tokens cap.

    Priority:
      1. Per-model registry (_MODEL_CONTEXT_LIMITS)
      2. Custom provider with base_url: live /v1/models query (cached)
      3. Provider-level PROVIDERS[provider]['context_limit']
      4. Fallback 128000
    """
    # Two candidates: the provider-stripped ID, and — for gateway routes that
    # keep an upstream <vendor>/<model> path (openrouter/, nim/, custom/) — the
    # bare model name.  Without the second, every openrouter/* model fell
    # through to the provider-level 128000 default regardless of its real
    # window: too-late compaction on a 32k model, too-early on a 1M one.
    if provider in ('requesty', 'runcrate'):
        return 32768  # Conservative fallback, not a claimed gateway capability.
    candidates = [bare_model(model)]
    key = lookup_model_key(model)
    if key != candidates[0]:
        candidates.append(key)
    for cand in candidates:
        if cand in _MODEL_CONTEXT_LIMITS:
            return _MODEL_CONTEXT_LIMITS[cand]
        cand_lc = cand.lower()
        for k, v in _MODEL_CONTEXT_LIMITS.items():
            if cand_lc.startswith(k.lower()):
                return v
    if provider == "custom" and base_url:
        live = _fetch_custom_model_limit(base_url, model, api_key)
        if live:
            return live
    # Gateway route whose vendor segment names a provider we know natively
    # ("openrouter/anthropic/claude-…" → anthropic): that vendor's window is a
    # far better estimate than the gateway's one-size-fits-all default, which
    # is necessarily generic across a 400-model catalog.
    upstream = candidates[0]
    vendor = upstream.split("/", 1)[0] if "/" in upstream else ""
    if vendor and vendor != provider:
        vendor_ctx = PROVIDERS.get(vendor, {}).get("context_limit")
        if vendor_ctx:
            return vendor_ctx
    prov_ctx = PROVIDERS.get(provider, {}).get("context_limit")
    if prov_ctx:
        return prov_ctx
    return 128000


def context_window_override(config) -> int:
    """Parse a user-set ``context_window`` from config.

    Returns a positive token count, or 0 when unset/zero/invalid. This is the
    single source of truth for the override so it stays consistent across the
    prompt %/compaction limit (compaction.get_context_limit) AND the per-call
    output-token cap below. A bool (``/config context_window=true``) is rejected
    rather than coerced to 1.
    """
    if not config:
        return 0
    raw = config.get("context_window", 0)
    if isinstance(raw, bool):
        return 0
    try:
        override = int(raw or 0)
    except (TypeError, ValueError):
        return 0
    return override if override > 0 else 0


def dynamic_cap_max_tokens(
    messages: list,
    system,
    tool_schemas,
    ctx_window: int,
    configured: int,
    safety_margin: int = 1024,
) -> int:
    """Cap max_tokens so input + output fits within the model's context window.

    Estimates current prompt size (messages + system + tool schemas) using the
    same chars/2.8 heuristic as compaction.estimate_tokens, then returns
    min(configured, ctx_window - input_estimate - safety_margin).

    Floors at 256 — if even that is infeasible, the caller's compaction layer
    should already have fired; returning a tiny floor lets the API call surface
    a clear error rather than silently sending an oversized request.
    """
    from jjkingcode.core import compaction  # local import: compaction imports providers, avoid cycle
    msg_tok = compaction.estimate_tokens(messages or [])
    sys_tok = 0
    if isinstance(system, str):
        sys_tok = int(len(system) / 2.8 * 1.1)
    elif isinstance(system, list):
        for block in system:
            if isinstance(block, dict):
                txt = block.get("text") or block.get("content") or ""
                if isinstance(txt, str):
                    sys_tok += int(len(txt) / 2.8 * 1.1)
            elif isinstance(block, str):
                sys_tok += int(len(block) / 2.8 * 1.1)
    tool_tok = 0
    if tool_schemas:
        try:
            tool_tok = int(len(json.dumps(tool_schemas)) / 2.8 * 1.1)
        except Exception:
            tool_tok = 0
    input_est = msg_tok + sys_tok + tool_tok
    headroom = ctx_window - input_est - safety_margin
    if headroom < 256:
        return 256
    return min(configured, headroom)


def configured_model_limits(config: dict, model: str) -> dict:
    """User declarations override only this complete ID; remote fields may be absent."""
    provider = detect_provider(model)
    limits = {}
    if provider in ('requesty', 'runcrate'):
        from jjkingcode.core.gateway_models import cached_limits
        limits = cached_limits(config.get('_authenticated_user_id', 'local'), provider,
                               get_api_key(provider, config), bare_model(model))
    return {**limits, **config.get('model_limits', {}).get(model, {})}


def resolve_max_tokens(config: dict, provider: str, model: str,
                       base_url: str = "", api_key: str = "") -> int | None:
    """Return the effective max_tokens to use, auto-capping to the model's limit.

    Priority:
      1. Per-model hard limit from _MODEL_OUTPUT_LIMITS (known models)
      2. For 'custom' provider: query /v1/models for max_model_len
      3. Provider-level context_limit from PROVIDERS registry
      4. User's configured value unchanged (no cap available)

    Always respects the user's configured value as an upper bound — never
    increases it beyond what was requested.
    """
    requested = config.get("max_tokens")
    if not requested:
        return None  # let the caller use its own default

    full_model = config.get('_budget_model') or config.get('model') or f'{provider}/{model}'
    limits = configured_model_limits(config, full_model)
    if limits.get('max_output_tokens'):
        return min(requested, limits['max_output_tokens'])
    if provider in ('requesty', 'runcrate'):
        return min(requested, 4096)

    # 1. Known per-model limit
    bare = bare_model(model)
    known = _MODEL_OUTPUT_LIMITS.get(bare)
    if known:
        return min(requested, known)

    # 2. Custom endpoint: query /v1/models
    if provider == "custom" and base_url:
        ctx_limit = _fetch_custom_model_limit(base_url, model, api_key)
        if ctx_limit:
            # Reserve 256 tokens so max_tokens never equals max_model_len exactly
            # (vLLM rejects max_tokens == max_model_len in some versions)
            safe = max(256, ctx_limit - 256)
            return min(requested, safe)

    # 3. Provider-level context limit (conservative: cap output to 1/2 context)
    prov_ctx = PROVIDERS.get(provider, {}).get("context_limit")
    if prov_ctx:
        cap = prov_ctx // 2
        return min(requested, cap)

    return requested


def get_api_key(provider_name: str, config: dict) -> str:
    prov = PROVIDERS.get(provider_name, {})
    # 1. Check config dict (e.g. config["kimi_api_key"])
    cfg_key = config.get(f"{provider_name}_api_key", "")
    if cfg_key:
        return cfg_key
    # Web UI runtime uses Web credentials strictly (no env/disk fallback).
    if config.get("_command_surface") == "web":
        if prov.get("api_key_env") is None:
            return prov.get("api_key", "")
        return ""
    # 2. Check env var
    env_var = prov.get("api_key_env")
    if env_var:
        import os
        val = os.environ.get(env_var, "")
        if val:
            return val
    # 3. Fallback: check ~/.jjkingcode/config.json
    try:
        from jjkingcode.common.config import load_config
        disk_cfg = load_config()
        disk_key = disk_cfg.get(f"{provider_name}_api_key", "")
        if disk_key:
            return disk_key
    except Exception:
        pass
    # 4. Hardcoded (for local providers)
    return prov.get("api_key", "")


def calc_cost(model: str, in_tok: int, out_tok: int,
              cache_read_tok: int = 0, cache_write_tok: int = 0) -> float:
    """Estimate USD cost. Anthropic reports cached tokens separately from
    input_tokens, priced at 0.1x (read) / 1.25x (write) of the input rate —
    omitting them would silently under-report spend once prompt caching is
    active."""
    # Try the provider-stripped ID first ("meta/llama-3.3-70b-instruct" for
    # nim/), then the bare model name — the latter is what prices gateway
    # routes like openrouter/deepseek/deepseek-v4-flash, which would otherwise
    # report $0.00 and sail straight past the cost budget in
    # quota.record_usage.
    ic, oc = COSTS.get(bare_model(model)) or COSTS.get(lookup_model_key(model), (0.0, 0.0))
    cache = (cache_read_tok * 0.1 + cache_write_tok * 1.25) * ic
    return (in_tok * ic + out_tok * oc + cache) / 1_000_000


# ── Native tool-call format interceptors ──────────────────────────────────
#
# Some models (Gemma 3/4, Mistral, …) emit their NATIVE tool-call format
# even when the OpenAI-compatible API specifies tools via JSON schemas.
# vLLM can parse some of these via `--tool-call-parser <name>`, but only
# `hermes`, `mistral`, `llama3_json`, `granite`, `pythonic`, `phi4_mini_json`,
# and `deepseek_v3` are supported. Gemma has no parser.
#
# When the parser doesn't recognise the format, raw markers like
# `<|tool_call>call:Foo{"x":1}<tool_call|>` end up in `delta.content` and
# stream straight to the user as garbage text — and the model's intended
# tool call never fires.
#
# The interceptor below detects native tool-call markers in the streamed
# text, switches into "buffer" mode (stops yielding TextChunks), and at
# end-of-stream parses the buffered content into proper tool_calls. The
# user sees a brief pause instead of malformed XML-ish gibberish.
#
# Add a new format: extend `_NATIVE_TOOL_OPENERS` and write a parser
# branch in `_extract_native_tool_calls`.

_NATIVE_TOOL_OPENERS = (
    "<|tool_call|>",   # Gemma official
    "<|tool_call>",    # Gemma 4 variant seen in the wild (asymmetric)
    "<tool_call>",     # Hermes/Qwen (parsed by vLLM, but covered as fallback)
    "[TOOL_CALLS]",    # Mistral
)
_MAX_NATIVE_OPENER_LEN = max(len(o) for o in _NATIVE_TOOL_OPENERS)


def _scan_native_opener(marker_tail: str, new: str) -> tuple[str | None, str | None, str]:
    """Scan `marker_tail + new` for a native tool opener in O(len(new)) time.

    Returns (emit_text, buffered_start, next_tail). When buffered_start is not
    None, the caller should transition into native_tool_buffering.
    """
    overlap_len = len(marker_tail)
    probe = marker_tail + new
    marker_idx = _find_native_tool_marker(probe)
    if marker_idx is not None:
        split = max(0, marker_idx - overlap_len)
        emit = new[:split] if split > 0 else None
        buf_start = marker_tail[marker_idx:] + new if marker_idx < overlap_len else new[split:]
        return emit, buf_start, ""
    next_tail = probe[-(_MAX_NATIVE_OPENER_LEN - 1):] if _MAX_NATIVE_OPENER_LEN > 1 else ""
    return new, None, next_tail

_GEMMA_QUOTE_TOKEN_FIXES = (
    ("<|\"|>", '"'),
    ("<|'|>", "'"),
)

_NATIVE_FORMAT_V1 = re.compile(
    r"<\|?tool_call\|?>\s*(\{.*?\})\s*<\|?(?:end_)?(?:/)?tool_call\|?>",
    re.DOTALL,
)
# Format 2: <|tool_call>call:NAME{json}<tool_call|>
_NATIVE_FORMAT_V2 = re.compile(
    r"<\|?tool_call\|?>\s*call:\s*(\w+)\s*(\{.*?\})\s*<\|?(?:end_)?(?:/)?tool_call\|?>",
    re.DOTALL,
)
_NATIVE_FORMAT_MISTRAL = re.compile(
    r"\[TOOL_CALLS\]\s*(\[.*?\])",
    re.DOTALL,
)


def _find_native_tool_marker(text: str) -> int | None:
    """Return earliest index of a native tool-call opener, or None."""
    earliest = None
    for opener in _NATIVE_TOOL_OPENERS:
        idx = text.find(opener)
        if idx != -1 and (earliest is None or idx < earliest):
            earliest = idx
    return earliest


def _extract_native_tool_calls(buf: str) -> list[dict]:
    """Parse buffered text into a list of {id, name, input} tool-call dicts.

    Tries multiple formats in order. Returns [] if none matched.
    """
    if not buf:
        return []

    # Normalise quote-escapes Gemma sometimes emits inside its native format
    for tok, repl in _GEMMA_QUOTE_TOKEN_FIXES:
        buf = buf.replace(tok, repl)

    out: list[dict] = []

    # Format 2 first (more specific — has explicit name)
    for _, m in enumerate(_NATIVE_FORMAT_V2.finditer(buf)):
        name, body = m.group(1), m.group(2)
        try:
            args = json.loads(body)
            if not isinstance(args, dict):
                args = {"_raw": body}
        except json.JSONDecodeError:
            args = {"_raw": body}
        out.append({"id": f"native_call_{len(out)}", "name": name, "input": args})

    # Format 1: JSON envelope with `name` + `arguments`
    if not out:
        for m in _NATIVE_FORMAT_V1.finditer(buf):
            try:
                parsed = json.loads(m.group(1))
                if isinstance(parsed, dict):
                    name = parsed.get("name") or parsed.get("function") or ""
                    args = parsed.get("arguments") or parsed.get("args") or {}
                    if name:
                        if not isinstance(args, dict):
                            args = {"_raw": str(args)}
                        out.append({
                            "id": f"native_call_{len(out)}",
                            "name": name, "input": args,
                        })
            except json.JSONDecodeError:
                continue

    # Mistral [TOOL_CALLS] format
    if not out:
        for m in _NATIVE_FORMAT_MISTRAL.finditer(buf):
            try:
                arr = json.loads(m.group(1))
                if isinstance(arr, list):
                    for item in arr:
                        if isinstance(item, dict):
                            name = item.get("name") or ""
                            args = item.get("arguments") or {}
                            if name:
                                if not isinstance(args, dict):
                                    args = {"_raw": str(args)}
                                out.append({
                                    "id": f"native_call_{len(out)}",
                                    "name": name, "input": args,
                                })
            except json.JSONDecodeError:
                continue

    return out


# Format 3: Gemma 4 channel-tagged tool intent — surfaced in streamed
# text when vLLM's hermes parser ate the `<|tool_call|>` opener but
# left fragments behind. Patterns we've seen in the wild:
#   `<|channel|>commentary to=WebSearch <|message|>{"query":"x"}<|im_end|>`
#   `<|channel|>commentary tool=WebSearch <|message|>{...}<|im_end|>`
#   `<|channel|>thought<|channel|> ... call:WebSearch{"query":"x"}`
_GEMMA_CHANNEL_RE = re.compile(
    r"<\|?channel\|?>\s*\w+\s+(?:to|tool|name)\s*=\s*(\w+)\s*"
    r"<\|?message\|?>\s*(\{.*?\})",
    re.DOTALL,
)
_GEMMA_LOOSE_CALL_RE = re.compile(
    r"\bcall\s*:\s*(\w+)\s*(\{.*?\})",
    re.DOTALL,
)
# Asymmetric Gemma 4 form without `call:` prefix:
#   `<|tool_call>WebSearch{"query":"x"}<tool_call|>`
_GEMMA_INLINE_NAME_RE = re.compile(
    r"<\|?tool_call\|?>\s*(\w+)\s*(\{.*?\})\s*<\|?(?:end_)?(?:/)?tool_call\|?>",
    re.DOTALL,
)


_RECOVER_SCAN_MAX_CHARS = 32_000


def _recover_args_from_text(text: str, tool_name: str) -> dict | None:
    """Last-ditch recovery: when vLLM emits a tool_call with name but
    empty arguments, scan the surrounding streamed text for the
    matching Gemma-style channel/message or `call:NAME{json}` pair
    and return parsed args. Returns None if nothing recoverable.

    Used only when the primary parse path produced empty `input`.
    The scan window is capped to the last `_RECOVER_SCAN_MAX_CHARS` of text;
    tool-call markers always appear near the end of the buffer and scanning
    a 200KB conversation is a per-call O(n) hot spot.
    """
    if not text or not tool_name:
        return None

    if len(text) > _RECOVER_SCAN_MAX_CHARS:
        text = text[-_RECOVER_SCAN_MAX_CHARS:]

    for tok, repl in _GEMMA_QUOTE_TOKEN_FIXES:
        text = text.replace(tok, repl)

    # Try channel-tagged form first.
    for m in _GEMMA_CHANNEL_RE.finditer(text):
        if m.group(1) == tool_name:
            try:
                args = json.loads(m.group(2))
                if isinstance(args, dict) and args:
                    return args
            except json.JSONDecodeError:
                continue

    # Try loose `call:NAME{json}` form.
    for m in _GEMMA_LOOSE_CALL_RE.finditer(text):
        if m.group(1) == tool_name:
            try:
                args = json.loads(m.group(2))
                if isinstance(args, dict) and args:
                    return args
            except json.JSONDecodeError:
                continue

    # Try asymmetric inline-name form: `<|tool_call>NAME{json}<tool_call|>`.
    for m in _GEMMA_INLINE_NAME_RE.finditer(text):
        if m.group(1) == tool_name:
            try:
                args = json.loads(m.group(2))
                if isinstance(args, dict) and args:
                    return args
            except json.JSONDecodeError:
                continue

    # Try the native-format extractors (handles `<|tool_call|>...`).
    native = _extract_native_tool_calls(text)
    for nc in native:
        if nc.get("name") == tool_name and nc.get("input"):
            inp = nc["input"]
            if isinstance(inp, dict) and inp and "_raw" not in inp:
                return inp
    return None


# ── Tool schema conversion ─────────────────────────────────────────────────

def tools_to_openai(tool_schemas: list) -> list:
    """Convert Anthropic-style tool schemas to OpenAI function-calling format."""
    return [
        {
            "type": "function",
            "function": {
                "name":        t["name"],
                "description": t["description"],
                "parameters":  t["input_schema"],
            },
        }
        for t in tool_schemas
    ]


# ── Message format conversion ──────────────────────────────────────────────
#
# Internal "neutral" message format:
#   {"role": "user",      "content": "text"}
#   {"role": "assistant", "content": "text", "tool_calls": [
#       {"id": "...", "name": "...", "input": {...}}
#   ]}
#   {"role": "tool", "tool_call_id": "...", "name": "...", "content": "..."}

def messages_to_anthropic(messages: list) -> list:
    """Convert neutral messages → Anthropic API format."""
    result = []
    i = 0
    while i < len(messages):
        m = messages[i]
        role = m["role"]

        if role == "user":
            images = m.get("images")
            if images:
                blocks = [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": img_b64,
                        },
                    }
                    for img_b64 in images
                ]
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                result.append({"role": "user", "content": blocks})
            else:
                result.append({"role": "user", "content": m["content"]})
            i += 1

        elif role == "assistant":
            blocks = []
            # Anthropic adaptive/extended thinking requires unmodified thinking
            # and redacted_thinking blocks before text/tool_use on tool turns.
            for tb in m.get("thinking_blocks", ()) or ():
                if isinstance(tb, dict) and tb.get("type") in ("thinking", "redacted_thinking"):
                    blocks.append(tb)
            text = m.get("content", "")
            if text:
                blocks.append({"type": "text", "text": text})
            for tc in m.get("tool_calls", []):
                blocks.append({
                    "type":  "tool_use",
                    "id":    tc["id"],
                    "name":  tc["name"],
                    "input": tc["input"],
                })
            result.append({"role": "assistant", "content": blocks})
            i += 1

        elif role == "tool":
            # Collect consecutive tool results into one user message
            tool_blocks = []
            while i < len(messages) and messages[i]["role"] == "tool":
                t = messages[i]
                tool_blocks.append({
                    "type":        "tool_result",
                    "tool_use_id": t["tool_call_id"],
                    "content":     t["content"],
                })
                i += 1
            result.append({"role": "user", "content": tool_blocks})

        else:
            i += 1

    return result


def messages_to_openai(
    messages: list,
    ollama_native_images: bool = False,
    audio_data_uri: bool = False,
) -> list:
    """Convert neutral messages → OpenAI API format.

    Args:
        ollama_native_images: if True, forward the 'images' list in user messages
                              using Ollama's /api/chat native format (a bare base64
                              list on the message object).  Set this only when
                              targeting the Ollama backend.
                              If False (default), images are converted to the
                              OpenAI/Gemini multipart ``image_url`` format so they
                              reach vision-capable cloud models correctly.
        audio_data_uri: if True, encode `input_audio.data` as a data URI
                        (required by DashScope Qwen-Omni OpenAI-compat mode).
    """
    result = []
    for m in messages:
        role = m["role"]

        if role == "user":
            content = m["content"]
            images = m.get("images") or []
            audios = m.get("audios") or []
            if ollama_native_images and images and not audios:
                # Ollama /api/chat native: bare base64 list on the message
                msg_out = {"role": "user", "content": content, "images": images}
            elif (not ollama_native_images and images) or audios:
                # OpenAI / Gemini / Qwen-Omni multipart format
                parts = [{"type": "text", "text": content}]
                if not ollama_native_images:
                    for img_b64 in images:
                        parts.append({
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                        })
                for aud in audios:
                    if isinstance(aud, dict):
                        aud_fmt = str(aud.get("format") or "mp3").lower()
                        aud_data = str(aud.get("data") or "")
                    else:
                        aud_fmt = "mp3"
                        aud_data = str(aud or "")
                    if not aud_data:
                        continue
                    if audio_data_uri and not aud_data.startswith("data:"):
                        aud_data = f"data:audio/{aud_fmt};base64,{aud_data}"
                    parts.append({
                        "type": "input_audio",
                        "input_audio": {"data": aud_data, "format": aud_fmt},
                    })
                msg_out = {"role": "user", "content": parts}
            else:
                msg_out = {"role": "user", "content": content}
            result.append(msg_out)

        elif role == "assistant":
            # Use "" rather than None for the all-tool-calls case: Ollama's
            # OpenAI-compat endpoint rejects content: null with
            # `invalid message content type: <nil>` (issue #71). Empty string
            # is accepted by every OpenAI-compat backend we target.
            msg: dict = {"role": "assistant", "content": m.get("content") or ""}
            tcs = m.get("tool_calls", [])
            if tcs:
                msg["tool_calls"] = []
                for tc in tcs:
                    tc_msg = {
                        "id":   tc["id"],
                        "type": "function",
                        "function": {
                            "name":      tc["name"],
                            "arguments": json.dumps(tc["input"], ensure_ascii=False),
                        },
                    }
                    # Pass through provider-specific fields (e.g. Gemini thought_signature)
                    if tc.get("extra_content"):
                        tc_msg["extra_content"] = tc["extra_content"]
                    msg["tool_calls"].append(tc_msg)
                # DeepSeek v4 spec: when an assistant turn carries tool_calls,
                # its `reasoning_content` must be echoed back on subsequent
                # requests.  Benign for other OpenAI-compat providers — they
                # ignore unknown fields.
                rc = m.get("reasoning_content")
                if rc:
                    msg["reasoning_content"] = rc
            result.append(msg)

        elif role == "tool":
            result.append({
                "role":         "tool",
                "tool_call_id": m["tool_call_id"],
                "content":      m["content"],
            })

    return result


# ── Streaming adapters ─────────────────────────────────────────────────────

class TextChunk:
    def __init__(self, text): self.text = text

class ThinkingChunk:
    def __init__(self, text): self.text = text

class AssistantTurn:
    """Completed assistant turn with text + tool_calls.

    ``reasoning_content`` carries model-emitted chain-of-thought surfaced via an
    OpenAI-compat ``delta.reasoning_content`` field (DeepSeek v4, Kimi K2
    Thinking, GLM-4.6, etc.).  DeepSeek v4 requires it to be echoed back when
    the assistant turn contains tool_calls; see ``messages_to_openai``.
    """
    def __init__(self, text, tool_calls, in_tokens, out_tokens,
                 cache_read_tokens=0, cache_write_tokens=0,
                 reasoning_content="", thinking_blocks=None):
        self.text                 = text
        self.tool_calls           = tool_calls   # list of {id, name, input}
        self.in_tokens            = in_tokens
        self.out_tokens           = out_tokens
        self.cache_read_tokens    = cache_read_tokens
        self.cache_write_tokens = cache_write_tokens
        self.reasoning_content    = reasoning_content
        self.thinking_blocks      = thinking_blocks


# ── SDK client reuse ───────────────────────────────────────────────────────
# One client per (endpoint, key, pid) instead of one per request: keeps the
# underlying httpx connection pool alive across the 5-50 stream() calls of a
# single tool loop (each fresh client pays a new TCP+TLS handshake). The pid
# is part of the key because pooled connections do not survive fork (the
# daemon runs subprocess workers). Clients are thread-safe; the lock only
# guards get-or-create.

_CLIENT_CACHE: dict[tuple, object] = {}
_CLIENT_LEASES: dict[tuple, int] = {}   # key → number of in-flight streams
_CLIENT_CACHE_LOCK = threading.Lock()
# Rotating keys/endpoints in a long-lived daemon would otherwise accumulate
# clients (each holding an open httpx connection pool). Past this cap the
# least-recently-used IDLE entry is closed and evicted; entries with live
# leases are never evicted, so an in-flight stream can't have its pool
# closed underneath it — the cap is soft while every client is busy.
_CLIENT_CACHE_MAX = 8


def _close_quietly(client) -> None:
    """Best-effort close of an SDK client's underlying connection pool."""
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _evict_idle_clients_locked(exclude_key: tuple | None = None) -> list[object]:
    """Evict least-recently-used idle clients until the soft cap is met.

    Caller must hold ``_CLIENT_CACHE_LOCK``.  A client with a positive lease
    is actively streaming and must remain in the cache; if every entry is
    leased, the cap stays soft until a later release.  The just-created key
    is excluded while it is being leased so a concurrent cache miss cannot
    evict the client about to be returned.
    """
    evicted: list[object] = []
    while len(_CLIENT_CACHE) > _CLIENT_CACHE_MAX:
        for key in list(_CLIENT_CACHE):
            if key != exclude_key and _CLIENT_LEASES.get(key, 0) == 0:
                evicted.append(_CLIENT_CACHE.pop(key))
                break
        else:
            break  # every cached client is in flight; keep the cap soft
    return evicted


def _client_cache_clear() -> None:
    """Close and drop all cached SDK clients. Test hook + fork/shutdown
    hygiene ONLY — it closes clients regardless of live leases, so never
    call it while streams are in flight.

    close() runs outside the lock — it can do network I/O and must not
    serialize concurrent lease calls.
    """
    with _CLIENT_CACHE_LOCK:
        clients = list(_CLIENT_CACHE.values())
        _CLIENT_CACHE.clear()
        _CLIENT_LEASES.clear()
    for c in clients:
        _close_quietly(c)


def _lease_anthropic_client(api_key: str, base_url: str):
    """Get-or-create a client and take a lease on it. Every lease must be
    paired with _release_anthropic_client (stream_anthropic does this in a
    finally), so eviction can tell idle clients from in-flight ones."""
    import anthropic as _ant
    key = ("anthropic", base_url, api_key, os.getpid())
    evicted: list[object] = []
    with _CLIENT_CACHE_LOCK:
        client = _CLIENT_CACHE.get(key)
        if client is not None:
            # True LRU: a hit moves the key to the end of insertion order.
            _CLIENT_CACHE[key] = _CLIENT_CACHE.pop(key)
        else:
            client = _ant.Anthropic(api_key=api_key, base_url=base_url, max_retries=0)
            _CLIENT_CACHE[key] = client
            evicted = _evict_idle_clients_locked(exclude_key=key)
        _CLIENT_LEASES[key] = _CLIENT_LEASES.get(key, 0) + 1
    for stale in evicted:
        _close_quietly(stale)
    return client


def _release_anthropic_client(api_key: str, base_url: str) -> None:
    """Drop one lease and shrink an earlier soft-cap overflow if possible."""
    key = ("anthropic", base_url, api_key, os.getpid())
    with _CLIENT_CACHE_LOCK:
        n = _CLIENT_LEASES.get(key, 0)
        if n <= 1:
            _CLIENT_LEASES.pop(key, None)
        else:
            _CLIENT_LEASES[key] = n - 1
        # If every client was busy, a prior lease may have legitimately made
        # the cap soft.  Releasing an idle client is the first safe chance to
        # converge back to the configured cap without interrupting a stream.
        evicted = _evict_idle_clients_locked()
    for stale in evicted:
        _close_quietly(stale)


def _lease_openai_client(api_key: str, base_url: str):
    """Get-or-create an OpenAI-compatible client and take a lease on it. Every lease
    must be paired with _release_openai_client (stream_openai_compat does this in a
    finally), so eviction can tell idle clients from in-flight ones."""
    from openai import OpenAI as _OpenAI
    effective_key = api_key or "dummy"
    key = ("openai", base_url, effective_key, os.getpid())
    evicted: list[object] = []
    with _CLIENT_CACHE_LOCK:
        client = _CLIENT_CACHE.get(key)
        if client is not None:
            # True LRU: a hit moves the key to the end of insertion order.
            _CLIENT_CACHE[key] = _CLIENT_CACHE.pop(key)
        else:
            client = _OpenAI(api_key=effective_key, base_url=base_url, max_retries=0)
            _CLIENT_CACHE[key] = client
            evicted = _evict_idle_clients_locked(exclude_key=key)
        _CLIENT_LEASES[key] = _CLIENT_LEASES.get(key, 0) + 1
    for stale in evicted:
        _close_quietly(stale)
    return client


def _release_openai_client(api_key: str, base_url: str) -> None:
    """Drop one lease for an OpenAI-compatible client and evict idle clients if over soft cap."""
    effective_key = api_key or "dummy"
    key = ("openai", base_url, effective_key, os.getpid())
    with _CLIENT_CACHE_LOCK:
        n = _CLIENT_LEASES.get(key, 0)
        if n <= 1:
            _CLIENT_LEASES.pop(key, None)
        else:
            _CLIENT_LEASES[key] = n - 1
        evicted = _evict_idle_clients_locked()
    for stale in evicted:
        _close_quietly(stale)


# ── Anthropic prompt caching ───────────────────────────────────────────────
# cache_control breakpoints let Anthropic reuse the shared request prefix
# (tools → system → history) across the tool loop's sequential calls: reads
# bill at 0.1x input price, writes at 1.25x, so caching pays off from the
# second call on any shared prefix (break-even hit-rate ≈ 22%). Three
# breakpoints of the API's maximum four are used; annotation is strictly
# copy-on-write because tool_schemas aliases the live registry dicts and
# messages aliases the neutral session history.

_CACHE_EPHEMERAL = {"type": "ephemeral"}

# Endpoints whose proxy rejected cache_control with a 400 — disabled for the
# rest of the process so a strict shim degrades to one failed call, not a loop.
_cache_control_disabled: set[str] = set()


def is_prompt_cache_active(config: dict) -> bool:
    """True when the next Anthropic request will actually carry cache_control.

    Single source of truth shared by stream_anthropic (whether to annotate)
    and the agent's quota projection (whether to reserve the 1.25x
    cache-write premium): once a proxy rejection disables an endpoint,
    requests go out raw, and reserving the premium would wrongly pause a
    budget that the real request fits within.
    """
    if not config.get("prompt_cache", True):
        return False
    base_url = config.get("anthropic_endpoint") or "https://api.anthropic.com"
    return base_url not in _cache_control_disabled


def _is_cache_control_rejection(e: Exception) -> bool:
    """True only for a schema-level rejection of the cache_control field.

    Requires BOTH the field name and a 400/invalid-request signal, so a
    transient error whose message merely mentions cache_control (e.g. a
    connection reset mid-request) doesn't permanently disable caching for
    the endpoint — those errors belong to the agent-level retry loop.
    """
    msg = str(e).lower()
    if "cache_control" not in msg:
        return False
    if getattr(e, "status_code", None) == 400:
        return True
    return ("400" in msg
            or "invalid_request" in msg
            or "bad request" in msg
            or "unexpected field" in msg)


# build_system_prompt appends the per-run environment block (date / cwd /
# git status / recent commits) under this exact header. It is the one span
# of an otherwise-static system prompt that is regenerated every turn and
# mutates as the agent edits files. Anthropic caches by prefix, so a single
# breakpoint at the END of the whole system string is invalidated across
# turns the moment git status changes — dragging the large, static base
# prompt down with it (within-turn caching is unaffected because the prompt
# is frozen for the turn; the loss is purely turn-to-turn). Placing the
# breakpoint on the stable span that PRECEDES this marker keeps the base
# prompt cacheable turn-to-turn; the volatile remainder rides along without
# its own breakpoint (still covered by the trailing message breakpoint
# within a turn). Absent the marker (e.g. the autonomous agent-runner's
# custom prompt), the whole block is cached as before.
_ENV_BLOCK_MARKER = "\n# Environment\n"


def _split_system_for_cache(system: str) -> list:
    """Split the system prompt so the cache breakpoint lands on the stable
    span before the volatile environment block. The returned text blocks
    concatenate to ``system`` byte-for-byte, so the model sees identical
    content — this is purely a caching-boundary change, not a prompt change.
    """
    idx = system.find(_ENV_BLOCK_MARKER)
    if idx <= 0:
        # No volatile block found (or it is the whole prompt) — cache it whole.
        return [{"type": "text", "text": system,
                 "cache_control": dict(_CACHE_EPHEMERAL)}]
    return [
        {"type": "text", "text": system[:idx],
         "cache_control": dict(_CACHE_EPHEMERAL)},
        {"type": "text", "text": system[idx:]},   # volatile tail: no breakpoint
    ]


def _apply_anthropic_cache_control(kwargs: dict) -> dict:
    """Return a copy of the request kwargs with ≤3 cache_control breakpoints:
    last tool schema, stable system span, last content block of the final
    message. Never mutates the input structures. Unexpected shapes skip their
    breakpoint rather than raise."""
    out = dict(kwargs)

    tools = out.get("tools")
    if tools:
        out["tools"] = [*tools[:-1],
                        {**tools[-1], "cache_control": dict(_CACHE_EPHEMERAL)}]

    system = out.get("system")
    if isinstance(system, str) and system:
        out["system"] = _split_system_for_cache(system)

    msgs = out.get("messages")
    if msgs:
        last = msgs[-1]
        content = last.get("content")
        if isinstance(content, str) and content:
            new_last = {**last, "content": [
                {"type": "text", "text": content,
                 "cache_control": dict(_CACHE_EPHEMERAL)}]}
            out["messages"] = [*msgs[:-1], new_last]
        elif isinstance(content, list) and content and isinstance(content[-1], dict):
            new_block = {**content[-1], "cache_control": dict(_CACHE_EPHEMERAL)}
            new_last = {**last, "content": [*content[:-1], new_block]}
            out["messages"] = [*msgs[:-1], new_last]

    return out


@accounted_adapter('anthropic')
def stream_anthropic(
    api_key: str,
    model: str,
    system: str,
    messages: list,
    tool_schemas: list,
    config: dict,
) -> Generator:
    """Stream from Anthropic API. Yields TextChunk/ThinkingChunk, then AssistantTurn."""
    base_url = config.get("anthropic_endpoint") or "https://api.anthropic.com"

    _mt = resolve_max_tokens(config, "anthropic", model) or 8192
    # Per-call dynamic cap: shrink max_tokens when the current prompt is already
    # large, so input + output never exceeds the model's context window.
    _ctx_window = get_model_context_window("anthropic", model)
    _ov = context_window_override(config)
    if _ov:
        _ctx_window = _ov
    _mt = dynamic_cap_max_tokens(messages, system, tool_schemas, _ctx_window, _mt)
    kwargs = {
        "model":      model,
        "max_tokens": _mt,
        "system":     system,
        "messages":   messages_to_anthropic(messages),
        "tools":      [] if config.get('no_tools') else tool_schemas,
    }
    from jjkingcode.core.thinking_capabilities import apply_anthropic_thinking_params
    apply_anthropic_thinking_params(
        kwargs,
        config,
        max_tokens=_mt,
        model=model,
        endpoint=base_url,
    )

    use_cache = is_prompt_cache_active(config)
    attempts = ([_apply_anthropic_cache_control(kwargs), kwargs]
                if use_cache else [kwargs])

    # Leased only once the request is fully built: everything above can raise
    # (malformed history in messages_to_anthropic, token estimation), and a
    # raise between lease and try would skip the finally, wedging the lease
    # count so eviction treats this client as in-flight forever.
    client = _lease_anthropic_client(api_key, base_url)
    try:
        for attempt_idx, call_kwargs in enumerate(attempts):
            tool_calls = []
            text_parts = []
            yielded = False

            try:
                config['_request_budget'].start(call_kwargs, cache=use_cache and attempt_idx == 0)
                with client.messages.stream(**call_kwargs) as stream:
                    config['_request_budget'].response_started = True
                    for event in stream:
                        etype = getattr(event, "type", None)
                        if etype == "content_block_delta":
                            delta = event.delta
                            dtype = getattr(delta, "type", None)
                            if dtype == "text_delta":
                                text_parts.append(delta.text)
                                yielded = True
                                yield TextChunk(delta.text)
                            elif dtype == "thinking_delta":
                                yielded = True
                                yield ThinkingChunk(delta.thinking)

                    final = stream.get_final_message()
                    thinking_blocks = []
                    for block in final.content:
                        if block.type == "tool_use":
                            tool_calls.append({
                                "id":    block.id,
                                "name":  block.name,
                                "input": block.input,
                            })
                        elif block.type == "thinking":
                            tb_entry = {
                                "type": "thinking",
                                "thinking": getattr(block, "thinking", "") or "",
                            }
                            sig = getattr(block, "signature", None)
                            if sig is not None:
                                tb_entry["signature"] = sig
                            thinking_blocks.append(tb_entry)
                        elif block.type == "redacted_thinking":
                            data = getattr(block, "data", None)
                            if data is not None:
                                thinking_blocks.append({
                                    "type": "redacted_thinking",
                                    "data": data,
                                })

                    cache_r, cache_w = _anthropic_cache_tokens(final.usage)
                    config['_request_budget'].usage_received = True
                    yield AssistantTurn(
                        "".join(text_parts), tool_calls,
                        final.usage.input_tokens,
                        final.usage.output_tokens,
                        cache_read_tokens=cache_r,
                        cache_write_tokens=cache_w,
                        thinking_blocks=thinking_blocks or None,
                    )
                return

            except Exception as e:
                # A proxy that doesn't understand cache_control rejects the
                # request up front (400 naming the field, before any event is
                # streamed). Retry once without breakpoints and disable caching
                # for this endpoint so subsequent calls skip the failed attempt.
                # Never retry after events were yielded — that would duplicate
                # streamed text.
                if (attempt_idx == 0 and len(attempts) > 1 and not yielded
                        and _is_cache_control_rejection(e)):
                    config['_request_budget'].reject(e)
                    _cache_control_disabled.add(base_url)
                    from jjkingcode.common import logging_utils as _log
                    _log.warn("prompt_cache_rejected")
                    continue
                raise
    finally:
        # Paired with _lease_anthropic_client above; runs when the generator
        # finishes, raises, or is abandoned, so eviction can trust the count.
        _release_anthropic_client(api_key, base_url)


def _anthropic_cache_tokens(usage) -> tuple[int, int]:
    """Extract (cache_read, cache_write) token counts from an Anthropic usage object.

    Returns (0, 0) if the fields are missing -- older Anthropic SDKs, non-cached
    calls and most downstream wrappers (e.g. Bedrock over litellm) all fall
    through to this default rather than raising AttributeError.
    """
    read  = getattr(usage, "cache_read_input_tokens", 0) or 0
    write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    return int(read), int(write)


def _openai_cached_read_tokens(usage) -> int:
    """Extract the OpenAI-compatible cached read-token count.

    OpenAI-compatible providers surface cache hits as
    `usage.prompt_tokens_details.cached_tokens`; there is no separate
    "cache creation" counter in the OpenAI schema (caching is implicit on
    their side), so the write-side is always 0 for this family of providers.
    """
    details = getattr(usage, "prompt_tokens_details", None)
    if details is None:
        return 0
    return int(getattr(details, "cached_tokens", 0) or 0)


def _extract_openai_reasoning_delta(delta) -> str:
    """Extract streamed thinking text across OpenAI-compatible dialects."""
    rc = getattr(delta, "reasoning_content", None)
    if isinstance(rc, str) and rc:
        return rc
    r = getattr(delta, "reasoning", None)
    if isinstance(r, str) and r:
        return r
    details = getattr(delta, "reasoning_details", None)
    if isinstance(details, list):
        parts = []
        for item in details:
            if isinstance(item, dict):
                txt = item.get("text") or item.get("summary")
            else:
                txt = getattr(item, "text", None) or getattr(item, "summary", None)
            if isinstance(txt, str) and txt:
                parts.append(txt)
        if parts:
            return "".join(parts)
    extra = getattr(delta, "extra_content", None)
    if isinstance(extra, dict):
        google = extra.get("google")
        if isinstance(google, dict):
            thought = google.get("thought")
            if isinstance(thought, str) and thought:
                return thought
    return ""


def _append_tool_deltas(buffer: dict, calls) -> None:
    for call in calls:
        index = getattr(call, "index", None) or 0
        if index not in buffer:
            buffer[index] = {"id": "", "name_parts": [], "args_parts": []}
        slot = buffer[index]
        if getattr(call, "id", None):
            slot["id"] = call.id
        fn = getattr(call, "function", None)
        if getattr(fn, "name", None):
            slot["name_parts"].append(fn.name)
        if getattr(fn, "arguments", None):
            slot["args_parts"].append(fn.arguments)
        if getattr(call, "extra_content", None):
            slot["extra_content"] = call.extra_content


def _finish_tool_deltas(buffer: dict, *, text: str = "", native: str = "") -> list[dict]:
    calls = []
    recovery_text = None
    for index, slot in sorted(buffer.items()):
        name = "".join(slot["name_parts"])
        if not name:
            continue
        raw = "".join(slot["args_parts"])
        try:
            params = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            params = None
        if not isinstance(params, dict):
            params = {"_raw": raw}
        # Some compatible parsers leave the arguments in a native text envelope.
        if (not params or params.keys() == {"_raw"}) and (text or native):
            if recovery_text is None:
                recovery_text = text + native
            params = _recover_args_from_text(recovery_text, name) or params
        call = {"id": slot["id"] or f"call_{index}", "name": name, "input": params}
        if slot.get("extra_content"):
            call["extra_content"] = slot["extra_content"]
        calls.append(call)
    return calls


@accounted_adapter('openai')
def stream_openai_compat(
    api_key: str,
    base_url: str,
    model: str,
    system: str,
    messages: list,
    tool_schemas: list,
    config: dict,
) -> Generator:
    """Stream from any OpenAI-compatible API. Yields TextChunk, then AssistantTurn."""
    _prov = config.get("_provider_name") or detect_provider(model)
    _audio_data_uri = False
    if any(isinstance(m, dict) and m.get("audios") for m in messages):
        from jjkingcode.core.audio_capabilities import audio_capability
        _audio_data_uri = bool(
            audio_capability({**config, "_provider_name": _prov, "model": model, "api_base": base_url}).data_uri
        )
    oai_messages = [{"role": "system", "content": system}] + messages_to_openai(
        messages,
        audio_data_uri=_audio_data_uri,
    )

    kwargs: dict = {
        "model":    model,
        "messages": oai_messages,
        "stream":   True,
    }

    # Pass num_ctx for known Ollama/LM Studio ports only — avoids matching other local servers (e.g. vLLM on :8000)
    _is_local_ollama = "11434" in base_url
    _is_lmstudio     = "1234" in base_url and ("lmstudio" in base_url or "localhost" in base_url or "127.0.0.1" in base_url)
    if _is_local_ollama or _is_lmstudio:
        prov = detect_provider(model)
        ctx_limit = PROVIDERS.get(prov if prov in ("ollama", "lmstudio") else "ollama", {}).get("context_limit", 128000)
        kwargs["extra_body"] = {"options": {"num_ctx": ctx_limit}}

    if tool_schemas and not config.get("no_tools"):
        kwargs["tools"] = tools_to_openai(tool_schemas)
        # "auto" requires vLLM --enable-auto-tool-choice; omit if server doesn't support it
        if not config.get("disable_tool_choice"):
            kwargs["tool_choice"] = "auto"
    # OpenRouter: forward pinned provider routing (order / quantizations) as a
    # request-body element so the model field stays a real OpenRouter model ID.
    _or_prov = config.get("_openrouter_provider")
    if _or_prov:
        kwargs.setdefault("extra_body", {})["provider"] = _or_prov
    # See stream() for why `_provider_name` is consulted before `detect_provider`.

    from jjkingcode.core.thinking_capabilities import apply_openai_compat_thinking_params
    apply_openai_compat_thinking_params(
        kwargs,
        config,
        provider=_prov,
        model=model,
        endpoint=base_url,
    )
    _effective_mt = resolve_max_tokens(config, _prov, model, base_url, api_key)
    if _effective_mt:
        # Further cap by provider-level max_completion_tokens if present
        prov_cap = PROVIDERS.get(_prov, {}).get("max_completion_tokens")
        val = min(_effective_mt, prov_cap) if prov_cap else _effective_mt
        # Per-call dynamic cap: shrink based on current prompt size so input +
        # output never overflows the real context window. Critical for 32k
        # local models (qwen2.5, mistral) where the static cap alone is not
        # enough — input grows turn-by-turn.
        _ctx_window = get_model_context_window(_prov, model, base_url, api_key)
        _ov = context_window_override(config)
        if _ov:
            _ctx_window = _ov
        # Pass the system prompt as a single-element list so dynamic_cap counts it.
        val = dynamic_cap_max_tokens(messages, system, kwargs.get("tools"), _ctx_window, val)
        # Newer OpenAI models (o1/o3/o4/gpt-5 family) dropped max_tokens in favour of
        # max_completion_tokens.  Use max_completion_tokens for the openai provider so
        # all current and future OpenAI models work without per-model special-casing.
        # All other OpenAI-compatible providers (Ollama, vLLM, Gemini, etc.) still
        # accept max_tokens, so we keep the old key for them.
        if _prov == "openai":
            kwargs["max_completion_tokens"] = val
        else:
            kwargs["max_tokens"] = val

    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_buf: dict = {}   # index → {id, name_parts, args_parts, extra_content}
    in_tok = out_tok = 0
    cache_read_tok = cache_write_tok = 0

    # Native tool-call interceptor state — see comments around
    # `_extract_native_tool_calls`. Gemma 4 + vLLM hermes parser is the
    # primary trigger but this catches Mistral [TOOL_CALLS] etc. too.
    native_tool_buffering = False
    native_tool_parts: list[str] = []
    marker_tail = ""

    # Diagnostic: when CC_DEBUG_TOOL_CALLS=1, dump every streamed delta
    # so the user can see what the upstream model server is really sending.
    _debug_tc = os.environ.get("CC_DEBUG_TOOL_CALLS") == "1"
    _debug_file = None
    if _debug_tc:
        import tempfile
        _debug_path = os.environ.get("CC_DEBUG_TOOL_CALLS_PATH") or os.path.join(
            tempfile.gettempdir(), "jjkingcode_tool_call_debug.log"
        )
        try:
            _debug_file = open(_debug_path, "a", encoding="utf-8")
            _debug_file.write(f"\n=== STREAM START model={kwargs.get('model','?')} ts={time.time():.0f} ===\n")
        except Exception:
            _debug_file = None

    stream = None
    client = _lease_openai_client(api_key, base_url)
    try:
        kwargs['stream_options'] = {'include_usage': True}
        config['_request_budget'].start(kwargs, output_key='max_completion_tokens' if _prov == 'openai' else 'max_tokens')
        stream = client.chat.completions.create(**kwargs)
        config['_request_budget'].response_started = True
        finished = False
        for chunk in stream:
            if chunk.choices and getattr(chunk.choices[0], 'finish_reason', None):
                finished = True
            if not chunk.choices:
                # usage-only chunk (some providers send this last)
                if hasattr(chunk, "usage") and chunk.usage:
                    config['_request_budget'].usage_received = True
                    in_tok  = chunk.usage.prompt_tokens
                    out_tok = chunk.usage.completion_tokens
                    cache_read_tok = _openai_cached_read_tokens(chunk.usage) or cache_read_tok
                continue

            choice = chunk.choices[0]
            delta  = choice.delta

            # Surface reasoning deltas across OpenAI-compat providers:
            # - reasoning_content (DeepSeek, Qwen, GLM, Kimi, MiniMax M3.1+, NIM, Requesty)
            # - reasoning (OpenRouter Chat Completions)
            # - reasoning_details (MiniMax M2.5/M2.7 reasoning_split)
            # - extra_content.google.thought (Gemini OpenAI-compat fallback)
            reasoning_delta = _extract_openai_reasoning_delta(delta)
            if reasoning_delta:
                reasoning_parts.append(reasoning_delta)
                yield ThinkingChunk(reasoning_delta)

            if delta.content:
                new = delta.content
                if not native_tool_buffering:
                    emit, buf_start, marker_tail = _scan_native_opener(marker_tail, new)
                    if emit:
                        text_parts.append(emit)
                        yield TextChunk(emit)
                    if buf_start is not None:
                        native_tool_buffering = True
                        native_tool_parts.append(buf_start)
                else:
                    native_tool_parts.append(new)

            # Diagnostic: dump raw delta when in debug mode.
            if _debug_file is not None:
                try:
                    _dump = {
                        "content": getattr(delta, "content", None),
                        "tool_calls": [
                            {
                                "index": getattr(t, "index", None),
                                "id": getattr(t, "id", None),
                                "name": getattr(getattr(t, "function", None),
                                                  "name", None),
                                "arguments": getattr(getattr(t, "function", None),
                                                       "arguments", None),
                            }
                            for t in (getattr(delta, "tool_calls", None) or [])
                        ] or None,
                        "reasoning": getattr(delta, "reasoning_content", None),
                    }
                    if any(_dump.values()):
                        _debug_file.write(json.dumps(_dump, ensure_ascii=False,
                                                     default=str) + "\n")
                except Exception:
                    pass

            if delta.tool_calls:
                _append_tool_deltas(tool_buf, delta.tool_calls)

            # Some providers include usage in the last chunk
            if hasattr(chunk, "usage") and chunk.usage:
                config['_request_budget'].usage_received = True
                in_tok  = chunk.usage.prompt_tokens  or in_tok
                out_tok = chunk.usage.completion_tokens or out_tok
                cache_read_tok = _openai_cached_read_tokens(chunk.usage) or cache_read_tok

        text = "".join(text_parts)
        reasoning_text = "".join(reasoning_parts)
        native_tool_buffer = "".join(native_tool_parts)

        tool_calls = _finish_tool_deltas(tool_buf, text=text, native=native_tool_buffer)

        # Native tool-call extraction (Gemma 4 etc.) — only kicks in when the
        # vLLM parser failed to extract the call and we buffered the markers
        # client-side. See `_extract_native_tool_calls` for format details.
        if native_tool_buffering:
            native_calls = _extract_native_tool_calls(native_tool_buffer)
            if native_calls:
                tool_calls.extend(native_calls)
            else:
                # Couldn't parse — fall back to yielding the buffer as text so the
                # user sees *something* rather than a silent stall.
                text += native_tool_buffer
                yield TextChunk(native_tool_buffer)

        if not finished:
            from jjkingcode.core.inference import PartialResponseError
            raise PartialResponseError('模型连接在结束标志之前关闭')
        yield AssistantTurn(
            text, tool_calls, max(0, in_tok - cache_read_tok), out_tok, cache_read_tok, cache_write_tok,
            reasoning_content=reasoning_text,
        )
    finally:
        if _debug_file is not None:
            try:
                _debug_file.close()
            except Exception:
                pass
        _close_quietly(stream)
        _release_openai_client(api_key, base_url)


@accounted_adapter('ollama')
def stream_ollama(
    base_url: str,
    model: str,
    system: str,
    messages: list,
    tool_schemas: list,
    config: dict,
) -> Generator:
    # pass_images=True: Ollama /api/chat accepts base64 images natively in the message
    oai_messages = [{"role": "system", "content": system}] + messages_to_openai(messages, ollama_native_images=True)
    
    # Ollama requires tool arguments as dict objects, not strings. OpenAI uses strings.
    for m in oai_messages:
        if m.get("content") is None:
            m["content"] = ""
        if "tool_calls" in m and m["tool_calls"]:
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                if isinstance(fn.get("arguments"), str):
                    try:
                        fn["arguments"] = json.loads(fn["arguments"])
                    except json.JSONDecodeError:
                        import sys
                        print(f"[warn] Failed to parse tool arguments as JSON, leaving as string: {fn['arguments']!r}", file=sys.stderr)
    
    payload = {
        "model": model,
        "messages": oai_messages,
        "stream": True,
        "options": {
            "num_ctx": config.get("context_limit", 128000)
        }
    }
    
    if tool_schemas and not config.get("no_tools"):
        payload["tools"] = tools_to_openai(tool_schemas)

    from jjkingcode.core.thinking_capabilities import apply_ollama_thinking_params
    apply_ollama_thinking_params(payload, config, model=model, endpoint=base_url)

    def _make_request(p):
        return urllib.request.Request(
            f"{base_url.rstrip('/')}/api/chat",
            data=json.dumps(p).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )

    config['_request_budget'].start(payload, options=True)
    req = _make_request(payload)

    input_tokens = 0
    output_tokens = 0
    text_parts: list[str] = []
    tool_buf: dict = {}
    native_tool_buffering = False
    native_tool_parts: list[str] = []
    marker_tail = ""

    try:
        resp_cm = urllib.request.urlopen(req)
    except urllib.error.HTTPError as e:
        if e.code == 500 and "tools" in payload:
            e.close()
            print(
                f"\n\033[33m[warn] {model} does not support tool calling."
                " Retrying in chat-only mode (no file editing, search, etc.).\033[0m"
            )
            payload.pop("tools", None)
            config['_request_budget'].reject(e)
            config['_request_budget'].start(payload, options=True)
            req = _make_request(payload)
            resp_cm = urllib.request.urlopen(req)
        elif e.code == 404:
            e.close()
            raise ValueError(
                f"Ollama model '{model}' not found. Pull it with: ollama pull {model}\n"
                f"  Or pick from local models: /model ollama"
            ) from e
        else:
            raise
    except urllib.error.URLError as e:
        raise ConnectionError(
            f"Cannot connect to Ollama at {base_url}. "
            f"Is it running? Start with: ollama serve\n  ({e})"
        ) from e

    finished = False
    with resp_cm as resp:
        config['_request_budget'].response_started = True
        for line in resp:
            if not line.strip(): continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            
            if data.get("done"):
                finished = True
                config['_request_budget'].usage_received = all(
                    type(data.get(key)) is int and data[key] >= 0 for key in ('prompt_eval_count', 'eval_count'))
                try:
                    input_tokens = max(0, int(data.get("prompt_eval_count") or 0))
                except (TypeError, ValueError):
                    input_tokens = 0
                try:
                    output_tokens = max(0, int(data.get("eval_count") or 0))
                except (TypeError, ValueError):
                    output_tokens = 0
            msg = data.get("message", {})
            
            # Ollama native reasoning models stream thoughts here
            if "thinking" in msg and msg["thinking"]:
                yield ThinkingChunk(msg["thinking"])
                
            if msg.get("content"):
                new = msg["content"]
                if not native_tool_buffering:
                    emit, buf_start, marker_tail = _scan_native_opener(marker_tail, new)
                    if emit:
                        text_parts.append(emit)
                        yield TextChunk(emit)
                    if buf_start is not None:
                        native_tool_buffering = True
                        native_tool_parts.append(buf_start)
                else:
                    native_tool_parts.append(new)

            # Handle native ollama tools format which mirrors OpenAI
            for tc in msg.get("tool_calls", []):
                fn = tc.get("function", {})
                idx = len(tool_buf) # Ollama sends complete tool calls, not delta
                tool_buf[idx] = {
                    "id": "call_ollama" + str(idx),
                    "name": fn.get("name", ""),
                    "args": json.dumps(fn.get("arguments", {})),
                    "input": fn.get("arguments", {})
                }

    text = "".join(text_parts)
    native_tool_buffer = "".join(native_tool_parts)
    tool_calls = []
    for idx in sorted(tool_buf):
        v = tool_buf[idx]
        tool_calls.append({"id": v["id"], "name": v["name"], "input": v["input"]})

    # Fallback: the model emitted its tool calls as text rather than in the
    # structured `tool_calls` field. Parse the buffered markup into real calls.
    if native_tool_buffering:
        native_calls = _extract_native_tool_calls(native_tool_buffer)
        if native_calls:
            tool_calls.extend(native_calls)
        else:
            # Couldn't parse — surface the buffer as text rather than swallow it,
            # so the user sees something instead of a silent stall.
            text += native_tool_buffer
            yield TextChunk(native_tool_buffer)

    if not finished:
        from jjkingcode.core.inference import PartialResponseError
        raise PartialResponseError('Ollama 连接在结束标志之前关闭')
    yield AssistantTurn(text, tool_calls, input_tokens, output_tokens, 0, 0)


@accounted_adapter('litellm')
def stream_litellm(
    api_key: str,
    model: str,
    system: str,
    messages: list,
    tool_schemas: list,
    config: dict,
) -> Generator:
    """Stream via litellm.completion(stream=True). Yields TextChunk, then
    AssistantTurn.

    Compared to stream_openai_compat this adapter is intentionally lean:
    litellm handles per-provider quirks (Bedrock SigV4, Azure deployment
    routing, Vertex auth, reasoning_content normalisation) internally, so
    we don't replicate any of the OpenAI-compat-only special cases here.
    Pass ``drop_params=True`` so unsupported kwargs (e.g. temperature on
    a model that ignores it) are silently dropped rather than 400'd."""
    try:
        import litellm  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "litellm SDK not installed; "
            "pip install jjkingcode[litellm]"
        ) from e

    oai_messages = [{"role": "system", "content": system}] + messages_to_openai(messages)

    kwargs: dict = {
        "model":          model,
        "messages":       oai_messages,
        "stream":         True,
        "drop_params":    True,
        # Ask for usage on the terminal chunk; without this every
        # streamed call would silently record tokens=0/0 and bypass
        # ledger accounting.
        "stream_options": {"include_usage": True},
    }
    if api_key:
        kwargs["api_key"] = api_key
    if tool_schemas and not config.get("no_tools"):
        kwargs["tools"] = tools_to_openai(tool_schemas)
        if not config.get("disable_tool_choice"):
            kwargs["tool_choice"] = "auto"

    from jjkingcode.core.thinking_capabilities import apply_litellm_thinking_params
    apply_litellm_thinking_params(kwargs, config, model=model)

    _effective_mt = resolve_max_tokens(config, "litellm", model)
    if _effective_mt:
        prov_cap = PROVIDERS["litellm"].get("max_completion_tokens")
        val = min(_effective_mt, prov_cap) if prov_cap else _effective_mt
        _ctx_window = get_model_context_window("litellm", model)
        _ov = context_window_override(config)
        if _ov:
            _ctx_window = _ov
        val = dynamic_cap_max_tokens(messages, system, kwargs.get("tools"), _ctx_window, val)
        kwargs["max_tokens"] = val

    text_parts = []
    reasoning_parts = []
    tool_buf: dict = {}
    in_tok = out_tok = cache_read_tok = 0
    finished = False

    kwargs['num_retries'] = 0
    config['_request_budget'].start(kwargs)
    stream = litellm.completion(**kwargs)
    config['_request_budget'].response_started = True
    try:
        for chunk in stream:
            if chunk.choices and getattr(chunk.choices[0], 'finish_reason', None):
                finished = True
            if hasattr(chunk, 'usage') and chunk.usage:
                config['_request_budget'].usage_received = True
                in_tok = chunk.usage.prompt_tokens or in_tok
                out_tok = chunk.usage.completion_tokens or out_tok
                cache_read_tok = _openai_cached_read_tokens(chunk.usage) or cache_read_tok
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            reasoning_delta = _extract_openai_reasoning_delta(delta)
            if reasoning_delta:
                reasoning_parts.append(reasoning_delta)
                yield ThinkingChunk(reasoning_delta)
            if getattr(delta, 'content', None):
                text_parts.append(delta.content)
                yield TextChunk(delta.content)
            if getattr(delta, 'tool_calls', None):
                _append_tool_deltas(tool_buf, delta.tool_calls)
    finally:
        _close_quietly(stream)
    if not finished:
        from jjkingcode.core.inference import PartialResponseError
        raise PartialResponseError('模型连接在结束标志之前关闭')

    yield AssistantTurn(
        "".join(text_parts), _finish_tool_deltas(tool_buf),
        max(0, in_tok - cache_read_tok), out_tok, cache_read_tok,
        reasoning_content="".join(reasoning_parts),
    )


def provider_endpoint(provider: str, config: dict) -> str:
    """Effective transport route, shared with capability lookup."""
    default = PROVIDERS.get(provider, {}).get("base_url", "")
    if provider == "custom":
        return config.get("custom_base_url") or os.environ.get("CUSTOM_BASE_URL", "")
    if provider == "anthropic":
        return config.get("anthropic_endpoint") or "https://api.anthropic.com"
    if provider == "ollama":
        return os.environ.get("OLLAMA_BASE_URL") or config.get("ollama_base_url") or default
    return default


def stream(
    model: str,
    system: str,
    messages: list,
    tool_schemas: list,
    config: dict,
) -> Generator:
    """
    Unified streaming entry point.
    Auto-detects provider from model string.
    Yields: TextChunk | ThinkingChunk | AssistantTurn

    Wraps every provider with:
      - Circuit breaker: fails fast when a provider has repeated errors.
      - Structured logging: logs api_call_start / api_call_done / api_call_error.
    """
    from jjkingcode.common import logging_utils as _log
    from jjkingcode.core import circuit_breaker as _cb
    from jjkingcode.tools.error_classifier import ProviderConfigurationError

    provider_name = detect_provider(model)
    model_name    = bare_model(model)
    if provider_name not in PROVIDERS or not model_name:
        raise ProviderConfigurationError('未知模型供应商前缀或缺少上游模型 ID')
    prov          = PROVIDERS[provider_name]
    # OpenRouter: peel the optional "@provider[/quantization]" routing suffix
    # off the upstream model ID. Provider selection is a request-body element
    # (the `provider` object), never part of the model ID — see
    # parse_openrouter_routing.
    if provider_name == "openrouter":
        model_name, or_routing = parse_openrouter_routing(model_name)
        if or_routing:
            config = {**config, "_openrouter_provider": or_routing}
    # Downstream helpers get `model_name` with the provider prefix already
    # stripped and cannot re-derive the provider for multi-level IDs
    # (openrouter/, nim/, custom/), so pass it explicitly.
    config        = {**config, "_provider_name": provider_name, "_budget_model": model}
    api_key       = get_api_key(provider_name, config)
    session_id    = config.get("_session_id", "default")
    if provider_name in ('requesty', 'runcrate') and not api_key:
        raise ProviderConfigurationError('请先配置所选网关的 API Key')
    if prov.get("api_key_env") is not None and provider_name not in ("custom", "litellm") and not api_key:
        raise ProviderConfigurationError(f'未配置 {provider_name} 的 API 密钥，请先在「设置 -> 基础配置」中添加密钥。')
    endpoint = provider_endpoint(provider_name, config)
    if provider_name == 'custom' and not endpoint:
        raise ProviderConfigurationError('custom provider requires a base_url')

    # ── Circuit breaker gate ───────────────────────────────────────────────
    breaker = _cb.get_breaker(provider_name, config, endpoint=endpoint or '', api_key=api_key or '')
    if not breaker.allow_request():
        raise _cb.CircuitOpenError(
            f"Circuit breaker OPEN for provider '{provider_name}'. "
            f"Cooldown: {breaker.cooldown:.0f}s. Use /circuit reset {provider_name} to force-close."
        )

    _log.debug("api_call_start", session_id=session_id,
               provider=provider_name, model=model_name)

    # ── Build inner generator ──────────────────────────────────────────────
    if prov["type"] == "anthropic":
        inner = stream_anthropic(api_key, model_name, system, messages, tool_schemas, config)
    elif prov["type"] == "litellm":
        # `bare_model("litellm/openai/gpt-4o")` strips the leading
        # "litellm/" prefix only, leaving "openai/gpt-4o" — which is
        # exactly the form litellm.completion expects.
        inner = stream_litellm(api_key, model_name, system, messages, tool_schemas, config)
    elif prov["type"] == "ollama":
        inner = stream_ollama(endpoint, model_name, system, messages, tool_schemas, config)
    else:
        inner = stream_openai_compat(
            api_key, endpoint or "https://api.openai.com/v1", model_name, system, messages, tool_schemas, config
        )

    # ── Yield with failure tracking ────────────────────────────────────────
    try:
        for event in inner:
            if isinstance(event, AssistantTurn):
                breaker.record_success()
                _log.info("api_call_done", session_id=session_id,
                          provider=provider_name, model=model_name,
                          in_tokens=event.in_tokens, out_tokens=event.out_tokens,
                          cache_read_tokens=getattr(event, 'cache_read_tokens', 0),
                          cache_write_tokens=getattr(event, 'cache_write_tokens', 0))
            yield event
    except Exception as exc:
        from jjkingcode.tools.error_classifier import classify
        from jjkingcode.core.quota import QuotaExceeded
        cerr = classify(exc)
        if not isinstance(exc, (QuotaExceeded, InterruptedError)) and cerr.counts_for_circuit:
            breaker.record_failure()
        else:
            breaker.release_probe()
        _log.error("api_call_error", session_id=session_id,
                   provider=provider_name, category=cerr.category.value,
                   error_type=type(exc).__name__)
        raise
    finally:
        breaker.release_probe()


def list_ollama_models(base_url: str) -> list[str]:
    """Fetch locally available model tags from Ollama server."""
    try:
        url = f"{base_url.rstrip('/')}/api/tags"
        with urllib.request.urlopen(url, timeout=3) as resp:
            data = json.loads(_read_bounded_response(resp).decode("utf-8"))
            # Ollama returns {"models": [{"name": "llama3:latest", ...}, ...]}
            return [m["name"] for m in data.get("models", [])]
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
        return []
