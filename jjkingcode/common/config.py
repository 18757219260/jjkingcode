"""Configuration management for JjKingCode (multi-provider)."""
import copy
import os
import json
import tempfile
from pathlib import Path

DEFAULT_MODEL = "ollama/gemma4:e4b"

CONFIG_DIR        = Path.home() / ".jjkingcode"
CONFIG_FILE       = CONFIG_DIR  / "config.json"


def get_default_model(config: dict | None = None) -> str:
    """Use an explicitly selected model; a credential never selects a provider."""
    for env_var in ("JJKINGCODE_MODEL", "LLM_MODEL", "DEFAULT_MODEL"):
        val = os.environ.get(env_var)
        if val and val.strip():
            return val.strip()

    selected = (config or {}).get("model")
    if isinstance(selected, str) and selected.strip():
        return selected.strip()
    return DEFAULT_MODEL


DEFAULTS = {
    "model":            DEFAULT_MODEL,
    "max_tokens":       40000,    # max OUTPUT tokens per response (NOT the context window)
    # Context-window override in tokens. 0 = use the model/provider default.
    # Drives the prompt % indicator, /context, and the compaction trigger. Set
    # via `/config context_window=<N>` to correct a stale provider default for
    # the session. WARNING: setting it ABOVE the model's real window disables the
    # compaction safety net — the API may then reject oversized prompts.
    "context_window":   0,
    "permission_mode":  "auto",   # auto | accept-edits | accept-all | manual | plan
    # Full autonomy, and the default: a request is carried out end to end and
    # you get the result, instead of the turn stopping at an approval menu for
    # every command it needs to run. Remembered across restarts (unlike the
    # session-only `accept-all`).
    #
    # Turn the prompts back on with `/auto off` (persisted) or the `--ask`
    # launch flag (one run). Still enforced while this is on: the Bash
    # hard-denylist refuses host-destroying commands at execution time, the
    # filesystem sandbox and credential-path denylist still apply, and the
    # `manual` / `plan` permission modes still override it.
    "auto_approve":     True,
    # Reusable grants use literal Bash digests or scoped tool keys. The Web
    # workbench manages them with /permissions for the current session.
    "always_allow":     [],
    # Extra program names to treat as read-only in the Bash auto-approval
    # check (tools/security.py). Use for a project's own reporting/query
    # commands so routine calls stop prompting:
    #   /config bash_safe_extra=["bazel-query","./scripts/status"]
    # Only add programs that cannot write, delete, or execute other programs.
    "bash_safe_extra":  [],
    # Auto-approve a Write that CREATES a new file inside the working
    # directory (nothing to overwrite, nothing outside the workspace).
    # Overwrites, paths outside the workspace, and any dot-prefixed path
    # (.git/, .github/, .env) still prompt. Set False to review every write.
    "auto_create_files": True,
    "voice_coding_keyterms": False,
    # Tri-state: None = unset (use provider default), True = ON, False = explicit OFF.
    # The explicit-OFF state matters for DeepSeek v4 where the server default
    # is ON; providers.py only injects the disable toggle when value is False.
    "thinking":         None,
    "thinking_budget":  10000,
    "show_thinking":    True,
    "custom_base_url":  "",       # for "custom" provider
    "max_tool_output":  32000,
    # Bound input work before a tool result reaches the generic output cap.
    "tool_read_max_bytes":      256 * 1024,
    "tool_read_scan_max_bytes": 2 * 1024 * 1024,
    "tool_read_max_output_chars": 50_000,
    "web_fetch_max_bytes":      512 * 1024,
    "web_search_max_bytes":     512 * 1024,
    "web_fetch_max_seconds":    30,
    "web_search_max_seconds":   30,
    "pdf_extract_max_chars":    50_000,
    "pdf_extract_max_pages":    50,
    "pdf_extract_max_file_bytes": 32 * 1024 * 1024,
    "summarize_max_input_bytes": 16 * 1024 * 1024,
    "summarize_chunk_max_output_chars": 8_000,
    "summarize_reduce_max_input_chars": 200_000,
    # Read-only cache values are post-truncation and capped independently so a
    # single large fetch cannot consume unbounded resident memory.
    "max_tool_cache_output":    12_000,
    "max_agent_depth":  3,
    "max_concurrent_agents": 3,
    # ── Security settings ──────────────────────────────────────────────────
    # allowed_root: restrict file operations (Read/Write/Edit/Glob/Grep) to this
    # directory tree.  null = unrestricted.  Set to the project
    # root in production deployments to prevent path traversal.
    "allowed_root": None,
    # shell_policy: controls Bash tool execution.
    #   "allow"   — execute freely
    #   "log"     — execute but write every command to stderr with session_id
    #   "deny"    — block all Bash execution
    "shell_policy": "allow",
    # ── Structured logging ─────────────────────────────────────────────────
    # log_level: "off" | "error" | "warn" | "info" | "debug"
    "log_level": "warn",
    # log_file: absolute path or null.  null → stderr (only warn/error visible
    #   at default level).  Point to a file in production for persistent logs.
    "log_file": None,
    # ── Prompt caching (Anthropic) ─────────────────────────────────────────
    # prompt_cache: mark cache_control breakpoints on Anthropic requests so
    #   the provider can reuse identical prefixes across tool calls.
    #   Escape hatch: set to false when a custom anthropic_endpoint proxy
    #   rejects cache_control fields (a 400 naming cache_control also
    #   auto-disables it for the rest of the process). Other providers
    #   ignore this flag — their caching is implicit server-side.
    "prompt_cache": True,
    # ── Circuit breaker ────────────────────────────────────────────────────
    # circuit_failure_threshold: consecutive failures (in window) to trip open.
    "circuit_failure_threshold": 5,
    # circuit_window_seconds: rolling window for failure counting.
    "circuit_window_seconds": 60,
    # circuit_cooldown_seconds: how long to stay OPEN before probing again.
    "circuit_cooldown_seconds": 120,
    # ── Request guard & per-model limits ───────────────────────────────────
    "max_model_requests_per_run": 50,
    "model_limits": {},  # full model ID -> explicit context/output limits
    # ── Auto-fanout for oversize tool outputs ─────────────────────────────
    # When a single tool output (e.g. Read on a 6.6 MB PDF) is bigger than
    # auto_fanout_threshold * model_context_window, instead of letting the
    # next API call overflow, split it into chunks and dispatch parallel
    # sub-LLM calls to summarize each chunk, then merge. Critical for small
    # context windows (32k local models) reading large source material.
    "auto_fanout_enabled":                  True,
    "auto_fanout_threshold":                0.4,   # fraction of ctx_window
    "auto_fanout_max_subagents":            5,
    "auto_fanout_chunk_overlap_tokens":     200,
    # Per-provider API keys (optional; env vars take priority)
    # "anthropic_api_key": "sk-ant-..."
    # "openai_api_key":    "sk-..."
    # "gemini_api_key":    "..."
    # "kimi_api_key":      "..."
    # "qwen_api_key":      "..."
    # "zhipu_api_key":     "..."
    # "deepseek_api_key":  "..."
}


# Bumped whenever a saved config needs fixing up on load. Deliberately NOT a
# DEFAULTS key: save_config prunes default-valued keys, which would erase the
# marker and make every migration run again on the next launch.
CONFIG_VERSION = 2


def _migrate_saved_config(saved: dict) -> dict:
    """Fix up a config written by an older build, and record that we did.

    Rewrites the file in place when something changed, so the repair happens
    once rather than on every launch. Best-effort: a read-only HOME still gets
    the corrected values for the running session.
    """
    version = saved.get("config_version", 0)
    if version >= CONFIG_VERSION:
        return saved
    out = dict(saved)

    # v0/v1 → v2: `auto_approve` shipped as False, and save_config persisted
    # every key including the defaults — so the False was frozen into configs
    # that never chose it, and flipping the default to True (autonomous by
    # default) could not reach them. Drop the inherited value; a deliberate
    # `/auto off` after this migration writes it back and is then kept,
    # because save_config only persists what differs from DEFAULTS.
    if version < 2 and out.get("auto_approve") is False:
        out.pop("auto_approve", None)

    # Saved grants whose signature still carries a shell operator were written
    # by the old signature builder ("Bash:date;" for `date; date -u`). They can
    # never match anything the current builder produces, so they are dead
    # entries that only make `/permissions` confusing.
    if version < 2 and isinstance(out.get("always_allow"), list):
        cleaned = [g for g in out["always_allow"]
                   if not (isinstance(g, str) and any(ch in g for ch in ";&|"))]
        if cleaned != out["always_allow"]:
            out["always_allow"] = cleaned

    # …and prune the rest of the frozen defaults in the same pass, so the file
    # is clean now rather than only after the next save. Without this, all ~76
    # inherited values sit there blocking the *next* default change too.
    if version < 2:
        out = {k: v for k, v in out.items()
               if k not in DEFAULTS or v != DEFAULTS[k]}

    out["config_version"] = CONFIG_VERSION
    if out != saved:
        try:
            _write_config_atomic(out)
        except Exception:
            pass
    return out


def _write_config_atomic(data: dict) -> None:
    """Persist config atomically with owner-only permissions (0o600)."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=str(CONFIG_DIR))
    tmp_path = Path(tmp_name)
    try:
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_path, CONFIG_FILE)
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def load_config() -> dict:
    CONFIG_DIR.mkdir(exist_ok=True)
    cfg = copy.deepcopy(DEFAULTS)
    saved_config: dict = {}
    if CONFIG_FILE.exists():
        try:
            saved_config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved_config, dict):
                saved_config = _migrate_saved_config(saved_config)
                cfg.update(saved_config)
            else:
                saved_config = {}
        except Exception:
            pass
    if "model" not in saved_config:
        cfg["model"] = get_default_model(cfg)

    # Backward-compat: legacy single api_key → anthropic_api_key
    if cfg.get("api_key") and not cfg.get("anthropic_api_key"):
        cfg["anthropic_api_key"] = cfg.pop("api_key")
    # Env var always wins over persisted value so .env changes take effect immediately
    if os.environ.get("ANTHROPIC_ENDPOINT"):
        cfg["anthropic_endpoint"] = os.environ["ANTHROPIC_ENDPOINT"]
    elif not cfg.get("anthropic_endpoint"):
        cfg["anthropic_endpoint"] = "https://api.anthropic.com"
    return cfg


def load_project_config(project_root: str | Path, *,
                        allowed_keys: set[str] | frozenset[str] | None = None) -> dict:
    """Load non-secret project overrides from <project_root>/.jjkingcode/config.json."""
    if not project_root:
        return {}
    path = Path(project_root) / ".jjkingcode" / "config.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    result = {}
    for key, value in raw.items():
        if not isinstance(key, str) or key.startswith("_"):
            continue
        if key in {"allowed_root", "api_key"} or key.endswith("_api_key"):
            continue
        if allowed_keys is not None and key not in allowed_keys:
            continue
        result[key] = value
    return result


def save_config(cfg: dict):
    CONFIG_DIR.mkdir(exist_ok=True)
    # Strip internal runtime keys (e.g. _run_query_callback) before saving
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    # `accept-all` is a one-time-confirmation escape hatch — it should NEVER
    # outlive the session that set it. Persisting it means a user who once
    # clicked "Accept all" silently keeps that mode on every future launch.
    if data.get("permission_mode") == "accept-all":
        data.pop("permission_mode", None)
    # Write only what differs from DEFAULTS. This used to persist all ~76 keys,
    # which quietly froze every default into the file the first time anything
    # called save_config — so changing a default in a later release never
    # reached an existing user, it only reached a brand-new install. Since
    # load_config layers the saved file over DEFAULTS, dropping default-valued
    # keys loads identically while letting defaults actually be defaults.
    # `config_version` is deliberately absent from DEFAULTS so migrations
    # can't prune the marker that records they already ran.
    data = {k: v for k, v in data.items()
            if k not in DEFAULTS or v != DEFAULTS[k]}
    data["config_version"] = CONFIG_VERSION
    _write_config_atomic(data)


def current_provider(cfg: dict) -> str:
    from jjkingcode.core.providers import detect_provider
    return detect_provider(cfg.get("model") or get_default_model(cfg))


def has_api_key(cfg: dict) -> bool:
    """Check whether the active provider has an API key configured."""
    from jjkingcode.core.providers import get_api_key
    pname = current_provider(cfg)
    key = get_api_key(pname, cfg)
    return bool(key)
