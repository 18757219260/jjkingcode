"""Lightweight on-demand connectivity check for configured LLM providers."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from jjkingcode.core.providers import (
    PROVIDERS,
    bare_model,
    detect_provider,
    get_api_key,
    provider_endpoint,
)


def _probe_http(
    url: str,
    *,
    headers: dict[str, str],
    method: str = "GET",
    body: bytes | None = None,
    timeout: float = 8.0,
) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200) or 200), ""
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            raw = exc.read(512).decode("utf-8", errors="ignore")
            parsed = json.loads(raw) if raw else {}
            if isinstance(parsed, dict):
                err = parsed.get("error", parsed)
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("code") or "")
        except Exception:
            pass
        return int(exc.code), detail[:120]


def _classify_status(code: int, latency_ms: int, detail: str = "") -> dict:
    if 200 <= code < 300:
        return {"ok": True, "status": "ok", "http_status": code, "latency_ms": latency_ms, "message": "连通正常"}
    if code in (401, 403):
        return {
            "ok": False,
            "status": "auth_error",
            "http_status": code,
            "latency_ms": latency_ms,
            "message": f"鉴权失败 (HTTP {code})，请检查 API 密钥",
        }
    if code == 402:
        return {
            "ok": False,
            "status": "billing_error",
            "http_status": code,
            "latency_ms": latency_ms,
            "message": "余额或配额不足 (HTTP 402)",
        }
    if code == 429:
        return {
            "ok": False,
            "status": "rate_limited",
            "http_status": code,
            "latency_ms": latency_ms,
            "message": "密钥有效但当前限流 (HTTP 429)",
        }
    suffix = f"：{detail}" if detail else ""
    return {
        "ok": False,
        "status": "http_error",
        "http_status": code,
        "latency_ms": latency_ms,
        "message": f"请求失败 (HTTP {code}){suffix}",
    }


def check_provider_connectivity(provider: str, config: dict, *, timeout: float = 8.0) -> dict:
    """Probe provider endpoint using zero-token metadata check first."""
    if provider not in PROVIDERS:
        raise ValueError("不支持的模型服务商")
    prov = PROVIDERS[provider]
    if prov.get("type") == "litellm":
        return {"ok": False, "status": "unsupported", "http_status": None, "latency_ms": 0, "message": "暂不支持检测 LiteLLM 聚合网关"}

    api_key = get_api_key(provider, config)
    endpoint = (provider_endpoint(provider, config) or "").strip()

    if prov.get("api_key_env") is not None and provider != "custom" and not api_key:
        return {"ok": False, "status": "missing_key", "http_status": None, "latency_ms": 0, "message": "未配置 API 密钥"}
    if provider == "custom" and not endpoint:
        return {"ok": False, "status": "missing_endpoint", "http_status": None, "latency_ms": 0, "message": "未配置 API 基础地址"}

    base = endpoint.rstrip("/")
    started = time.monotonic()
    try:
        if prov.get("type") == "ollama":
            code, detail = _probe_http(f"{base}/api/tags", headers={"Accept": "application/json"}, timeout=timeout)
            return _classify_status(code, max(1, int((time.monotonic() - started) * 1000)), detail)

        if prov.get("type") == "anthropic":
            url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
            code, detail = _probe_http(
                url,
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "Accept": "application/json"},
                timeout=timeout,
            )
            return _classify_status(code, max(1, int((time.monotonic() - started) * 1000)), detail)

        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        code, detail = _probe_http(f"{base}/models", headers=headers, timeout=timeout)
        if code in (404, 405):
            active_model = str(config.get("model") or "")
            probe_model = (
                bare_model(active_model)
                if active_model and detect_provider(active_model) == provider
                else ((prov.get("models") or [None])[0])
            )
            if probe_model:
                payload = {
                    "model": probe_model,
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": False,
                    ("max_completion_tokens" if provider == "openai" else "max_tokens"): 1,
                }
                chat_headers = {**headers, "Content-Type": "application/json"}
                code, detail = _probe_http(
                    f"{base}/chat/completions",
                    headers=chat_headers,
                    method="POST",
                    body=json.dumps(payload).encode("utf-8"),
                    timeout=timeout,
                )
        return _classify_status(code, max(1, int((time.monotonic() - started) * 1000)), detail)
    except (urllib.error.URLError, TimeoutError, OSError):
        return {
            "ok": False,
            "status": "network_error",
            "http_status": None,
            "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
            "message": "连接超时或网络不可达",
        }
