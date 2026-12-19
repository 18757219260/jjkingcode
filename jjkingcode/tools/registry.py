"""Tool plugin registry for jjkingcode.

Provides a central registry for tool definitions, lookup, schema export,
dispatch with output truncation, and result caching for read-only tools.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional


class ToolOutcome(str):
    """Trusted handler metadata; ordinary strings/JSON never set control state."""
    def __new__(
        cls,
        content: str,
        status: str = 'success',
        error_code: str | None = None,
        *,
        exit_code: int | None = None,
        duration_ms: float = 0.0,
        truncated: bool = False,
        cached: bool = False,
        meta: dict | None = None,
    ):
        if status not in ('success', 'error', 'denied', 'not_executed'):
            raise ValueError(f'invalid tool outcome status: {status}')
        obj = super().__new__(cls, content)
        obj.status = status
        obj.error_code = error_code
        obj.exit_code = exit_code
        obj.duration_ms = duration_ms
        obj.truncated = truncated
        obj.cached = cached
        obj.meta = meta or {}
        return obj

    @property
    def content(self):
        return str(self)

    @property
    def result(self):
        return str(self)


@dataclass
class ToolDef:
    """Definition of a single tool plugin.

    Attributes:
        name: unique tool identifier
        schema: JSON-schema dict sent to the API (name, description, input_schema)
        func: callable returning plain text or a ToolOutcome with metadata
        read_only: True if the tool never mutates state
        concurrent_safe: True if safe to run in parallel with other tools
        cacheable: True if tool results can be deterministically cached (defaults to False).
            Decoupled from read_only so dynamic simulations, user questions, and DB
            queries do not return stale cached results.
        invalidates_cache: True if invoking this tool should invalidate the result cache.
        requires_confirmation: Ask for each exact call, even in accept-all mode.
        confirmation_description: Describe the actual bound operation for approval.
        may_request_input: Preserve batch order when this tool or its foreground
            Skill calls can yield the turn for user input.
    """
    name: str
    schema: Dict[str, Any]
    func: Callable[[Dict[str, Any], Dict[str, Any]], str]
    read_only: bool = False
    concurrent_safe: bool = False
    cacheable: bool = False
    invalidates_cache: bool = False
    requires_confirmation: bool = False
    confirmation_description: Optional[Callable[[Dict[str, Any], Dict[str, Any]], str]] = None
    may_request_input: bool = False
    context_callback: str | None = None


# --------------- internal state ---------------

_registry: Dict[str, ToolDef] = {}
_registry_lock = threading.RLock()

# --------------- result cache (read-only tools only) ---------------

_CACHE_MAX = 64  # max cached entries
_cache: OrderedDict[str, ToolOutcome] = OrderedDict()   # bounded content with trusted metadata
_cache_lock = threading.RLock()
_pending_images_lock = threading.Lock()
_cache_generation = 0
_DEFAULT_CACHE_VALUE_MAX = 12_000
_CACHE_CONFIG_KEYS = (
    # Path authorization is checked inside the tool function.  Include it in
    # the cache key so a result authorized under one root cannot bypass a
    # stricter root later in the same session.
    "allowed_root", "_worktree_cwd", "_readonly_roots",
    # These settings change source work or visible content for read-only tools.
    "tool_read_max_bytes", "tool_read_scan_max_bytes", "tool_read_max_output_chars",
    "web_fetch_max_bytes", "web_search_max_bytes", "web_fetch_max_seconds", "web_search_max_seconds",
    "pdf_extract_max_chars", "pdf_extract_max_pages",
    "pdf_extract_max_file_bytes", "summarize_max_input_bytes",
    "summarize_chunk_max_output_chars", "summarize_reduce_max_input_chars",
    "max_tool_cache_output", "model", "disabled_tools",
    "_active_tool_names",
)


def _cache_key(
    name: str,
    params: Dict[str, Any],
    session_id: str = "",
    config: Dict[str, Any] | None = None,
) -> str:
    """Create a stable hash from tool name + params + session + output policy.

    Including the session_id keeps cached results scoped to the originator —
    in a shared daemon, A's Read of ~/.env never gets handed to B's session.
    """
    cache_config = {}
    if name == "WebSearch":
        from jjkingcode.tools.web import search_provider
        cache_config["web_search_provider"] = search_provider(config or {})
    if name in {"Glob", "Grep"}:
        import os
        cache_config["credential_filter"] = os.environ.get("JJKINGCODE_FS_NO_SANDBOX") != "1"

    for key in _CACHE_CONFIG_KEYS:
        if key not in (config or {}):
            continue
        value = (config or {}).get(key)
        # Active/disabled tool sets affect result hints.
        # Serialize them deterministically rather than relying on set repr.
        if isinstance(value, (set, frozenset)):
            value = sorted(map(str, value))
        cache_config[key] = value
    raw = json.dumps(
        {"n": name, "p": params, "s": session_id, "c": cache_config},
        sort_keys=True, default=str,
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def clear_tool_cache() -> None:
    """Clear the tool result cache. Called on file writes to invalidate."""
    global _cache_generation
    with _cache_lock:
        _cache.clear()
        _cache_generation += 1


_DEFAULT_CACHE_INVALIDATING_TOOLS = frozenset({
    "Write", "Edit", "Bash", "NotebookEdit",
})
_custom_invalidating_tools: set[str] = set()


def register_cache_invalidating_tool(name: str) -> None:
    """Register a tool name that invalidates the read-only result cache."""
    _custom_invalidating_tools.add(name)


def _tool_invalidates_cache(tool: ToolDef | None, name: str) -> bool:
    """Check if tool execution should invalidate the result cache."""
    if tool is not None and tool.invalidates_cache:
        return True
    if name in _DEFAULT_CACHE_INVALIDATING_TOOLS or name in _custom_invalidating_tools:
        return True
    return False


# --------------- public API ---------------

def register_tool(tool_def: ToolDef) -> None:
    """Register a tool, overwriting any existing tool with the same name."""
    with _registry_lock:
        _registry[tool_def.name] = tool_def


def unregister_tool(name: str, *, expected: ToolDef) -> None:
    """Remove only this caller's registration, not a newer replacement."""
    with _registry_lock:
        if _registry.get(name) is expected:
            _registry.pop(name)


def get_tool(name: str) -> Optional[ToolDef]:
    """Look up a tool by name. Returns None if not found."""
    return _registry.get(name)


def get_all_tools() -> List[ToolDef]:
    """Return all registered tools (insertion order)."""
    with _registry_lock:
        return list(_registry.values())


def tool_input_schema(model) -> dict:
    """Omit UI titles from Pydantic schemas, never properties named 'title'."""
    schema = model.model_json_schema()
    for node in (schema, *schema.get("$defs", {}).values()):
        node.pop("title", None)
        for field in node.get("properties", {}).values():
            field.pop("title", None)
    return schema


def get_tool_schemas(
    *, disabled_tools: Iterable[str] | None = None, config: dict | None = None,
) -> List[Dict[str, Any]]:
    """Return schemas for enabled, available tools."""
    disabled = set(disabled_tools or ())
    return [tool.schema for tool in get_all_tools() if tool.name not in disabled and tool_available(tool, config)]


def tool_available(tool: ToolDef, config: dict | None) -> bool:
    """A context-bound tool requires a runtime callback, not installation alone."""
    if tool.context_callback is None:
        return True
    resolve = (config or {}).get(tool.context_callback)
    return callable(resolve) and resolve(config) is not None


def get_active_tool_names(*, disabled_tools: Iterable[str] | None = None) -> FrozenSet[str]:
    """Return registered names not explicitly disabled, before per-run availability checks."""
    disabled = set(disabled_tools or ())
    return frozenset(tool.name for tool in get_all_tools() if tool.name not in disabled)


# Put shared schemas before mode-specific ones, regardless of plugin registration order.
_SHARED_ORDER = {name: i for i, name in enumerate(('Read', 'AskUserQuestion', 'Glob', 'Grep'))}


def compute_active_tools(config: dict | None) -> tuple[List[Dict[str, Any]], FrozenSet[str]]:
    """Return (schemas, names) for tools actually callable under config."""
    cfg = config or {}
    if cfg.get("no_tools"):
        return [], frozenset()
    disabled_tools = cfg.get("disabled_tools") or ()
    if not isinstance(disabled_tools, (list, tuple, set, frozenset)):
        disabled_tools = ()
    active_tool_schemas = get_tool_schemas(disabled_tools=disabled_tools, config=cfg)
    allowed_tools = cfg.get("_allowed_tools")
    if allowed_tools is not None:
        allowed_names = (
            set(allowed_tools)
            if isinstance(allowed_tools, (list, tuple, set, frozenset))
            and all(isinstance(name, str) for name in allowed_tools)
            else set()
        )
        active_tool_schemas = [s for s in active_tool_schemas if s["name"] in allowed_names]
    active_tool_schemas.sort(key=lambda s: (_SHARED_ORDER.get(s['name'], len(_SHARED_ORDER)), s['name']))
    return active_tool_schemas, frozenset(s["name"] for s in active_tool_schemas)


def intersect_tool_limits(*limits) -> Optional[List[str]]:
    """Intersect tool-name limits; None is unrestricted, [] disables all tools."""
    result: Optional[List[str]] = None
    for limit in limits:
        if limit is None:
            continue
        if not isinstance(limit, (list, tuple, set, frozenset)) or not all(isinstance(name, str) for name in limit):
            return []
        if result is None:
            result = sorted(limit) if isinstance(limit, (set, frozenset)) else list(dict.fromkeys(limit))
        else:
            names = set(limit)
            result = [name for name in result if name in names]
    return result


def _effective_output_cap(config: Dict[str, Any], max_output: int) -> int:
    """Keep an individual tool result below model-context safety limits."""
    try:
        from jjkingcode.core.compaction import get_context_limit, tokens_to_safe_char_budget
        model = config.get("model", "") if config else ""
        declared_ctx = get_context_limit(model, config) or 32768
        effective_max = tokens_to_safe_char_budget(declared_ctx)
        return min(max_output, effective_max)
    except Exception:
        return max_output


def _truncate_result(
    result: str,
    params: Dict[str, Any],
    max_output: int,
    config: Dict[str, Any] | None = None,
) -> str:
    """Trim a result while retaining a useful beginning and ending."""
    output_limit = max(1, int(max_output))
    if len(result) <= output_limit:
        return result
    truncated = len(result)
    file_hint = ""
    fpath = (params or {}).get("file_path") if isinstance(params, dict) else None
    if fpath and isinstance(fpath, str):
        from pathlib import Path as _Path
        from jjkingcode.voice.stt import PURE_AUDIO_EXTENSIONS

        is_audio = _Path(fpath).suffix.lower() in PURE_AUDIO_EXTENSIONS
        active_names = (config or {}).get("_active_tool_names")
        summary_available = (
            not is_audio
            and (
                "SummarizeLargeFile" in active_names
                if active_names is not None
                else True
            )
        )
        if summary_available:
            short_path = fpath[:160] + ("…" if len(fpath) > 160 else "")
            file_hint = (
                f" Tip: this came from `{short_path}` — call "
                f"`SummarizeLargeFile(file_path='{short_path}')` to get a "
                f"complete chunked + map-reduce summary that fits."
            )
        else:
            short_path = fpath[:160] + ("…" if len(fpath) > 160 else "")
            file_hint = (
                f" Tip: this came from `{short_path}` — use Read again with "
                "a narrower offset and limit."
            )
    marker = (
        f"\n[... {truncated:,} chars truncated to keep total tool "
        f"output ≤ {output_limit:,} chars (model context safety).{file_hint}]\n"
    )
    if len(marker) >= output_limit:
        return marker[:output_limit]
    visible_budget = output_limit - len(marker)
    first = (visible_budget * 2) // 3
    last = visible_budget - first
    return result[:first] + marker + (result[-last:] if last else "")


def _cache_put(key: str, value: ToolOutcome, generation: int) -> None:
    """Insert a bounded value unless a write invalidated it mid-flight."""
    with _cache_lock:
        if generation != _cache_generation:
            return
        _cache[key] = value
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)


def execute_tool_outcome(
    name: str,
    params: Dict[str, Any],
    config: Dict[str, Any],
    max_output: int = 32000,
) -> ToolOutcome:
    """Dispatch a tool call by name.

    Args:
        name: tool name
        params: tool input parameters dict
        config: runtime configuration dict
        max_output: maximum allowed output length in characters

    Returns:
        ToolOutcome with bounded content, execution status and result metadata.
    """
    tool = get_tool(name)
    if tool is None:
        return ToolOutcome(f"Error: tool '{name}' not found.", 'error', 'unknown_tool')

    if not tool_available(tool, config):
        return ToolOutcome(f"Error: tool '{name}' is unavailable in this execution context.", 'error', 'tool_unavailable')

    active_names = (config or {}).get("_active_tool_names")
    if active_names is not None and name not in active_names:
        return ToolOutcome(
            f"Error: tool '{name}' is disabled for this turn.", 'error', 'tool_disabled',
        )

    required = tool.schema.get('input_schema', {}).get('required', [])
    missing = [key for key in required if key not in params or params[key] is None or params[key] == '']
    if missing:
        return ToolOutcome('Error: missing required parameter(s): ' + ', '.join(missing), 'error', 'missing_parameter')

    from jjkingcode.tools.security import scoped_file_params
    params, denied = scoped_file_params(name, params, config or {})
    if denied:
        return ToolOutcome(denied, 'denied', 'path_denied')

    output_cap = _effective_output_cap(config or {}, max_output)
    start_time = time.perf_counter()

    from jjkingcode.core import runtime
    ctx = runtime.get_ctx(config) if config else None

    # Result caching is strictly decoupled from permissions (read_only).
    # Only tools that are both read_only and explicitly cacheable are cached.
    use_cache = bool(tool.read_only and tool.cacheable)
    if use_cache and name == 'Read':
        from jjkingcode.tools.file import read_requires_fresh_preview
        use_cache = not read_requires_fresh_preview(params, config or {})
    mutates_state = _tool_invalidates_cache(tool, name)
    if use_cache:
        sid = (config or {}).get("_session_id", "") or ""
        key = _cache_key(name, params, sid, config)
        with _cache_lock:
            cached = _cache.get(key)
            if cached is not None:
                _cache.move_to_end(key)
            generation = _cache_generation
        if cached is not None:
            cached_images = cached.meta.get("_attached_images") if cached.meta else None
            if cached_images and ctx and hasattr(ctx, "pending_images"):
                with _pending_images_lock:
                    for img in cached_images:
                        if img not in ctx.pending_images:
                            ctx.pending_images.append(img)
                    ctx.pending_image = cached_images[-1]
            # Cache values are already bounded, but cap again because a later
            # call can have a smaller context window than the original one.
            dur = (time.perf_counter() - start_time) * 1000
            return ToolOutcome(
                _truncate_result(cached, params, output_cap, config),
                status=cached.status,
                error_code=cached.error_code,
                exit_code=cached.exit_code,
                duration_ms=dur,
                cached=True,
                truncated=cached.truncated or len(cached) > output_cap,
                meta=dict(cached.meta),
            )
    else:
        # State-mutating tools invalidate cache (files or DB records may have changed)
        if mutates_state:
            clear_tool_cache()

    with _pending_images_lock:
        image_count = len(getattr(ctx, "pending_images", ())) if ctx else 0
    try:
        result = tool.func(params, config)
    except Exception as e:
        from jjkingcode.core.quota import QuotaExceeded
        if isinstance(e, (QuotaExceeded, InterruptedError)):
            raise
        # Exception text can include credentials, SQL parameters or host paths.
        # Handler-authored ToolOutcome errors remain available; unexpected
        # exceptions expose their type only, not an untrusted diagnostic string.
        err_msg = type(e).__name__
        dur = (time.perf_counter() - start_time) * 1000
        return ToolOutcome(
            f"Error executing {name}: {err_msg}",
            status='error',
            error_code='tool_exception',
            duration_ms=dur,
        )
    finally:
        # A Read can start after the pre-mutation invalidation but before a
        # slow Write/Bash/DB-write actually completes. Clear again so it cannot
        # retain that old snapshot once the mutation finishes (or fails).
        if mutates_state:
            clear_tool_cache()

    dur = (time.perf_counter() - start_time) * 1000
    outcome = result if isinstance(result, ToolOutcome) else ToolOutcome(str(result))
    if "_attached_images" not in outcome.meta:
        with _pending_images_lock:
            curr_images = getattr(ctx, "pending_images", []) if ctx else []
            new_images = curr_images[image_count:]
            if new_images:
                outcome.meta["_attached_images"] = new_images
    raw_content = outcome.content
    is_truncated = outcome.truncated or len(raw_content) > output_cap
    call_id = outcome.meta.get("retained_output_call_id")
    prefix = ""
    if name == "Bash" and is_truncated and call_id and active_names is not None and "ReadRunOutput" in active_names:
        prefix = f"[Output shortened. To inspect retained logs: ReadRunOutput(call_id={call_id!r}, cursor=0).]\n"
        if len(prefix) >= output_cap:
            prefix = ""
    result = prefix + _truncate_result(raw_content, params, output_cap - len(prefix), config)
    exit_code = outcome.exit_code

    # Cache only successful results; status survives truncation.
    if (
        use_cache
        and outcome.status == 'success'
        and not outcome.meta.get('_native_image')
        and not outcome.meta.get('_native_audio')
        and not outcome.meta.get('_skip_tool_cache')
    ):
        try:
            cache_cap = int((config or {}).get(
                "max_tool_cache_output", _DEFAULT_CACHE_VALUE_MAX
            ))
        except (TypeError, ValueError):
            cache_cap = _DEFAULT_CACHE_VALUE_MAX
        cache_cap = max(1_000, min(output_cap, cache_cap))
        _cache_put(key, ToolOutcome(
            _truncate_result(result, params, cache_cap, config),
            status=outcome.status, error_code=outcome.error_code,
            exit_code=outcome.exit_code, truncated=is_truncated or len(result) > cache_cap,
            meta=dict(outcome.meta),
        ), generation)

    return ToolOutcome(
        result,
        status=outcome.status,
        error_code=outcome.error_code,
        exit_code=exit_code,
        duration_ms=dur,
        truncated=is_truncated,
        cached=outcome.cached,
        meta={**outcome.meta, **({"run_output_receipt": True} if prefix else {})},
    )


def execute_tool(name: str, params: Dict[str, Any], config: Dict[str, Any], max_output: int = 32000) -> str:
    """Public string-compatible entry point for existing plugins and embedders."""
    return str(execute_tool_outcome(name, params, config, max_output))


def clear_registry() -> None:
    """Remove all registered tools. Intended for testing."""
    _registry.clear()
