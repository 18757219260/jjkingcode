"""Classify API errors into actionable categories with recovery hints."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class ProviderConfigurationError(ValueError):
    """A safe local provider configuration failure, before transmission."""


class ErrorCategory(Enum):
    AUTH = "auth"
    BILLING = "billing"
    RATE_LIMIT = "rate_limit"
    CONTEXT_OVERFLOW = "context_overflow"
    MODEL_NOT_FOUND = "model_not_found"
    OVERLOADED = "overloaded"
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    INVALID_REQUEST = "invalid_request"
    UNKNOWN = "unknown"


@dataclass
class ClassifiedError:
    category: ErrorCategory
    retryable: bool
    should_compress: bool  # compress context before retry
    backoff_multiplier: float  # multiplied with base backoff
    hint: str  # user-facing actionable message
    counts_for_circuit: bool = False
    retry_after: Optional[float] = None


# ── Patterns (compiled once) ─────────────────────────────────────────────

_PATTERNS: list[tuple[ErrorCategory, re.Pattern]] = [
    (ErrorCategory.AUTH, re.compile(
        r"auth|401|invalid.{0,20}(api.?key|token|credential)|unauthorized|forbidden|403",
        re.IGNORECASE)),
    (ErrorCategory.BILLING, re.compile(
        r"insufficient.{0,20}(quota|balance|credit|fund)|billing|payment|402",
        re.IGNORECASE)),
    (ErrorCategory.RATE_LIMIT, re.compile(
        r"rate.?limit|too.?many.?requests|429|throttl",
        re.IGNORECASE)),
    (ErrorCategory.CONTEXT_OVERFLOW, re.compile(
        r"context.?(length|window)|too.?many.?tokens|input.?is.?too.?long|"
        r"prompt.?is.?too.?long|request.?too.?large|token.?limit|max.?context",
        re.IGNORECASE)),
    (ErrorCategory.MODEL_NOT_FOUND, re.compile(
        r"model.{0,20}not.?found|does.?not.?exist|unknown.?model|404.{0,30}model|"
        r"no.?such.?model",
        re.IGNORECASE)),
    (ErrorCategory.OVERLOADED, re.compile(
        r"overloaded|capacity|503|service.?unavailable|server.?busy",
        re.IGNORECASE)),
    (ErrorCategory.TIMEOUT, re.compile(
        r"timeout|timed?.?out|deadline.?exceeded|408",
        re.IGNORECASE)),
    (ErrorCategory.CONNECTION, re.compile(
        r"connect|refused|unreachable|dns|network|ECONNR|broken.?pipe|reset.?by.?peer",
        re.IGNORECASE)),
    # 400 / BadRequest: the request body itself is malformed. Retrying the
    # exact same payload will fail again and just burns circuit-breaker
    # budget — classify as non-retryable. Keep this AFTER more specific
    # patterns (rate-limit / context-overflow) so they win when they apply.
    (ErrorCategory.INVALID_REQUEST, re.compile(
        r"bad.?request|400|invalid.?message.?content|malformed.?request",
        re.IGNORECASE)),
]

_HINTS = {
    ErrorCategory.AUTH:
        "API 密钥鉴权失败：请检查设置中的 API 密钥是否正确、未过期且与当前服务商匹配。",
    ErrorCategory.BILLING:
        "账户余额或配额不足：请检查对应服务商控制台的余额与计费状态。",
    ErrorCategory.RATE_LIMIT:
        "Rate limited by the API. Will retry with backoff.",
    ErrorCategory.CONTEXT_OVERFLOW:
        "Context window exceeded. Compacting conversation and retrying.",
    ErrorCategory.MODEL_NOT_FOUND:
        "模型不可用或不存在：请检查模型 ID 是否正确，或切换其他可用模型。",
    ErrorCategory.OVERLOADED:
        "API server is overloaded. Will retry with backoff.",
    ErrorCategory.TIMEOUT:
        "Request timed out. Will retry.",
    ErrorCategory.CONNECTION:
        "Network error — check your internet connection or the API endpoint URL.",
    ErrorCategory.INVALID_REQUEST:
        "The request was rejected as malformed. Try /clear to drop the bad turn, "
        "or switch model with /model.",
    ErrorCategory.UNKNOWN:
        "An unexpected error occurred.",
}


_SK_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{6,}\b")
_BEARER_SECRET_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{6,}")
_CONTEXT_OVERFLOW_RE = next(p for c, p in _PATTERNS if c == ErrorCategory.CONTEXT_OVERFLOW)
_BILLING_REJECTION_RE = re.compile(
    r"insufficient.{0,20}(?:quota|balance|credit|fund)|credit balance.{0,20}too low",
    re.IGNORECASE,
)
_BILLING_CODES = frozenset({
    "insufficient_quota", "insufficient_balance", "credit_balance_too_low",
    "billing_hard_limit_reached", "payment_required",
})
_CONTEXT_CODES = frozenset({
    "context_length_exceeded", "context_window_exceeded", "prompt_too_long",
})


def _sanitize_detail(raw: str, limit: int = 160) -> str:
    text = " ".join((raw or "").split())
    if not text:
        return ""
    text = _SK_SECRET_RE.sub("[hidden]", text)
    text = _BEARER_SECRET_RE.sub("Bearer [hidden]", text)
    if len(text) > limit:
        return text[:limit].rstrip() + "..."
    return text


def classify(exc: Exception) -> ClassifiedError:
    """Classify an exception into an actionable error category."""
    from jjkingcode.core.inference import PartialResponseError
    if isinstance(exc, PartialResponseError):
        return ClassifiedError(ErrorCategory.UNKNOWN, False, False, 1.0,
                               '模型流已中断，用量待核实；请检查已返回内容后手动重试。',
                               counts_for_circuit=exc.service_failure)
    err_str = str(exc)
    err_cls = type(exc).__name__

    import urllib.error

    status = getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    if status is None and response is not None:
        status = getattr(response, "status_code", None)
    if isinstance(exc, urllib.error.HTTPError):
        status = exc.code
    if type(status) is not int:
        status = None
    code = getattr(exc, "code", None)
    provider_message = ''
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict):
            code = error.get("code") or error.get("type") or code
            provider_message = error.get('message', '')
    code = str(code or "").lower()
    context_pattern = _CONTEXT_OVERFLOW_RE
    billing_codes = _BILLING_CODES
    context_codes = _CONTEXT_CODES
    billing_rejection = isinstance(provider_message, str) and bool(_BILLING_REJECTION_RE.search(provider_message))
    cls_lower = err_cls.lower()

    # A structured HTTP rejection wins over words quoted in the request body.
    if status in (401, 403):
        cat = ErrorCategory.AUTH
    elif status == 402 or code in billing_codes or (status in (400, 429) and billing_rejection):
        cat = ErrorCategory.BILLING
    elif status == 404:
        cat = ErrorCategory.MODEL_NOT_FOUND
    elif status in (400, 413, 422):
        cat = (ErrorCategory.CONTEXT_OVERFLOW
               if code in context_codes or context_pattern.search(err_str)
               else ErrorCategory.INVALID_REQUEST)
    elif status == 429:
        cat = ErrorCategory.RATE_LIMIT
    elif status == 408:
        cat = ErrorCategory.TIMEOUT
    elif status is not None and 500 <= status <= 599:
        cat = ErrorCategory.OVERLOADED if status not in (501, 505) else ErrorCategory.INVALID_REQUEST
    elif status is not None:
        cat = ErrorCategory.INVALID_REQUEST
    elif isinstance(exc, TimeoutError) or "timeout" in cls_lower:
        cat = ErrorCategory.TIMEOUT
    elif isinstance(exc, (ConnectionError, urllib.error.URLError)) or cls_lower in (
        "apiconnectionerror", "connecterror", "networkerror", "readerror", "remoteprotocolerror",
    ):
        cat = ErrorCategory.CONNECTION
    elif isinstance(exc, ProviderConfigurationError):
        cat = ErrorCategory.INVALID_REQUEST
    elif isinstance(exc, (ValueError, TypeError, KeyError, OSError)):
        # Filesystem/configuration/programming errors are not transport failures.
        cat = ErrorCategory.UNKNOWN
    else:
        cat = ErrorCategory.UNKNOWN
        for category, pattern in _PATTERNS:
            if pattern.search(err_str) or pattern.search(err_cls):
                cat = category
                break

    retryable = cat in (ErrorCategory.RATE_LIMIT, ErrorCategory.CONTEXT_OVERFLOW,
                        ErrorCategory.OVERLOADED, ErrorCategory.TIMEOUT, ErrorCategory.CONNECTION)
    should_compress = cat == ErrorCategory.CONTEXT_OVERFLOW
    backoff_multiplier = 3.0 if cat in (ErrorCategory.RATE_LIMIT,
                                         ErrorCategory.OVERLOADED) else 1.0

    hint = _HINTS.get(cat, _HINTS[ErrorCategory.UNKNOWN])
    if isinstance(exc, ProviderConfigurationError):
        hint = _sanitize_detail(str(exc), limit=240) or '供应商配置不完整或无效；请检查 API 密钥、端点和完整模型 ID。'
    elif cat == ErrorCategory.AUTH:
        detail = _sanitize_detail(provider_message or (err_str if status is None else ""))
        status_label = f"（HTTP {status}）" if status is not None else ""
        if detail and status_label:
            hint = f"API 密钥鉴权失败{status_label}：上游服务拒绝了当前密钥，请检查密钥是否正确或与当前服务商匹配（{detail}）。"
        elif status_label:
            hint = f"API 密钥鉴权失败{status_label}：请检查设置中的 API 密钥是否正确、未过期且与当前服务商匹配。"
        elif detail:
            hint = f"API 密钥鉴权失败：{detail}"
    if cat == ErrorCategory.CONNECTION and ("ollama" in err_str.lower()
            or "localhost" in err_str.lower() or "11434" in err_str):
        hint = "Cannot connect to Ollama. Is it running? Start with: ollama serve"
    elif cat == ErrorCategory.INVALID_REQUEST and \
            "invalid message content type" in err_str.lower():
        hint = ("Ollama rejected an assistant turn with null content. "
                "Update JjKingCode (issue #71) or run /clear to drop the bad turn.")

    retry_after = None
    headers = getattr(response, "headers", None) or getattr(exc, "headers", None)
    if headers is not None:
        value = headers.get("retry-after") or headers.get("Retry-After")
        if value:
            from datetime import datetime, timezone
            from email.utils import parsedate_to_datetime
            import math
            try:
                delay = float(value)
            except (ValueError, TypeError):
                try:
                    delay = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
                except (ValueError, TypeError, OverflowError):
                    delay = 0.0
            if math.isfinite(delay):
                retry_after = min(120.0, max(0.0, delay))

    return ClassifiedError(
        category=cat,
        retryable=retryable,
        should_compress=should_compress,
        backoff_multiplier=backoff_multiplier,
        hint=hint,
        counts_for_circuit=cat in (ErrorCategory.OVERLOADED, ErrorCategory.TIMEOUT,
                                   ErrorCategory.CONNECTION),
        retry_after=retry_after,
    )
