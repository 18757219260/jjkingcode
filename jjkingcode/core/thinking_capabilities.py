"""Reviewed thinking/reasoning capability catalog and request wiring helpers.

Follows the exact fail-closed contract of ``core/image_capabilities.py``:
- Static rows are keyed by ``(provider, endpoint, upstream_model_id)`` where
  ``endpoint`` has no trailing slash, query, or credentials, and
  ``upstream_model_id`` preserves case, path segments, and any routing suffix.
- An omitted row means unknown -> ``mode="none"`` (UI hides thinking controls
  and request adapters emit zero thinking/reasoning parameters).
- Dynamic metadata is consumed only from already-cached gateway catalogues
  (Requesty) or bounded loopback-only local runtime introspection (Ollama
  ``/api/show``, LM Studio ``/api/v1/models``) or offline LiteLLM metadata.
  Never probes remote cloud endpoints.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

ThinkingMode = Literal["effort", "toggle", "fixed_on", "none"]

ALL_EFFORT_OPTIONS: tuple[str, ...] = (
    "off",
    "on",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
VALID_EFFORT_INPUTS: frozenset[str] = frozenset(("", *ALL_EFFORT_OPTIONS))

# Internal budget fallback strictly for legacy manual-budget Anthropic models
# (claude-haiku-4-5-20251001). Never displayed as universal "K" badges in UI.
_LEGACY_ANTHROPIC_BUDGETS: dict[str, int] = {
    "low": 2048,
    "medium": 6144,
    "high": 12288,
}

_LOCAL_PROBE_TTL_SECONDS = 60.0
_LOCAL_PROBE_LOCK = threading.Lock()
_LOCAL_PROBE_CACHE: dict[tuple[str, str, str], tuple[float, ThinkingCapability]] = {}


@dataclass(frozen=True)
class ThinkingCapability:
    mode: ThinkingMode
    options: tuple[str, ...] = ()
    default: str | None = None
    wire: str = "none"
    supports_thought_stream: bool = True
    source: str = ""
    checked_on: str = ""

    @property
    def controllable(self) -> bool:
        return self.mode in ("effort", "toggle") and bool(self.options)


UNKNOWN_CAPABILITY = ThinkingCapability(mode="none", wire="none")


def _rows(
    provider: str,
    endpoint: str,
    specs: list[tuple[str, ThinkingMode, tuple[str, ...], str | None, str, bool, str, str]],
) -> dict[tuple[str, str, str], ThinkingCapability]:
    return {
        (provider, endpoint, model_id): ThinkingCapability(
            mode=mode,
            options=options,
            default=default,
            wire=wire,
            supports_thought_stream=supports_thought_stream,
            source=source,
            checked_on=checked_on,
        )
        for (
            model_id,
            mode,
            options,
            default,
            wire,
            supports_thought_stream,
            source,
            checked_on,
        ) in specs
    }


THINKING_CAPABILITIES: dict[tuple[str, str, str], ThinkingCapability] = {
    # ── Anthropic (official Messages API) ────────────────────────────────────
    **_rows("anthropic", "https://api.anthropic.com", [
        # Claude Fable 5.2 / Opus 5.5 / Sonnet 5.5: adaptive thinking always on; disabled rejected with 400.
        (
            "claude-fable-5-2",
            "effort",
            ("low", "medium", "high", "xhigh", "max"),
            "high",
            "anthropic_adaptive_55",
            True,
            "https://platform.claude.com/docs/en/models/fable-5-2",
            "2026-12-13",
        ),
        (
            "claude-opus-5-5",
            "effort",
            ("low", "medium", "high", "xhigh", "max"),
            "medium",
            "anthropic_adaptive_55",
            True,
            "https://platform.claude.com/docs/en/models/opus-5-5/migration-guide",
            "2026-12-06",
        ),
        (
            "claude-sonnet-5-5",
            "effort",
            ("low", "medium", "high", "xhigh", "max"),
            "high",
            "anthropic_adaptive_55",
            True,
            "https://platform.claude.com/docs/en/models/sonnet-5-5/migration-guide",
            "2026-12-06",
        ),
        (
            "claude-haiku-5-5",
            "effort",
            ("off", "low", "medium", "high", "xhigh", "max"),
            "medium",
            "anthropic_adaptive_55_off",
            True,
            "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-haiku-5-5",
            "2026-12-06",
        ),
        # Claude 4.6: adaptive thinking + output_config.effort (budget_tokens deprecated).
        (
            "claude-opus-4-6",
            "effort",
            ("off", "low", "medium", "high", "max"),
            "high",
            "anthropic_adaptive_46",
            True,
            "https://platform.claude.com/docs/en/build-with-claude/effort",
            "2026-12-06",
        ),
        (
            "claude-sonnet-4-6",
            "effort",
            ("off", "low", "medium", "high"),
            "high",
            "anthropic_adaptive_46",
            True,
            "https://platform.claude.com/docs/en/build-with-claude/effort",
            "2026-12-06",
        ),
        # Claude Haiku 4.5: legacy manual budget_tokens only (rejects adaptive).
        (
            "claude-haiku-4-5-20251001",
            "effort",
            ("off", "low", "medium", "high"),
            "off",
            "anthropic_budget",
            True,
            "https://platform.claude.com/docs/en/build-with-claude/extended-thinking",
            "2026-12-06",
        ),
        # Confirmed non-thinking Claude models.
        (
            "claude-3-5-sonnet-20241022",
            "none",
            (),
            None,
            "none",
            False,
            "https://platform.claude.com/docs/en/build-with-claude/extended-thinking",
            "2026-12-06",
        ),
        (
            "claude-3-5-haiku-20241022",
            "none",
            (),
            None,
            "none",
            False,
            "https://platform.claude.com/docs/en/build-with-claude/extended-thinking",
            "2026-12-06",
        ),
    ]),
    # ── OpenAI (Chat Completions API — no raw CoT stream, no token budget) ───
    **_rows("openai", "https://api.openai.com/v1", [
        (
            "gpt-6.3-astra",
            "effort",
            ("low", "medium", "high", "xhigh", "max"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/guides/reasoning",
            "2026-12-13",
        ),
        (
            "gpt-6.2-astra",
            "effort",
            ("low", "medium", "high", "xhigh", "max"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/guides/reasoning",
            "2026-12-06",
        ),
        (
            "gpt-6.2-sol",
            "effort",
            ("low", "medium", "high", "xhigh", "max"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/guides/reasoning",
            "2026-12-06",
        ),
        (
            "gpt-6.1-sol",
            "effort",
            ("low", "medium", "high", "xhigh", "max"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/models/gpt-6.1-sol",
            "2026-12-06",
        ),
        (
            "gpt-6-astra",
            "effort",
            ("low", "medium", "high", "xhigh", "max"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/guides/reasoning",
            "2026-12-06",
        ),
        (
            "gpt-6.1-terra",
            "effort",
            ("off", "low", "medium", "high", "xhigh", "max"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/guides/reasoning",
            "2026-12-13",
        ),
        (
            "gpt-6-luna",
            "effort",
            ("off", "low", "medium", "high", "xhigh", "max"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/guides/reasoning",
            "2026-12-13",
        ),
        # Legacy test-compatibility row (API retired 2026-12-11).
        (
            "gpt-5",
            "effort",
            ("minimal", "low", "medium", "high"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/models/gpt-5",
            "2026-12-06",
        ),
        (
            "o1",
            "effort",
            ("low", "medium", "high"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/guides/reasoning",
            "2026-12-06",
        ),
        (
            "o3-mini",
            "effort",
            ("low", "medium", "high"),
            "medium",
            "openai_effort",
            False,
            "https://developers.openai.com/api/docs/guides/reasoning",
            "2026-12-06",
        ),
        # Confirmed non-reasoning OpenAI models (reject reasoning_effort with 400).
        (
            "gpt-4.1",
            "none",
            (),
            None,
            "none",
            False,
            "https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create",
            "2026-12-06",
        ),
        (
            "gpt-4.1-mini",
            "none",
            (),
            None,
            "none",
            False,
            "https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create",
            "2026-12-06",
        ),
        (
            "gpt-4o",
            "none",
            (),
            None,
            "none",
            False,
            "https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create",
            "2026-12-06",
        ),
        (
            "gpt-4o-mini",
            "none",
            (),
            None,
            "none",
            False,
            "https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create",
            "2026-12-06",
        ),
    ]),
    # ── Google Gemini (OpenAI-compat /v1beta/openai/) ────────────────────────
    **_rows("gemini", "https://generativelanguage.googleapis.com/v1beta/openai", [
        (
            "gemini-4-neon",
            "effort",
            ("low", "medium", "high", "xhigh"),
            "high",
            "gemini_effort",
            True,
            "https://aistudio.google.com/docs/openai",
            "2026-12-06",
        ),
        (
            "gemini-4-hydrogen",
            "effort",
            ("low", "medium", "high", "xhigh"),
            "high",
            "gemini_effort",
            True,
            "https://aistudio.google.com/docs/openai",
            "2026-12-06",
        ),
        (
            "gemini-4-carbon",
            "effort",
            ("low", "medium", "high"),
            "medium",
            "gemini_effort",
            True,
            "https://aistudio.google.com/docs/openai",
            "2026-12-06",
        ),
        (
            "gemini-3.8-flash",
            "effort",
            ("low", "medium", "high"),
            "medium",
            "gemini_effort",
            True,
            "https://aistudio.google.com/docs/openai",
            "2026-12-06",
        ),
        (
            "gemini-3.5-flash-lite",
            "effort",
            ("minimal", "low", "medium", "high"),
            "minimal",
            "gemini_effort",
            True,
            "https://ai.google.dev/gemini-api/docs/models",
            "2026-12-13",
        ),
        # Legacy test-compatibility row (deprecated 2026-12-01, auto-routes to gemini-3.5-flash-lite).
        (
            "gemini-2.5-flash",
            "effort",
            ("off", "low", "medium", "high"),
            "medium",
            "gemini_effort",
            True,
            "https://aistudio.google.com/docs/openai",
            "2026-12-06",
        ),
    ]),
    # ── DeepSeek (https://api.deepseek.com/v1) ───────────────────────────────
    **_rows("deepseek", "https://api.deepseek.com/v1", [
        (
            "deepseek-flash",
            "effort",
            ("off", "low", "high", "max"),
            "high",
            "deepseek_effort",
            True,
            "https://api-docs.deepseek.com/",
            "2026-12-06",
        ),
        # Legacy alias that routes to DeepSeek-V4.1-Flash-1017.
        (
            "deepseek-v4-flash",
            "effort",
            ("off", "low", "high", "max"),
            "high",
            "deepseek_effort",
            True,
            "https://api-docs.deepseek.com/",
            "2026-12-06",
        ),
        (
            "deepseek-v4-pro",
            "effort",
            ("off", "low", "high", "max"),
            "high",
            "deepseek_effort",
            True,
            "https://api-docs.deepseek.com/",
            "2026-12-06",
        ),
    ]),
    # ── Qwen / Alibaba DashScope ─────────────────────────────────────────────
    **_rows("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", [
        (
            m,
            "effort",
            ("off", "low", "medium", "high", "xhigh", "max"),
            "medium",
            "qwen_dashscope",
            True,
            "https://help.aliyun.com/zh/model-studio/",
            "2026-12-06",
        )
        for m in (
            "qwen4-max",
            "qwen3.8-max",
            "qwen3.8-flash",
            "qwen3.8-omni-flash",
            "qwen3.5-plus",
            "qwen3.5-flash",
            "qwen3-vl-plus",
        )
    ]),
    # ── Zhipu GLM / BigModel ─────────────────────────────────────────────────
    **_rows("zhipu", "https://open.bigmodel.cn/api/paas/v4", [
        # GLM-5.3 / 5.4: always-on thinking, strictly {low, high, max} (medium/none/disabled error).
        *[
            (
                m,
                "effort",
                ("low", "high", "max"),
                "max",
                "zhipu_effort",
                True,
                "https://docs.bigmodel.cn/",
                "2026-12-06",
            )
            for m in ("glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5.3-flashx")
        ],
        (
            "glm-5.2",
            "effort",
            ("off", "minimal", "low", "medium", "high", "xhigh", "max"),
            "max",
            "zhipu_effort_off",
            True,
            "https://docs.bigmodel.cn/",
            "2026-12-06",
        ),
        # Hybrid GLM models supporting binary thinking.type enabled/disabled.
        *[
            (
                m,
                "toggle",
                ("off", "on"),
                "on",
                "zhipu_toggle",
                True,
                "https://docs.bigmodel.cn/",
                "2026-12-06",
            )
            for m in (
                "glm-5v-turbo",
                "glm-4.6v",
                "glm-4.6v-flash",
                "glm-5",
                "glm-5-turbo",
                "glm-4.7",
                "glm-4.6",
                "glm-4.5",
            )
        ],
        (
            "glm-4",
            "none",
            (),
            None,
            "none",
            False,
            "https://docs.bigmodel.cn/",
            "2026-12-06",
        ),
        (
            "glm-4-plus",
            "none",
            (),
            None,
            "none",
            False,
            "https://docs.bigmodel.cn/",
            "2026-12-06",
        ),
    ]),
    # ── Kimi / Moonshot AI ───────────────────────────────────────────────────
    **_rows("kimi", "https://api.moonshot.cn/v1", [
        # K3 family: always-on thinking, top-level reasoning_effort strictly {low, high, max}.
        *[
            (
                m,
                "effort",
                ("low", "high", "max"),
                "max",
                "kimi_k3_effort",
                True,
                "https://platform.moonshot.cn/docs/",
                "2026-12-06",
            )
            for m in ("kimi-k3", "kimi-k3.1-pro", "kimi-k3.1-pro-highspeed")
        ],
        # K2.5 / K2.6: binary thinking toggle only (reasoning_effort unsupported).
        *[
            (
                m,
                "toggle",
                ("off", "on"),
                "on",
                "kimi_k2_toggle",
                True,
                "https://platform.moonshot.cn/docs/",
                "2026-12-06",
            )
            for m in ("kimi-k2.6", "kimi-k2.5")
        ],
        # kimi-k2.7-code intentionally omitted until official Moonshot API toggle spec is verified.
    ]),
    # ── MiniMax (CN & Global endpoints) ──────────────────────────────────────
    **{
        k: v
        for ep in ("https://api.minimax.cn/v1", "https://api.minimax.io/v1")
        for k, v in _rows("minimax", ep, [
            (
                "MiniMax-M3.1-Flash",
                "effort",
                ("low", "medium", "high", "xhigh", "max"),
                "max",
                "minimax_effort",
                True,
                "https://platform.minimax.io/",
                "2026-12-06",
            ),
            (
                "MiniMax-M4",
                "effort",
                ("low", "medium", "high", "xhigh", "max"),
                "max",
                "minimax_effort",
                True,
                "https://platform.minimax.io/",
                "2026-12-06",
            ),
            # M2.5 / M2.7: mandatory thinking, reasoning_split separates display only; UI hidden.
            *[
                (
                    m,
                    "fixed_on",
                    (),
                    None,
                    "minimax_split",
                    True,
                    "https://platform.minimax.io/",
                    "2026-12-06",
                )
                for m in ("MiniMax-M2.7", "MiniMax-M2.7-highspeed", "MiniMax-M2.5")
            ],
            # MiniMax-M3 intentionally omitted until verified in official docs.
        ]).items()
    },
    # ── OpenRouter (unified extra_body.reasoning.effort) ─────────────────────
    **_rows("openrouter", "https://openrouter.ai/api/v1", [
        *[
            (
                m,
                "effort",
                ("low", "medium", "high", "xhigh", "max"),
                "high",
                "openrouter_effort",
                True,
                "https://openrouter.ai/api/v1/models",
                "2026-12-13",
            )
            for m in (
                "anthropic/claude-fable-5.2",
                "anthropic/claude-opus-5.5",
                "anthropic/claude-sonnet-5.5",
            )
        ],
        *[
            (
                m,
                "effort",
                ("low", "medium", "high", "xhigh", "max"),
                "medium",
                "openrouter_effort",
                True,
                "https://openrouter.ai/docs/guides/best-practices/reasoning-tokens",
                "2026-12-06",
            )
            for m in (
                "openai/gpt-6.3-astra",
                "openai/gpt-6.2-astra-pro",
                "openai/gpt-6.2-astra",
                "openai/gpt-6.2-sol-pro",
                "openai/gpt-6.2-sol",
                "openai/gpt-6-astra",
                "openai/gpt-6.1-sol",
            )
        ],
        *[
            (
                m,
                "effort",
                ("off", "low", "medium", "high", "xhigh", "max"),
                "medium",
                "openrouter_effort",
                True,
                "https://openrouter.ai/api/v1/models",
                "2026-12-13",
            )
            for m in (
                "openai/gpt-6.1-terra",
                "openai/gpt-6-luna",
                "anthropic/claude-haiku-5.5",
            )
        ],
        (
            "anthropic/claude-opus-4.6",
            "effort",
            ("off", "low", "medium", "high", "max"),
            "high",
            "openrouter_effort",
            True,
            "https://openrouter.ai/docs/guides/best-practices/reasoning-tokens",
            "2026-12-06",
        ),
        (
            "anthropic/claude-sonnet-4.6",
            "effort",
            ("off", "low", "medium", "high", "max"),
            "medium",
            "openrouter_effort",
            True,
            "https://openrouter.ai/api/v1/models",
            "2026-12-13",
        ),
        *[
            (
                m,
                "effort",
                ("low", "medium", "high", "xhigh"),
                "medium",
                "openrouter_effort",
                True,
                "https://openrouter.ai/api/v1/models",
                "2026-12-13",
            )
            for m in ("google/gemini-4-neon", "google/gemini-4-hydrogen")
        ],
        *[
            (
                m,
                "effort",
                ("low", "medium", "high"),
                "medium",
                "openrouter_effort",
                True,
                "https://openrouter.ai/docs/guides/best-practices/reasoning-tokens",
                "2026-12-06",
            )
            for m in ("google/gemini-4-carbon", "google/gemini-3.8-flash")
        ],
        (
            "google/gemini-3.5-flash-lite",
            "effort",
            ("minimal", "low", "medium", "high"),
            "minimal",
            "openrouter_effort",
            True,
            "https://openrouter.ai/api/v1/models",
            "2026-12-13",
        ),
        *[
            (
                m,
                "effort",
                ("off", "low", "high", "max"),
                "high",
                "openrouter_effort",
                True,
                "https://openrouter.ai/docs/guides/best-practices/reasoning-tokens",
                "2026-12-06",
            )
            for m in (
                "deepseek/deepseek-v4.1-flash",
                "deepseek/deepseek-v4.1-flash-1017",
            )
        ],
        *[
            (
                m,
                "effort",
                ("off", "high", "xhigh"),
                "high",
                "openrouter_effort",
                True,
                "https://openrouter.ai/api/v1/models",
                "2026-12-13",
            )
            for m in (
                "deepseek/deepseek-v4-pro",
                "deepseek/deepseek-v4-flash",
            )
        ],
        (
            "qwen/qwen3.8-max-prime",
            "effort",
            ("minimal", "low", "medium", "high", "xhigh"),
            "xhigh",
            "openrouter_effort",
            True,
            "https://openrouter.ai/api/v1/models",
            "2026-12-13",
        ),
        *[
            (
                m,
                "effort",
                ("off", "low", "medium", "high", "xhigh", "max"),
                "medium",
                "openrouter_effort",
                True,
                "https://openrouter.ai/docs/guides/best-practices/reasoning-tokens",
                "2026-12-06",
            )
            for m in (
                "qwen/qwen3.8-omni-flash",
                "qwen/qwen3.8-flash",
            )
        ],
        *[
            (
                m,
                "effort",
                ("off", "low", "high", "xhigh"),
                "high",
                "openrouter_effort",
                True,
                "https://openrouter.ai/api/v1/models",
                "2026-12-13",
            )
            for m in ("qwen/qwen4-max", "qwen/qwen4-35b-a3b")
        ],
        (
            "moonshotai/kimi-k3.1-pro",
            "effort",
            ("off", "low", "high", "max"),
            "max",
            "openrouter_effort",
            True,
            "https://openrouter.ai/api/v1/models",
            "2026-12-13",
        ),
        *[
            (
                m,
                "effort",
                ("low", "high", "max"),
                "max",
                "openrouter_effort",
                True,
                "https://openrouter.ai/docs/guides/best-practices/reasoning-tokens",
                "2026-12-06",
            )
            for m in (
                "z-ai/glm-5.4",
                "z-ai/glm-5.3-prime",
                "z-ai/glm-5.3-flashx",
                "z-ai/glm-5.3-flash",
            )
        ],
        *[
            (
                m,
                "effort",
                ("low", "medium", "high", "xhigh", "max"),
                "max",
                "openrouter_effort",
                True,
                "https://openrouter.ai/docs/guides/best-practices/reasoning-tokens",
                "2026-12-06",
            )
            for m in ("minimax/minimax-m4", "minimax/minimax-m3.1-flash")
        ],
        (
            "x-ai/grok-4.7",
            "effort",
            ("low", "medium", "high", "xhigh"),
            "high",
            "openrouter_effort",
            True,
            "https://openrouter.ai/api/v1/models",
            "2026-12-13",
        ),
        (
            "mistralai/mistral-large-4-0",
            "effort",
            ("off", "high"),
            "high",
            "openrouter_effort",
            True,
            "https://openrouter.ai/api/v1/models",
            "2026-12-13",
        ),
        *[
            (
                m,
                "none",
                (),
                None,
                "none",
                False,
                "https://openrouter.ai/docs/guides/overview/models",
                "2026-12-06",
            )
            for m in (
                "openai/gpt-4o",
                "meta-llama/llama-4-maverick",
                "meta-llama/llama-4-scout",
                "meta-llama/llama-3.3-70b-instruct",
            )
        ],
    ]),
    # ── NVIDIA NIM (verified static allowlist only; unverified fail closed) ──
    **_rows("nim", "https://integrate.api.nvidia.com/v1", [
        *[
            (
                m,
                "effort",
                ("off", "low", "medium", "high"),
                "high",
                "nim_nemotron",
                True,
                "https://docs.nvidia.com/nim/large-language-models/latest/get-started/advanced/get-started-nemotron-3.5-super-vl.html",
                "2026-12-06",
            )
            for m in (
                "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "nvidia/nemotron-3.5-lightning-30b-a3b",
            )
        ],
        # Legacy test-compatibility row.
        (
            "meta/llama-3.3-70b-instruct",
            "none",
            (),
            None,
            "none",
            False,
            "https://docs.api.nvidia.com/nim/docs/models",
            "2026-12-06",
        ),
        (
            "google/gemma-3-12b-it",
            "none",
            (),
            None,
            "none",
            False,
            "https://docs.api.nvidia.com/nim/docs/models",
            "2026-12-06",
        ),
    ]),
}


def _is_loopback_endpoint(endpoint: str) -> bool:
    try:
        parsed = urlsplit(endpoint)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return host in ("localhost", "127.0.0.1", "::1")


def _probe_ollama_thinking(endpoint: str, model: str) -> ThinkingCapability:
    """Query local Ollama POST /api/show (loopback only, bounded timeout)."""
    if not _is_loopback_endpoint(endpoint):
        return UNKNOWN_CAPABILITY
    key = ("ollama", endpoint, model)
    now = time.monotonic()
    with _LOCAL_PROBE_LOCK:
        cached = _LOCAL_PROBE_CACHE.get(key)
        if cached and cached[0] > now:
            return cached[1]
    cap = UNKNOWN_CAPABILITY
    try:
        req = urllib.request.Request(
            f"{endpoint}/api/show",
            data=json.dumps({"model": model, "name": model}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read(512 * 1024).decode("utf-8"))
        if isinstance(data, dict):
            thinking_meta = data.get("thinking")
            caps = data.get("capabilities")
            if isinstance(thinking_meta, dict) and isinstance(thinking_meta.get("values"), list):
                raw_vals = thinking_meta["values"]
                str_vals = [v for v in raw_vals if isinstance(v, str) and v in ALL_EFFORT_OPTIONS]
                bool_vals = [v for v in raw_vals if isinstance(v, bool)]
                if str_vals:
                    opts: list[str] = []
                    if False in bool_vals and "off" not in str_vals:
                        opts.append("off")
                    opts.extend(str_vals)
                    default_raw = thinking_meta.get("default")
                    default_val = default_raw if isinstance(default_raw, str) and default_raw in opts else opts[0]
                    cap = ThinkingCapability(
                        mode="effort",
                        options=tuple(opts),
                        default=default_val,
                        wire="ollama_think",
                        supports_thought_stream=True,
                        source=f"{endpoint}/api/show",
                        checked_on="runtime",
                    )
                elif True in bool_vals and False in bool_vals:
                    default_val = "off" if thinking_meta.get("default") is False else "on"
                    cap = ThinkingCapability(
                        mode="toggle",
                        options=("off", "on"),
                        default=default_val,
                        wire="ollama_think",
                        supports_thought_stream=True,
                        source=f"{endpoint}/api/show",
                        checked_on="runtime",
                    )
                elif bool_vals == [True]:
                    cap = ThinkingCapability(
                        mode="fixed_on",
                        options=(),
                        default=None,
                        wire="none",
                        supports_thought_stream=True,
                        source=f"{endpoint}/api/show",
                        checked_on="runtime",
                    )
            elif isinstance(caps, list) and "thinking" in caps:
                cap = ThinkingCapability(
                    mode="toggle",
                    options=("off", "on"),
                    default="on",
                    wire="ollama_think",
                    supports_thought_stream=True,
                    source=f"{endpoint}/api/show",
                    checked_on="runtime",
                )
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
        cap = UNKNOWN_CAPABILITY
    with _LOCAL_PROBE_LOCK:
        _LOCAL_PROBE_CACHE[key] = (now + _LOCAL_PROBE_TTL_SECONDS, cap)
        if len(_LOCAL_PROBE_CACHE) > 256:
            _LOCAL_PROBE_CACHE.pop(next(iter(_LOCAL_PROBE_CACHE)))
    return cap


def _probe_lmstudio_thinking(endpoint: str, model: str) -> ThinkingCapability:
    """Query local LM Studio native GET /api/v1/models (loopback only)."""
    if not _is_loopback_endpoint(endpoint):
        return UNKNOWN_CAPABILITY
    parsed = urlsplit(endpoint)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    key = ("lmstudio", origin, model)
    now = time.monotonic()
    with _LOCAL_PROBE_LOCK:
        cached = _LOCAL_PROBE_CACHE.get(key)
        if cached and cached[0] > now:
            return cached[1]
    cap = UNKNOWN_CAPABILITY
    try:
        req = urllib.request.Request(f"{origin}/api/v1/models", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read(512 * 1024).decode("utf-8"))
        items = data.get("models") if isinstance(data, dict) else None
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                ident = item.get("key") or item.get("id")
                if ident != model:
                    continue
                caps = item.get("capabilities")
                reasoning = caps.get("reasoning") if isinstance(caps, dict) else None
                if isinstance(reasoning, dict) and isinstance(reasoning.get("allowed_options"), list):
                    allowed = [str(v).lower() for v in reasoning["allowed_options"] if isinstance(v, str)]
                    efforts = [v for v in allowed if v in ("off", "minimal", "low", "medium", "high", "xhigh", "max")]
                    if set(allowed) <= {"off", "on"} and "on" in allowed and "off" in allowed:
                        default_raw = reasoning.get("default")
                        cap = ThinkingCapability(
                            mode="toggle",
                            options=("off", "on"),
                            default=default_raw if default_raw in ("off", "on") else "on",
                            wire="openai_effort",
                            supports_thought_stream=True,
                            source=f"{origin}/api/v1/models",
                            checked_on="runtime",
                        )
                    elif efforts:
                        default_raw = reasoning.get("default")
                        default_val = default_raw if isinstance(default_raw, str) and default_raw in efforts else efforts[0]
                        cap = ThinkingCapability(
                            mode="effort",
                            options=tuple(efforts),
                            default=default_val,
                            wire="openai_effort",
                            supports_thought_stream=True,
                            source=f"{origin}/api/v1/models",
                            checked_on="runtime",
                        )
                break
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
        cap = UNKNOWN_CAPABILITY
    with _LOCAL_PROBE_LOCK:
        _LOCAL_PROBE_CACHE[key] = (now + _LOCAL_PROBE_TTL_SECONDS, cap)
        if len(_LOCAL_PROBE_CACHE) > 256:
            _LOCAL_PROBE_CACHE.pop(next(iter(_LOCAL_PROBE_CACHE)))
    return cap


def _normalize_gateway_efforts(efforts: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    if not efforts:
        return ()
    mapping = {"none": "off", "min": "minimal"}
    out: list[str] = []
    for raw in efforts:
        if not isinstance(raw, str):
            continue
        norm = mapping.get(raw.strip().lower(), raw.strip().lower())
        if norm in ALL_EFFORT_OPTIONS and norm not in out:
            out.append(norm)
    return tuple(out)


def resolve_thinking_capability(
    config: dict,
    *,
    allow_local_probe: bool = False,
    provider: str | None = None,
    model: str | None = None,
    endpoint: str | None = None,
) -> tuple[ThinkingCapability, str]:
    """Resolve ``(ThinkingCapability, source_kind)`` for the active route.

    ``source_kind`` is one of: ``"static"``, ``"gateway"``, ``"litellm"``,
    ``"ollama_show"``, ``"lmstudio"``, ``"unknown"``.
    """
    from jjkingcode.core import gateway_models
    from jjkingcode.core.providers import PROVIDERS, bare_model, detect_provider, get_api_key, provider_endpoint

    raw_model = config.get("_budget_model") or config.get("model")
    if provider is None:
        if not isinstance(raw_model, str) or not raw_model.strip():
            raw_model = model or ""
        if not isinstance(raw_model, str) or not raw_model.strip():
            return UNKNOWN_CAPABILITY, "unknown"
        provider = config.get("_provider_name") or detect_provider(raw_model)
    if provider not in PROVIDERS:
        return UNKNOWN_CAPABILITY, "unknown"

    if model is not None:
        # Preserve any OpenRouter "@provider[/quant]" suffix from config so
        # secondary routing fails closed just like image_capabilities.py.
        if (
            provider == "openrouter"
            and isinstance(raw_model, str)
            and "@" in raw_model
            and bare_model(raw_model).partition("@")[0] == model
        ):
            bare = bare_model(raw_model)
        else:
            bare = bare_model(model) if model.startswith(f"{provider}/") else model
    else:
        if not isinstance(raw_model, str) or not raw_model.strip():
            return UNKNOWN_CAPABILITY, "unknown"
        bare = bare_model(raw_model)

    eff_endpoint = (endpoint if endpoint is not None else provider_endpoint(provider, config)).rstrip("/")

    # 1. Static reviewed catalog keyed by exact (provider, endpoint, upstream_model_id)
    if eff_endpoint:
        entry = THINKING_CAPABILITIES.get((provider, eff_endpoint, bare))
        if entry is not None:
            return entry, "static"

    # 2. Cached gateway catalogue metadata (Requesty / Runcrate — zero network)
    if provider in ("requesty", "runcrate"):
        owner = config.get("_authenticated_user_id")
        api_key = get_api_key(provider, config) if owner is not None else ""
        cached = gateway_models.cached_thinking_capability(owner, provider, api_key, bare) if api_key else None
        if cached is not None:
            supports_reasoning, supported_efforts = cached
            if provider == "requesty" and supports_reasoning is True:
                opts = _normalize_gateway_efforts(supported_efforts)
                if not opts:
                    opts = ("off", "low", "medium", "high")
                default_opt = "medium" if "medium" in opts else (next((o for o in opts if o != "off"), opts[0]))
                return (
                    ThinkingCapability(
                        mode="effort",
                        options=opts,
                        default=default_opt,
                        wire="requesty_effort",
                        supports_thought_stream=True,
                        source="https://docs.requesty.ai/features/reasoning",
                        checked_on="gateway",
                    ),
                    "gateway",
                )
            if supports_reasoning is False:
                return UNKNOWN_CAPABILITY, "gateway"
        return UNKNOWN_CAPABILITY, "unknown"

    # 3. LiteLLM offline registry
    if provider == "litellm":
        try:
            import litellm  # type: ignore

            if bool(litellm.supports_reasoning(model=bare)):
                return (
                    ThinkingCapability(
                        mode="effort",
                        options=("off", "low", "medium", "high"),
                        default="medium",
                        wire="litellm_effort",
                        supports_thought_stream=True,
                        source="https://docs.litellm.ai/docs/reasoning_content",
                        checked_on="runtime",
                    ),
                    "litellm",
                )
        except Exception:
            pass
        return UNKNOWN_CAPABILITY, "unknown"

    # 4. Loopback-only local runtime introspection (Ollama / LM Studio)
    if provider == "ollama" and allow_local_probe and eff_endpoint:
        cap = _probe_ollama_thinking(eff_endpoint, bare)
        return cap, ("ollama_show" if cap.mode != "none" else "unknown")

    if provider == "lmstudio" and allow_local_probe and eff_endpoint:
        cap = _probe_lmstudio_thinking(eff_endpoint, bare)
        return cap, ("lmstudio" if cap.mode != "none" else "unknown")

    # 5. Strictly fail-closed for custom endpoints and all unverified rows.
    return UNKNOWN_CAPABILITY, "unknown"


def resolve_effective_effort(cap: ThinkingCapability, config: dict) -> str | None:
    """Clamp stored config effort/thinking onto a guaranteed-legal option for ``cap``."""
    if not cap.controllable:
        return None
    opts = cap.options
    raw = config.get("reasoning_effort")
    if not isinstance(raw, str) or not raw:
        if config.get("thinking") is False and "off" in opts:
            raw = "off"
        else:
            return cap.default if cap.default in opts else opts[0]
    norm = raw.strip().lower()
    if norm == "none":
        norm = "off"
    elif norm == "min":
        norm = "minimal"

    if cap.mode == "toggle":
        if norm == "off":
            return "off" if "off" in opts else cap.default
        return "on" if "on" in opts else cap.default

    if norm in opts:
        return norm
    if norm == "on":
        if cap.default and cap.default != "off" and cap.default in opts:
            return cap.default
        return next((o for o in opts if o != "off"), opts[0])
    # Unsupported option after switching models (e.g. "off" or "medium" on GLM-5.3):
    # fall back cleanly to the model's verified default instead of sending a 400 value.
    return cap.default if cap.default in opts else opts[0]


def thinking_capability_payload(config: dict, *, allow_local_probe: bool = False) -> dict:
    """Serialize backend capability truth for Web ``GET /api/config``."""
    cap, source_kind = resolve_thinking_capability(config, allow_local_probe=allow_local_probe)
    effective = resolve_effective_effort(cap, config)
    return {
        "mode": cap.mode,
        "options": list(cap.options),
        "default": cap.default,
        "effective": effective,
        "supports_thought_stream": cap.supports_thought_stream,
        "source": source_kind,
    }


def apply_anthropic_thinking_params(
    kwargs: dict,
    config: dict,
    *,
    max_tokens: int,
    model: str | None = None,
    endpoint: str | None = None,
) -> None:
    """Apply verified Anthropic thinking / effort kwargs without violating API constraints."""
    cap, _ = resolve_thinking_capability(
        config,
        allow_local_probe=False,
        provider="anthropic",
        model=model,
        endpoint=endpoint,
    )
    if cap.wire == "none":
        return
    eff = resolve_effective_effort(cap, config)
    if eff is None:
        return

    if cap.wire == "anthropic_adaptive_55":
        kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
        kwargs["output_config"] = {"effort": eff}
    elif cap.wire == "anthropic_adaptive_55_off":
        if eff == "off":
            kwargs["thinking"] = {"type": "disabled"}
        else:
            kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
            kwargs["output_config"] = {"effort": eff}
    elif cap.wire == "anthropic_adaptive_46":
        if eff == "off":
            kwargs["thinking"] = {"type": "disabled"}
        else:
            kwargs["thinking"] = {"type": "adaptive"}
            kwargs["output_config"] = {"effort": eff}
    elif cap.wire == "anthropic_budget":
        if eff == "off":
            kwargs["thinking"] = {"type": "disabled"}
            return
        budget = _LEGACY_ANTHROPIC_BUDGETS.get(eff)
        if budget is None:
            raw_budget = config.get("thinking_budget")
            budget = raw_budget if isinstance(raw_budget, int) and not isinstance(raw_budget, bool) and raw_budget >= 1024 else 6144
        # Anthropic requires 1024 <= budget_tokens < max_tokens.
        if max_tokens > 1024:
            kwargs["thinking"] = {
                "type": "enabled",
                "budget_tokens": max(1024, min(budget, max_tokens - 1)),
            }


def apply_openai_compat_thinking_params(
    kwargs: dict,
    config: dict,
    *,
    provider: str | None = None,
    model: str | None = None,
    endpoint: str | None = None,
) -> None:
    """Apply verified OpenAI-compatible thinking / reasoning_effort kwargs."""
    cap, _ = resolve_thinking_capability(
        config,
        allow_local_probe=True,
        provider=provider,
        model=model,
        endpoint=endpoint,
    )
    if cap.wire == "none":
        return
    if cap.wire == "minimax_split":
        kwargs.setdefault("extra_body", {})["reasoning_split"] = True
        return

    eff = resolve_effective_effort(cap, config)
    if eff is None:
        return

    if cap.wire == "openai_effort":
        if eff == "off":
            kwargs["reasoning_effort"] = "none"
        elif eff != "on":
            kwargs["reasoning_effort"] = eff
    elif cap.wire == "gemini_effort":
        kwargs["reasoning_effort"] = "none" if eff == "off" else eff
    elif cap.wire == "deepseek_effort":
        if eff == "off":
            kwargs.setdefault("extra_body", {})["thinking"] = {"type": "disabled"}
        else:
            kwargs["reasoning_effort"] = eff
    elif cap.wire == "qwen_dashscope":
        if eff == "off":
            kwargs.setdefault("extra_body", {})["enable_thinking"] = False
        else:
            kwargs.setdefault("extra_body", {})["enable_thinking"] = True
            kwargs["reasoning_effort"] = eff
    elif cap.wire == "zhipu_effort":
        kwargs["reasoning_effort"] = eff
        kwargs.setdefault("extra_body", {})["thinking"] = {
            "type": "enabled",
            "clear_thinking": False,
        }
    elif cap.wire == "zhipu_effort_off":
        if eff == "off":
            kwargs.setdefault("extra_body", {})["thinking"] = {"type": "disabled"}
        else:
            kwargs["reasoning_effort"] = eff
            kwargs.setdefault("extra_body", {})["thinking"] = {
                "type": "enabled",
                "clear_thinking": False,
            }
    elif cap.wire == "zhipu_toggle":
        if eff == "off":
            kwargs.setdefault("extra_body", {})["thinking"] = {"type": "disabled"}
        else:
            kwargs.setdefault("extra_body", {})["thinking"] = {
                "type": "enabled",
                "clear_thinking": False,
            }
    elif cap.wire == "kimi_k3_effort":
        # Strictly top-level reasoning_effort; NEVER send `thinking` alongside it.
        kwargs["reasoning_effort"] = eff
    elif cap.wire == "kimi_k2_toggle":
        # Strictly extra_body.thinking; NEVER send `reasoning_effort` alongside it.
        kwargs.setdefault("extra_body", {})["thinking"] = {
            "type": "disabled" if eff == "off" else "enabled",
        }
    elif cap.wire == "minimax_effort":
        kwargs["reasoning_effort"] = eff
    elif cap.wire == "openrouter_effort":
        kwargs.setdefault("extra_body", {})["reasoning"] = {
            "effort": "none" if eff == "off" else eff,
        }
    elif cap.wire == "requesty_effort":
        if eff == "off":
            kwargs["reasoning_effort"] = "none"
        elif eff == "minimal":
            kwargs["reasoning_effort"] = "min"
        else:
            kwargs["reasoning_effort"] = eff
    elif cap.wire == "nim_nemotron":
        if eff == "off":
            kwargs.setdefault("extra_body", {})["chat_template_kwargs"] = {
                "enable_thinking": False,
            }
        else:
            kwargs["reasoning_effort"] = eff


def apply_ollama_thinking_params(
    payload: dict,
    config: dict,
    *,
    model: str | None = None,
    endpoint: str | None = None,
) -> None:
    """Apply verified Ollama native /api/chat `think` field (only when supported)."""
    cap, _ = resolve_thinking_capability(
        config,
        allow_local_probe=True,
        provider="ollama",
        model=model,
        endpoint=endpoint,
    )
    if cap.wire != "ollama_think":
        return
    eff = resolve_effective_effort(cap, config)
    if eff is None:
        return
    if eff == "off":
        payload["think"] = False
    elif eff == "on":
        payload["think"] = True
    else:
        payload["think"] = eff


def apply_litellm_thinking_params(
    kwargs: dict,
    config: dict,
    *,
    model: str | None = None,
) -> None:
    """Apply verified LiteLLM reasoning_effort param (only when supported)."""
    cap, _ = resolve_thinking_capability(
        config,
        allow_local_probe=False,
        provider="litellm",
        model=model,
        endpoint="",
    )
    if cap.wire != "litellm_effort":
        return
    eff = resolve_effective_effort(cap, config)
    if eff is None:
        return
    kwargs["reasoning_effort"] = "none" if eff == "off" else eff
