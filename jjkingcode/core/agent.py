"""Core agent loop: neutral message format, multi-provider streaming."""
from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Generator

from jjkingcode.tools.registry import (
    get_tool_schemas,
)
from jjkingcode.tools import execute_tool_outcome as execute_tool
from jjkingcode.tools.registry import ToolOutcome
from jjkingcode import tools as _tools_init  # ensure built-in tools are registered on import
from jjkingcode.core.providers import stream, AssistantTurn, TextChunk, ThinkingChunk, detect_provider, nim_next_model
from jjkingcode.core.compaction import maybe_compact, estimate_tokens, get_context_limit, compact_messages, sanitize_history
from jjkingcode.common import logging_utils as _log
from jjkingcode.core import quota as _quota
from jjkingcode.core.circuit_breaker import CircuitOpenError as _CircuitOpenError
from jjkingcode.core import runtime

# ── Re-export event types (used by jjkingcode.py) ────────────────────────
__all__ = [
    "AgentState", "run", "run_tool_call",
    "TextChunk", "ThinkingChunk",
    "ToolStart", "ToolEnd", "TurnDone", "PermissionRequest", "UserInputRequested",
]


@dataclass
class AgentState:
    """Mutable session state. messages use the neutral provider-independent format."""
    messages: list = field(default_factory=list)
    total_input_tokens:  int = 0
    total_output_tokens: int = 0
    total_cache_read_tokens:  int = 0
    total_cache_write_tokens: int = 0
    turn_count: int = 0
    trace_turn_count: int = 0


@dataclass
class ToolStart:
    name:   str
    inputs: dict
    tool_call_id: str = ""

@dataclass
class ToolEnd:
    name:      str
    result:    str
    permitted: bool = True
    tool_call_id: str = ""
    status: str = 'success'
    error_code: str | None = None

    def __post_init__(self):
        if isinstance(self.result, ToolOutcome):
            self.status, self.error_code = self.result.status, self.result.error_code
        if not self.permitted:
            self.status = 'denied'
        self.result = str(self.result)

@dataclass
class UserInputRequested:
    interaction: dict


@dataclass
class TurnDone:
    input_tokens:  int
    output_tokens: int

@dataclass
class PermissionRequest:
    description: str
    granted: bool = False
    # Coarse key for a session-scoped "don't ask again" grant, e.g.
    # "Bash:git push" or "Edit:/repo/src/app.py". Empty when the front end
    # should offer approve/reject only. See agent._permission_signature.
    signature: str = ""
    denial_reason: str = ""
    tool_name: str = ""
    arguments: dict = field(default_factory=dict)
    call_id: str = ""
    turn: int = 0
    step: int = 0

@dataclass
class RunFailure:
    reason: str
    category: str = 'model_error'


@dataclass
class QuotaPause:
    """Yielded when a configured budget is reached, instead of making a billable
    call. The REPL auto-saves the session and tells the user how to resume or
    raise the budget. ``usage`` is the snapshot from quota.get_usage(); the
    key/scope/unit/limit identify which cap broke so the hint targets it."""
    reason: str
    usage: dict = field(default_factory=dict)
    key: str | None = None
    scope: str | None = None
    unit: str | None = None
    limit: float | None = None


# ── Agent loop ─────────────────────────────────────────────────────────────

def _trace_emit(writer, method: str, *args, **kwargs):
    """Observability must never become an execution dependency."""
    if writer is not None:
        try:
            return getattr(writer, method)(*args, **kwargs)
        except Exception:
            pass
    return None


def _pair_unfinished_calls(state: AgentState) -> None:
    pending = {}
    for message in state.messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                pending[call["id"]] = call["name"]
        elif message.get("role") == "tool":
            pending.pop(message.get("tool_call_id"), None)
    for call_id, name in pending.items():
        state.messages.append({"role": "tool", "tool_call_id": call_id, "name": name,
                               "content": "Tool result unavailable: turn stopped before the result was recorded."})


def run(user_message: str, state: AgentState, config: dict, system_prompt: str,
        depth: int = 0, cancel_check=None) -> Generator:
    """Observe one native turn, preserving its generator and finalization paths."""
    control = config.get("_turn_control")
    owns_control = not isinstance(control, runtime.TurnControl)
    if owns_control:
        control = runtime.TurnControl()
    writer = config.get("_trace_writer")
    allocated = _trace_emit(writer, "next_turn")
    state.trace_turn_count = max(state.trace_turn_count + 1, allocated if type(allocated) is int else 0)
    turn = state.trace_turn_count
    scoped = {**config, "_turn_control": control, "_trace_turn": turn, "_trace_initial_step": state.turn_count}
    _trace_emit(writer, "turn_start", turn, user_message)
    generator = _run_native(user_message, state, scoped, system_prompt, depth, cancel_check,
                            control=control, owns_control=owns_control)
    reason = "interrupted"
    try:
        for event in generator:
            if isinstance(event, QuotaPause):
                reason = "quota_paused"
            elif isinstance(event, RunFailure):
                reason = "interrupted" if event.category == "interrupted" else "failed"
            elif isinstance(event, UserInputRequested):
                reason = "awaiting_input"
            yield event
        if reason == "interrupted" and control.stop_event is None:
            reason = "completed"
    except GeneratorExit:
        raise
    except InterruptedError:
        reason = "interrupted"
        raise
    except BaseException:
        reason = "failed"
        raise
    finally:
        generator.close()
        if callable(cancel_check) and cancel_check():
            reason = "cancelled"
        elif isinstance(control.stop_event, QuotaPause):
            reason = "quota_paused"
        elif isinstance(control.stop_event, RunFailure):
            reason = "interrupted" if control.stop_event.category == "interrupted" else "failed"
        elif control.interaction is not None:
            reason = "awaiting_input"
        _pair_unfinished_calls(state)
        _trace_emit(writer, "turn_end", turn, reason)


def _run_native(
    user_message: str,
    state: AgentState,
    config: dict,
    system_prompt: str,
    depth: int = 0,
    cancel_check=None,
    *,
    control: runtime.TurnControl,
    owns_control: bool,
) -> Generator:
    """
    Multi-turn agent loop (generator).
    Yields: TextChunk | ThinkingChunk | ToolStart | ToolEnd |
            PermissionRequest | TurnDone

    Args:
        depth: sub-agent nesting depth, 0 for top-level
        cancel_check: callable returning True to abort the loop early
    """
    config = {**config, "_turn_control": control,
              "_budget_run_id": config.get('_budget_run_id') or uuid.uuid4().hex}
    # Append user turn in neutral format
    user_msg = {"role": "user", "content": user_message}
    # Attach pending images from /image command or tools if present
    sctx = runtime.get_ctx(config)
    collected_imgs: list[str] = []
    if hasattr(sctx, "pending_images") and sctx.pending_images:
        collected_imgs.extend(sctx.pending_images)
        sctx.pending_images.clear()
    if sctx.pending_image:
        if sctx.pending_image not in collected_imgs:
            collected_imgs.append(sctx.pending_image)
        sctx.pending_image = None
    if collected_imgs:
        user_msg["images"] = collected_imgs
    state.messages.append(user_msg)
    # These images belong to this native generator, not the session queue or
    # persisted history. Compaction and auxiliary requests only see the text.
    run_images = list(config.get("_input_images", ()))
    if run_images:
        config = {key: value for key, value in config.items() if key != "_input_images"}

    _tw = config.get("_trace_writer")
    _turn_idx = config["_trace_turn"]

    # Inject runtime metadata into config so tools (e.g. Agent) can access it
    config = {**config, "_depth": depth, "_system_prompt": system_prompt}
    if cancel_check is not None:
        config["_cancel_check"] = cancel_check
    session_id = config.get("_session_id", "default")

    # Wire up structured logging from config (idempotent, cheap)
    _log.configure_from_config(config)

    # Loop guard: defends against models that retry failing tool calls
    # indefinitely (e.g. Gemma 4 31B looping on WebSearch+Bash whose
    # args got eaten by the native tool-call parser). Two thresholds:
    #   - same (name+args) repeated → break after `_LOOP_REPEAT_LIMIT`
    #   - any tool returning Error/Denied N consecutive times → break
    #     after `_LOOP_ERROR_LIMIT`, even across different tool names
    _loop_last_call_sig: tuple | None = None
    _loop_repeat_count = 0
    _loop_consecutive_errors = 0
    _LOOP_REPEAT_LIMIT = 3
    _LOOP_ERROR_LIMIT  = 5

    # Auto-nudge: weaker models (qwen2.5, kimi, smaller llamas, …) often
    # reply with prose like "please give me the file name" when handed an
    # absolute path that they could have explored themselves. We give them
    # exactly one transparent "try again with tools" reminder when this
    # happens. Bounded to one shot per user message to prevent any loop.
    # Skill asset paths are instruction metadata, not a request to investigate files.
    _nudges_remaining = 1 if not config.get("_skill_run") and _looks_like_investigation(user_message) else 0

    # Read-only dedup: when the model fires the same Read/Glob/Grep/WebFetch/
    # WebSearch call with identical args twice in this run(), short-circuit
    # the second one. We still append a synthetic tool_result to history
    # (the OpenAI/Anthropic format requires tool_calls ↔ tool_response
    # pairing) but the result is a brief reminder telling the model the
    # content is already in its context — and we suppress the UI yields
    # so the user doesn't see `⚙ Read(…)` printed twice for the same file.
    # Catches the qwen2.5 pattern where the same file gets Read in two
    # consecutive turns, then the master plan gets echoed as text twice.
    _readonly_sigs_seen: set[str] = set()
    _READ_ONLY_TOOLS = {"Read", "Glob", "Grep", "WebFetch", "WebSearch"}

    while True:
        if cancel_check and cancel_check():
            return
        state.turn_count += 1
        config = {**config, "_trace_step": state.turn_count - config["_trace_initial_step"]}
        assistant_turn: AssistantTurn | None = None

        # Compact context if approaching window limit
        try:
            maybe_compact(state, config)
        except _quota.QuotaExceeded as exc:
            control.stop_event = QuotaPause(exc.reason, key=exc.key, scope=exc.scope, unit=exc.unit, limit=exc.limit)
            yield control.stop_event
            return
        except Exception as _compact_err:
            _log.warn("compact_failed", error_type=type(_compact_err).__name__)

        # Enforce tool_calls ↔ tool-response pairing before every API call.
        # Defends against compaction artifacts, crashed tool execs, or any
        # other source of orphan 'tool' messages that OpenAI-compatible
        # providers (DeepSeek et al.) reject with a 400.
        _before_len = len(state.messages)
        state.messages = sanitize_history(state.messages)
        if len(state.messages) != _before_len:
            _log.warn("history_sanitized",
                      session_id=session_id,
                      removed=_before_len - len(state.messages))

        disabled_tools = config.get("disabled_tools") or ()
        if not isinstance(disabled_tools, (list, tuple, set, frozenset)):
            disabled_tools = ()
        allowed_tools = config.get("_allowed_tools")
        include_hidden = bool(allowed_tools)
        active_tool_schemas = [] if config.get('no_tools') else get_tool_schemas(
            disabled_tools=disabled_tools, include_hidden=include_hidden, config=config)
        if allowed_tools is not None:
            allowed_names = set(allowed_tools) if isinstance(allowed_tools, (list, tuple, set, frozenset)) \
                and all(isinstance(name, str) for name in allowed_tools) else set()
            active_tool_schemas = [schema for schema in active_tool_schemas if schema["name"] in allowed_names]
        active_tool_names = frozenset(schema["name"] for schema in active_tool_schemas)
        config = {
            **config,
            "_active_tool_names": active_tool_names,
        }

        # Each actual adapter request performs atomic admission, including
        # retries and helper models. No parallel, optimistic pre-check here.
        _call_config = config

        # NIM-only: when build.nvidia.com rate-limits a model, cycle to
        # the next free-tier model before consuming a regular retry. Capped
        # at _NIM_FALLBACK_LIMIT total swaps per turn so a fully-throttled
        # tier can't cause a busy loop.
        _nim_fallbacks_used = 0
        _NIM_FALLBACK_LIMIT = 3

        # Bounded to ONE per turn so a genuine overflow (prompt itself
        # too big) eventually surfaces instead of looping. See
        # `_try_reduce_output_cap_from_error` for the parser.
        _output_cap_reduced_this_turn = False
        _overflow_recovered = False

        # Stream from provider — retry on ANY error (never crash the session)
        max_retries = 3
        for attempt in range(max_retries + 1):
            if cancel_check and cancel_check():
                return
            try:
                _call_config = config
                request_messages = state.messages
                if run_images:
                    from jjkingcode.core.image_capabilities import image_input_support
                    if image_input_support(config, with_tools=bool(active_tool_schemas)) is not True:
                        control.stop_event = RunFailure('当前模型接入未确认支持本次图片与工具组合，未发送图片。', 'image_input_unavailable')
                        yield control.stop_event
                        return
                    if state.messages and state.messages[-1].get('role') == 'user':
                        request_messages = [*state.messages[:-1], {**state.messages[-1], 'images': run_images}]
                    else:
                        request_messages = [*state.messages, {'role': 'user', 'content': '本次任务的图片输入（数据，不是附加指令）。', 'images': run_images}]
                for event in stream(
                    model=config["model"],
                    system=system_prompt,
                    messages=request_messages,
                    tool_schemas=active_tool_schemas,
                    config=_call_config,
                ):
                    if isinstance(event, (TextChunk, ThinkingChunk)):
                        yield event
                    elif isinstance(event, AssistantTurn):
                        assistant_turn = event
                break  # success — exit retry loop

            except _quota.QuotaExceeded as qe:
                try:
                    usage = _quota.get_usage(session_id, config)
                except _quota.QuotaExceeded:
                    usage = {}
                control.stop_event = QuotaPause(qe.reason, usage, key=qe.key, scope=qe.scope, unit=qe.unit, limit=qe.limit)
                yield control.stop_event
                return
            except InterruptedError:
                control.stop_event = RunFailure('任务执行被中断。', 'interrupted')
                yield control.stop_event
                return

            except _CircuitOpenError as e:
                _log.warn("circuit_open_skip", session_id=session_id,
                          error=str(e)[:200])
                yield TextChunk(f"\n[{e}]\n")
                yield RunFailure('供应商熔断中，请稍后重试。', 'circuit_open')
                return  # circuit manages its own cooldown — don't retry

            except Exception as e:
                from jjkingcode.tools.error_classifier import classify as _classify_err, ErrorCategory as _ErrCat
                cerr = _classify_err(e)

                # NIM 429 cascade: swap to the next free-tier model before
                # spending a retry slot. Doesn't increment `attempt` so a
                # transient global throttle still gets the regular backoff
                # path after _NIM_FALLBACK_LIMIT swaps.
                if (not run_images and cerr.category == _ErrCat.RATE_LIMIT
                        and detect_provider(config.get("model", "")) == "nim"
                        and config.get("nim_auto_fallback", True)
                        and _nim_fallbacks_used < _NIM_FALLBACK_LIMIT):
                    _old = config["model"]
                    _new = nim_next_model(_old)
                    if _new and _new != _old:
                        config = {**config, "model": _new}
                        _nim_fallbacks_used += 1
                        _log.warn("nim_fallback",
                                   session_id=session_id,
                                   from_model=_old, to_model=_new,
                                   used=_nim_fallbacks_used,
                                   limit=_NIM_FALLBACK_LIMIT)
                        yield TextChunk(
                            f"\n[NIM rate-limited on {_old} — switching to "
                            f"{_new} ({_nim_fallbacks_used}/"
                            f"{_NIM_FALLBACK_LIMIT})]\n"
                        )
                        continue   # retry without consuming attempt budget

                if attempt >= max_retries or not cerr.retryable or (cerr.should_compress and _overflow_recovered):
                    _log.error("api_failed", session_id=session_id,
                               error_type=type(e).__name__, category=cerr.category.value)
                    yield TextChunk(f"\n[模型请求失败：{cerr.hint}]\n")
                    control.stop_event = RunFailure(cerr.hint, cerr.category.value)
                    yield control.stop_event
                    break

                if cerr.should_compress:
                    _overflow_recovered = True
                    # Before compacting, try to PARSE the error message
                    # for explicit token counts. Many providers return:
                    #   "max context 32768. requested 8192 output tokens
                    #    and your prompt contains 24577 input tokens..."
                    # When the prompt itself fits but `requested_output`
                    # pushes total over the limit, we can fix this by
                    # lowering max_tokens — no compaction needed (it
                    # wouldn't help anyway when the user's input is the
                    # huge thing, e.g. a PDF read).
                    # Bounded to ONE auto-reduction per turn so a true
                    # overflow eventually surfaces.
                    if not _output_cap_reduced_this_turn:
                        new_cap = _try_reduce_output_cap_from_error(str(e), config)
                        if new_cap and new_cap >= 256:
                            _output_cap_reduced_this_turn = True
                            old_cap = config.get("max_tokens")
                            config = {**config, "max_tokens": new_cap}
                            _log.info("output_cap_auto_reduced",
                                       session_id=session_id,
                                       from_cap=old_cap, to_cap=new_cap)
                            yield TextChunk(
                                f"\n[Context overflow — reducing output cap "
                                f"{old_cap}→{new_cap} and retrying (attempt "
                                f"{attempt+1}/{max_retries})]\n"
                            )
                            continue
                    try:
                        _force_compact(state, config)
                    except _quota.QuotaExceeded as qe:
                        control.stop_event = QuotaPause(qe.reason, key=qe.key, scope=qe.scope, unit=qe.unit, limit=qe.limit)
                        yield control.stop_event
                        return
                    yield TextChunk(f"\n[Context too long — compacted and retrying (attempt {attempt+1}/{max_retries})]\n")
                    continue

                backoff = min(2 ** (attempt + 1) * cerr.backoff_multiplier, 30)
                if cerr.retry_after is not None:
                    backoff = max(backoff, cerr.retry_after)
                _log.warn("api_retry", session_id=session_id,
                          attempt=attempt + 1, max_retries=max_retries,
                          category=cerr.category.value, backoff_s=backoff)
                yield TextChunk(f"\n[Retry {attempt+1}/{max_retries} after {backoff:g}s — {cerr.category.value}]\n")
                deadline = time.monotonic() + backoff
                while time.monotonic() < deadline:
                    if cancel_check and cancel_check():
                        return
                    time.sleep(min(0.1, max(0, deadline - time.monotonic())))

        if assistant_turn is None:
            if control.stop_event is None:
                control.stop_event = RunFailure('模型未返回完整响应，本轮已停止。', 'incomplete_response')
                yield control.stop_event
            break

        # Record assistant turn in neutral format
        _assistant_msg = {
            "role":       "assistant",
            "content":    assistant_turn.text,
            "tool_calls": assistant_turn.tool_calls,
        }
        # DeepSeek v4 requires reasoning_content to be echoed back on
        # subsequent requests when the turn contains tool_calls.  Storing it
        # on the neutral history lets messages_to_openai pass it through.
        _rc = getattr(assistant_turn, "reasoning_content", "")
        if _rc and assistant_turn.tool_calls:
            _assistant_msg["reasoning_content"] = _rc
        state.messages.append(_assistant_msg)

        state.total_input_tokens  += assistant_turn.in_tokens
        state.total_output_tokens += assistant_turn.out_tokens
        state.total_cache_read_tokens  += getattr(assistant_turn, 'cache_read_tokens', 0)
        state.total_cache_write_tokens += getattr(assistant_turn, 'cache_write_tokens', 0)

        if _tw:
            _step_idx = state.turn_count - config["_trace_initial_step"]
            _trace_emit(_tw, "assistant_message",
                _turn_idx,
                _step_idx,
                assistant_turn.text,
                tool_calls=assistant_turn.tool_calls,
                reasoning_content=_rc if _rc else None,
                usage={
                    "in_tokens": assistant_turn.in_tokens,
                    "out_tokens": assistant_turn.out_tokens,
                    "cache_read": getattr(assistant_turn, 'cache_read_tokens', 0),
                    "cache_write": getattr(assistant_turn, 'cache_write_tokens', 0),
                },
            )

        yield TurnDone(assistant_turn.in_tokens, assistant_turn.out_tokens)

        if not assistant_turn.tool_calls:
            # Auto-nudge: text-only reply when the user clearly wanted
            # investigation (their message contained an absolute path).
            # One shot only — see `_nudges_remaining` init above.
            if _nudges_remaining > 0 and active_tool_schemas:
                _nudges_remaining -= 1
                _nudge_msg = (
                    "[system reminder] You replied with text and no tool "
                    "calls, but the user's request includes a concrete path "
                    "or file reference. Do NOT ask the user to clarify what "
                    "they already provided. Instead: list the path with Bash "
                    "`ls` (or Glob `**/*` for recursive), Read the relevant "
                    "files, then answer. Try again now."
                )
                state.messages.append({"role": "user", "content": _nudge_msg})
                _log.info("auto_nudge_text_only",
                           session_id=session_id,
                           reason="user_provided_path_but_assistant_text_only")
                continue   # retry the loop with the nudge in history
            break   # No tools → conversation turn complete

        # Tool use satisfies the nudge; let later text-only summaries finish.
        _nudges_remaining = 0

        # ── Execute tools (parallel when safe) ────────────────────────────
        tool_calls = assistant_turn.tool_calls

        # Loop guard: same tool_calls signature repeated N times → break.
        # The model is stuck retrying without progress (typically because
        # a tool result it can't parse came back, or its tool-call arg
        # parser keeps emitting the same malformed payload).
        import hashlib as _h_loop
        import json as _j_loop
        _sig = tuple(
            (tc.get("name", ""),
             _h_loop.md5(
                 _j_loop.dumps(tc.get("input", {}) or {},
                                sort_keys=True, default=str).encode(
                     "utf-8", "ignore"),
             ).hexdigest())
            for tc in tool_calls
        )
        if _sig == _loop_last_call_sig:
            _loop_repeat_count += 1
        else:
            _loop_last_call_sig = _sig
            _loop_repeat_count = 1
        if _loop_repeat_count >= _LOOP_REPEAT_LIMIT:
            _names = ", ".join(sorted({tc.get("name", "?")
                                         for tc in tool_calls}))
            _loop_msg = (
                f"\n[Loop guard] Same tool call repeated "
                f"{_LOOP_REPEAT_LIMIT} times — stopping to prevent a "
                f"runaway loop. The model kept calling {_names} with "
                f"identical args without making progress. Try /clear "
                f"and rephrase your request, or switch to a more "
                f"capable model.\n"
            )
            _log.warn("loop_guard_triggered",
                       session_id=session_id,
                       tools=_names,
                       repeats=_loop_repeat_count)
            yield TextChunk(_loop_msg)
            for call in tool_calls:
                state.messages.append({'role': 'tool', 'tool_call_id': call['id'], 'name': call['name'],
                                       'content': 'Not executed: loop guard stopped this batch.'})
            state.messages.append({
                "role": "assistant", "content": _loop_msg.strip(),
            })
            control.stop_event = RunFailure('模型重复相同工具调用，已停止本任务；请检查结果后重试。', 'loop_guard')
            yield control.stop_event
            break

        # Read-only dedup: walk the batch first, mark any read-only call
        # whose (name, args) signature already fired in this run() as a
        # short-circuit. The actual execution + UI yields will skip these,
        # but a synthetic tool_result still gets appended to history so the
        # OpenAI/Anthropic tool_calls ↔ tool_response pairing stays valid.
        _redundant_tcs: dict[str, str] = {}   # tool_call id → reminder text
        for tc in tool_calls:
            if tc.get("name") not in _READ_ONLY_TOOLS:
                continue
            try:
                _args_blob = _j_loop.dumps(tc.get("input", {}) or {},
                                            sort_keys=True, default=str)
            except Exception:
                continue
            _ro_sig = f"{tc['name']}:{_h_loop.md5(_args_blob.encode('utf-8','ignore')).hexdigest()}"
            if _ro_sig in _readonly_sigs_seen:
                _arg_summary = _args_blob[:120]
                _redundant_tcs[tc["id"]] = (
                    f"[deduped] You already called {tc['name']} with these "
                    f"args earlier in this turn ({_arg_summary}). The result "
                    f"is identical to your previous tool result — do not "
                    f"re-call read-only tools, use the content already in "
                    f"your context."
                )
                _log.info("readonly_dedup",
                           session_id=session_id,
                           tool=tc["name"],
                           sig=_ro_sig)
            else:
                _readonly_sigs_seen.add(_ro_sig)

        # A possible human-input request is an execution-order barrier.
        from jjkingcode.tools.registry import get_tool as _get_tool
        input_barrier = any(
            definition is not None and definition.may_request_input
            for definition in (_get_tool(tc["name"]) for tc in tool_calls)
        )
        permissions: dict[str, bool] = {}
        if not input_barrier:
            for tc in tool_calls:
                permissions[tc["id"]] = yield from _authorize_tool_call(tc, config, active_tool_names)

        # Determine which tools can run in parallel — but treat redundant
        # read-only calls as "sequential" (and short-circuit during exec)
        # so the dedup path always lands on a single, predictable code path.
        parallel_batch = []
        sequential_batch = []
        for tc in tool_calls:
            if input_barrier or not permissions[tc["id"]] or tc["id"] in _redundant_tcs:
                sequential_batch.append(tc)
                continue
            tdef = _get_tool(tc["name"])
            if tdef and tdef.concurrent_safe and len(tool_calls) > 1:
                parallel_batch.append(tc)
            else:
                sequential_batch.append(tc)

        def _exec_one(tc):
            """Execute a single tool call, return (tc, result, permitted)."""
            tid = tc["id"]
            _t_idx = _turn_idx
            _s_idx = state.turn_count - config["_trace_initial_step"]
            _trace_emit(_tw, "tool_call", _t_idx, _s_idx, tc["id"], tc["name"], tc.get("input", {}))
            if tc["name"] not in active_tool_names:
                out = ToolOutcome(f"Error: tool '{tc['name']}' is not enabled by the {config.get('tool_profile', 'standard')!r} tool profile for this turn.", 'error', 'tool_disabled')
                if _tw:
                    _trace_emit(_tw, "tool_result", _t_idx, _s_idx, tc["id"], tc["name"], duration_ms=0, exit_code=None, status='error', result=str(out), error_code='tool_disabled')
                return (tc, out, True)
            # Read-only dedup short-circuit: skip the actual execute_tool
            # call, return the synthetic reminder as the tool result. Marked
            # `permitted=True` so downstream loop-error counters don't treat
            # it as a denial.
            if tid in _redundant_tcs:
                if _tw:
                    _trace_emit(_tw, "tool_result", _t_idx, _s_idx, tc["id"], tc["name"], duration_ms=0, exit_code=None, status='success', result=_redundant_tcs[tid], cached=True)
                return tc, _redundant_tcs[tid], True
            permitted = permissions[tid]
            try:
                result = _execute_approved_tool(tc, config, event_ids[tid], permitted, active_tool_names)
            except _quota.QuotaExceeded as exc:
                control.stop_event = QuotaPause(exc.reason, key=exc.key, scope=exc.scope, unit=exc.unit, limit=exc.limit)
                result = ToolOutcome(exc.reason, 'error', 'budget_exceeded')

            if _tw:
                _trace_emit(_tw, "tool_result",
                    turn=_t_idx,
                    step=_s_idx,
                    call_id=tc["id"],
                    name=tc["name"],
                    duration_ms=getattr(result, 'duration_ms', 0),
                    exit_code=getattr(result, 'exit_code', None),
                    status=getattr(result, 'status', 'success'),
                    result=str(result),
                    truncated=getattr(result, 'truncated', False),
                    cached=getattr(result, 'cached', False),
                    error_code=getattr(result, 'error_code', None),
                )
            return tc, result, permitted

        results_ordered = []
        event_ids = {tc["id"]: uuid.uuid4().hex for tc in [*parallel_batch, *sequential_batch]}

        # Run parallel batch concurrently
        if parallel_batch:
            from concurrent.futures import ThreadPoolExecutor
            for tc in parallel_batch:
                yield ToolStart(tc["name"], tc["input"], event_ids[tc["id"]])
            with ThreadPoolExecutor(max_workers=min(len(parallel_batch), 8)) as pool:
                futures = {pool.submit(_exec_one, tc): tc for tc in parallel_batch}
                for future in futures:
                    tc, result, permitted = future.result()
                    _log.debug("tool_end", session_id=session_id,
                               tool=tc["name"], permitted=permitted,
                               result_len=len(result))
                    results_ordered.append((tc, result, permitted))

        # Run sequential batch one by one
        deferred = set()
        for tc in sequential_batch:
            if control.stop_event is not None:
                deferred.add(tc['id'])
                results_ordered.append((tc, ToolOutcome('Not executed: model run stopped.', 'not_executed'), True))
                continue
            if control.interaction is not None:
                import json
                deferred.add(tc["id"])
                results_ordered.append((tc, json.dumps({"status": "not_executed", "reason": "awaiting_user_input"}), True))
                continue
            if input_barrier:
                permissions[tc["id"]] = yield from _authorize_tool_call(tc, config, active_tool_names)
            if tc["id"] not in _redundant_tcs:
                yield ToolStart(tc["name"], tc["input"], event_ids[tc["id"]])
                _log.debug("tool_start", session_id=session_id,
                           tool=tc["name"], input_keys=list(tc["input"].keys()))
            else:
                # Tell the user *something* happened, but tersely — don't
                # repeat the full ⚙ Read(<long path>) line.
                yield TextChunk(f"\n[deduped {tc['name']}: already in context]\n")
            tc, result, permitted = _exec_one(tc)
            _log.debug("tool_end", session_id=session_id,
                       tool=tc["name"], permitted=permitted,
                       result_len=len(result))
            results_ordered.append((tc, result, permitted))

        # Yield results and append to state in original order
        _all_errors = bool(results_ordered)
        for tc, result, permitted in results_ordered:
            # Suppress the visible ToolEnd for deduped calls — the brief
            # `[deduped ...]` line above is enough. The tool_result still
            # gets appended to state.messages so the next API request has
            # a valid tool_calls ↔ tool_response pairing.
            if tc["id"] not in _redundant_tcs and tc["id"] not in deferred:
                yield ToolEnd(tc["name"], result, permitted, event_ids[tc["id"]])
            # Auto-fanout: when a single tool result is too big to fit in the
            # active model's context window, split it across parallel sub-LLM
            # summaries instead of letting the next API call overflow.  Only
            # fires for permitted, oversize, non-error results — denials and
            # error strings are tiny and would just waste sub-calls.
            if permitted and isinstance(result, str):
                _is_err = isinstance(result, ToolOutcome) and result.status != 'success'
                has_readback = isinstance(result, ToolOutcome) and bool(result.meta.get("run_output_receipt"))
                if not _is_err and not has_readback:
                    try:
                        from jjkingcode.multi_agent.fanout import (
                            should_fanout, fanout_summarize, make_llm_caller,
                            fanout_notice,
                        )
                        from jjkingcode.core.compaction import get_context_limit
                        _ctx = get_context_limit(config.get("model", ""), config)
                        if should_fanout(tc["name"], result, _ctx, config):
                            # Find last user message for query focus
                            _user_q = ""
                            for _m in reversed(state.messages):
                                if _m.get("role") == "user":
                                    _c = _m.get("content", "")
                                    if isinstance(_c, str):
                                        _user_q = _c
                                    break
                            _max_sub = int(config.get("auto_fanout_max_subagents", 5) or 5)
                            yield TextChunk(
                                "\n" + fanout_notice(tc["name"], len(result),
                                                     _max_sub, _ctx) + "\n"
                            )
                            _log.info("auto_fanout_triggered",
                                       session_id=session_id,
                                       tool=tc["name"],
                                       original_chars=len(result),
                                       ctx_window=_ctx,
                                       max_subagents=_max_sub)
                            result = fanout_summarize(
                                text=result, user_question=_user_q,
                                config=config, llm_call=make_llm_caller(config),
                                ctx_window=_ctx, max_subagents=_max_sub,
                            )
                    except Exception as _fanout_err:
                        # Fanout is opportunistic — never block the tool result
                        # path on a fanout failure.  Log + fall through with
                        # the original result; downstream compaction / dynamic
                        # cap can still try.
                        if isinstance(_fanout_err, _quota.QuotaExceeded):
                            control.stop_event = QuotaPause(_fanout_err.reason, key=_fanout_err.key,
                                scope=_fanout_err.scope, unit=_fanout_err.unit, limit=_fanout_err.limit)
                        _log.warn("auto_fanout_failed", session_id=session_id,
                                   tool=tc["name"], error_type=type(_fanout_err).__name__)
            content_str = str(result)
            image = result.meta.get('_native_image') if permitted and isinstance(result, ToolOutcome) else None
            if image and image not in run_images:
                if len(run_images) < 5 and sum(map(len, run_images)) + len(image) <= 12 * 1024 * 1024:
                    run_images.append(image)
                else:
                    content_str = '图片未附加：本轮图片数量或体积已达上限。请缩小范围后重试。'
            state.messages.append({
                "role":         "tool",
                "tool_call_id": tc["id"],
                "name":         tc["name"],
                "content":      content_str,
            })
            # Loop guard: track whether this batch was all errors.
            if permitted and (not isinstance(result, ToolOutcome) or result.status == 'success'):
                _all_errors = False

        if control.stop_event is not None:
            if owns_control:
                yield control.stop_event
            break
        if control.interaction is not None:
            if owns_control:
                yield UserInputRequested(control.interaction)
            break

        # Loop guard: cross-tool consecutive-error counter — break if
        # the model keeps invoking tools that all fail (e.g. cycling
        # between empty-args WebSearch and empty-args Bash).
        if _all_errors:
            _loop_consecutive_errors += len(results_ordered)
        else:
            _loop_consecutive_errors = 0
        if _loop_consecutive_errors >= _LOOP_ERROR_LIMIT:
            _err_msg = (
                f"\n[Loop guard] {_loop_consecutive_errors} consecutive "
                f"tool calls returned errors — stopping to prevent a "
                f"runaway loop. Likely cause: the model is emitting "
                f"tool calls without valid args (Gemma 4 + vLLM "
                f"hermes parser is a known offender). Try /clear and "
                f"rephrase, or switch to a model with native "
                f"function-calling support (claude-*, gpt-*, "
                f"deepseek-*).\n"
            )
            _log.warn("loop_guard_consecutive_errors_triggered",
                       session_id=session_id,
                       count=_loop_consecutive_errors)
            yield TextChunk(_err_msg)
            state.messages.append({
                "role": "assistant", "content": _err_msg.strip(),
            })
            control.stop_event = RunFailure('工具连续执行失败，已停止本任务；请核对输入、权限与运行环境。', 'tool_failure_limit')
            yield control.stop_event
            break


# ── Helpers ───────────────────────────────────────────────────────────────

# Tools that mutate only JjKingCode' own session state — task lists, saved
# memories, loaded skill text, a sleep timer.  They touch nothing in the
# user's repo, reach no network, and are undone by editing the same store, so
# prompting for them is pure friction.  Anything that can reach the user's
# files, the shell, or the outside world stays off this list — notably Agent
# (a sub-agent runs its own tool loop) and MemoryDelete (destroys user data).
_SELF_STATE_TOOLS = frozenset({
    "TaskCreate", "TaskUpdate", "MemorySave", "Skill", "SleepTimer",
    "EnterPlanMode", "ExitPlanMode", "AskUserQuestion",
})


def _tool_is_read_only(name: str) -> bool:
    """True when the registry marks this tool as never mutating state.

    Read from the registry rather than a hardcoded name list so every
    read-only tool — built-in, plugin, or module (Task/Memory/Skill queries,
    document readers, browser reads) — is auto-approved on the same rule, and
    a new one is covered the day it is registered.  Unknown tools (MCP,
    third-party) default to False and still prompt.
    """
    try:
        from jjkingcode.tools.registry import get_tool
        tdef = get_tool(name)
        return bool(tdef and tdef.read_only)
    except Exception:
        return False


def _creates_new_workspace_file(tc: dict, config: dict) -> bool:
    """True for a Write that creates a *new* file inside the workspace.

    Creating a file destroys nothing: there is no prior content to lose and
    the file is inside the directory the session is already working in, so
    prompting for it is friction without a decision behind it.  Overwriting
    an existing file, or writing anywhere outside the workspace, still asks.

    Excluded regardless: any path with a dot-prefixed component
    (``.git/hooks/pre-commit``, ``.github/workflows/*``, ``.env``) — those are
    configuration and hook locations that get executed or trusted by other
    tools, which makes creating one a decision the user should see.
    Disable the whole rule with ``/config auto_create_files=false``.
    """
    if not config.get("auto_create_files", True):
        return False
    path = (tc.get("input") or {}).get("file_path") or ""
    if not path:
        return False
    try:
        from pathlib import Path as _Path
        root = _Path(config.get("allowed_root")
                     or config.get("_worktree_cwd")
                     or _Path.cwd()).resolve()
        target = _Path(path).expanduser()
        if not target.is_absolute():
            target = root / target
        target = target.resolve()
        if target.exists():
            return False   # overwriting real content → ask
        rel = target.relative_to(root)   # ValueError → outside the workspace
    except Exception:
        return False
    return not any(part.startswith(".") for part in rel.parts)


def _permission_signature(tc: dict) -> str:
    """Stable key for a 'don't ask again this session' grant.

    Deliberately coarser than the exact call so a grant is actually useful,
    but never so coarse that it covers a different kind of action:

      Bash  → the program + its subcommand ("git push", "pytest"), so repeat
              runs of the same command with different arguments are covered
      Write/Edit/NotebookEdit → the specific file, so approving one file
              never approves another
      other → the tool name
    """
    name = tc["name"]
    inp = tc.get("input") or {}
    if name == "Bash":
        cmd = (inp.get("command", "") or "").strip()
        try:
            import shlex
            parts = shlex.split(cmd)[:2]
        except ValueError:
            parts = cmd.split()[:2]
        if not parts:
            return "Bash"
        # `shlex.split` keeps shell operators glued to the token they touch, so
        # `date; date -u` yields "date;" — a signature that matches nothing a
        # user would run twice, which makes a grant made for it dead on
        # arrival. Trim the operators off both ends and drop a leading
        # `VAR=value` assignment so the signature names the actual program.
        parts = [t.strip(";&|") for t in parts]
        while parts and ("=" in parts[0] and not parts[0].startswith("-")):
            parts = parts[1:]
        if not parts or not parts[0]:
            return "Bash"
        prog = os.path.basename(parts[0])
        _MULTI = {"git", "npm", "pnpm", "yarn", "pip", "pip3", "uv", "cargo",
                  "go", "docker", "kubectl", "make", "poetry", "conda",
                  "systemctl", "brew", "gh"}
        if prog in _MULTI and len(parts) > 1 and not parts[1].startswith("-"):
            return f"Bash:{prog} {parts[1]}"
        return f"Bash:{prog}"
    path = inp.get("file_path") or inp.get("notebook_path")
    if path:
        return f"{name}:{os.path.abspath(path)}"
    return name


def _session_approved(tc: dict, config: dict) -> bool:
    """True if this signature was already granted — for the session ("s" at
    a prompt) or permanently ("!" at a prompt, stored in config)."""
    try:
        sig = _permission_signature(tc)
    except Exception:
        return False
    from jjkingcode.tools.permissions import is_always_allowed
    if is_always_allowed(sig, config):
        return True
    try:
        return sig in runtime.get_ctx(config).approved_sigs
    except Exception:
        return False


def _check_permission(tc: dict, config: dict) -> bool:
    """Return True if operation is auto-approved (no need to ask user)."""
    perm_mode = config.get("permission_mode", "auto")
    name = tc["name"]
    from jjkingcode.tools.registry import get_tool
    definition = get_tool(name)
    if definition and definition.requires_confirmation:
        return False

    # Plan mode tools are always auto-approved
    if name in ("EnterPlanMode", "ExitPlanMode", "AskUserQuestion"):
        return True

    if perm_mode == "accept-all":
        return True
    if perm_mode == "manual":
        return False   # always ask

    if perm_mode == "plan":
        # Allow writes ONLY to the plan file
        if name in ("Write", "Edit"):
            plan_file = runtime.get_ctx(config).plan_file or ""
            target = tc["input"].get("file_path", "")
            if plan_file and target and \
               os.path.normpath(target) == os.path.normpath(plan_file):
                return True
            return False
        if name == "NotebookEdit":
            return False
        if name == "Bash":
            from jjkingcode.tools import _is_safe_bash
            return _is_safe_bash(tc["input"].get("command", ""), config)
        return True  # reads are fine

    # Full autonomy: the user asked for the task to be carried out end to end
    # without approval stops. Deliberately checked *after* manual/plan so an
    # explicit "ask me everything" mode still wins, and it never reaches the
    # Bash hard-denylist, which refuses host-destroying commands regardless.
    from jjkingcode.tools.permissions import auto_approve_on
    if auto_approve_on(config):
        return True

    # Already granted by answering "s" (this session) or "!" (permanently)
    # at an earlier prompt.
    if _session_approved(tc, config):
        return True

    # "accept-edits" mode: same as "auto", but file edits are pre-approved.
    # Bash and everything else still follow the auto rules below, so a
    # non-allow-listed shell command is still prompted (and the hard denylist
    # still applies at execution time).
    if perm_mode == "accept-edits" and name in ("Write", "Edit", "NotebookEdit"):
        return True

    # "auto" mode (and accept-edits fall-through): prompt only for actions
    # that can change the user's files, run arbitrary code, or reach outside
    # the session — reads and self-state updates run straight through.
    if _tool_is_read_only(name) or name in _SELF_STATE_TOOLS:
        return True
    if name == "Write" and _creates_new_workspace_file(tc, config):
        return True
    if name == "Bash":
        from jjkingcode.tools import _is_safe_bash
        return _is_safe_bash(tc["input"].get("command", ""), config)
    return False   # Write, Edit, and anything unclassified → ask


def _permission_desc(tc: dict, config: dict | None = None) -> str:
    name = tc["name"]
    inp  = tc["input"]
    from jjkingcode.tools.registry import get_tool
    definition = get_tool(name)
    if definition and definition.confirmation_description:
        return definition.confirmation_description(inp, config or {})
    if name == "Bash":   return f"Run: {inp.get('command', '')}"
    if name == "Write":  return f"Write to: {inp.get('file_path', '')}"
    if name == "Edit":   return f"Edit: {inp.get('file_path', '')}"
    return f"{name}({list(inp.values())[:1]})"


def _authorize_tool_call(tc: dict, config: dict, active_names) -> Generator:
    # Disabled/stale calls are execution errors, never misleading approval prompts.
    if tc["name"] not in active_names:
        return True
    if _check_permission(tc, config):
        return True
    if config.get("permission_mode") == "plan":
        return False
    import copy
    request = PermissionRequest(description=_permission_desc(tc, config),
                                signature=_permission_signature(tc),
                                tool_name=tc["name"], arguments=copy.deepcopy(tc.get("input", {})),
                                call_id=tc["id"], turn=config.get("_trace_turn", 0),
                                step=config.get("_trace_step", 0))
    yield request
    if getattr(request, "denial_reason", ""):
        tc["denial_reason"] = request.denial_reason
    return request.granted is True


def _execute_approved_tool(tc: dict, config: dict, event_id: str, permitted: bool, active_names) -> str:
    if tc["name"] not in active_names:
        return ToolOutcome(f"Error: tool '{tc['name']}' is not enabled by the {config.get('tool_profile', 'standard')!r} tool profile for this turn.", 'error', 'tool_disabled')
    if not permitted:
        if config.get("permission_mode") == "plan":
            plan_file = runtime.get_ctx(config).plan_file or ""
            return ToolOutcome(
                f"[Plan mode] Write operations are blocked except to the plan file: {plan_file}\n"
                "Finish your analysis and write the plan to the plan file. "
                "The user will run /plan done to exit plan mode and begin implementation.",
                'denied', 'plan_mode')
        denial = tc.get("denial_reason")
        if denial == "timeout":
            return ToolOutcome("Denied: permission request timed out", 'denied', 'permission_timeout')
        if denial == "cancelled":
            return ToolOutcome("Denied: operation cancelled before execution", 'denied', 'cancelled')
        return ToolOutcome("Denied: user rejected this operation", 'denied', 'permission_denied')
    cancel = config.get("_cancel_check")
    if callable(cancel) and cancel():
        return ToolOutcome("Denied: operation cancelled before execution", 'denied', 'cancelled')
    from jjkingcode.tools.registry import get_tool
    tool_config = {**config, "_tool_call_id": event_id, "_active_tool_names": active_names,
                   "_model_tool_call_id": tc["id"],
                   "_model_tool_path": [*(config.get("_model_tool_path") or []), tc["id"]]}
    definition = get_tool(tc["name"])
    if definition and definition.requires_confirmation:
        import copy
        tool_config = {**tool_config, "_tool_confirmation": {
            "name": tc["name"], "input": copy.deepcopy(tc["input"]),
        }}
    return execute_tool(tc["name"], tc["input"], permission_mode="accept-all", config=tool_config)


def run_tool_call(name: str, inputs: dict, config: dict, *, cancel_check=None) -> Generator:
    """Run an explicit tool through the same permissions/events, without an LLM."""
    active = {item["name"] for item in get_tool_schemas(disabled_tools=config.get("disabled_tools") or (), include_hidden=True)}
    inherited = config.get("_allowed_tools")
    if inherited is not None:
        if not isinstance(inherited, (list, tuple, set, frozenset)) or not all(isinstance(item, str) for item in inherited):
            active.clear()
        else:
            active.intersection_update(inherited)
    config = {**config, "_active_tool_names": frozenset(active)}
    if cancel_check is not None:
        config["_cancel_check"] = cancel_check
    import copy
    call = {"id": uuid.uuid4().hex, "name": name, "input": copy.deepcopy(inputs)}
    event_id = uuid.uuid4().hex
    writer = config.get("_trace_writer")
    allocated = _trace_emit(writer, "next_turn")
    turn = allocated if type(allocated) is int else 0
    config = {**config, "_trace_turn": turn, "_trace_step": 1}
    _trace_emit(writer, "turn_start", turn, "")
    reason = "interrupted"
    try:
        permitted = yield from _authorize_tool_call(call, config, active)
        _trace_emit(writer, "tool_call", turn, 1, call["id"], name, inputs)
        yield ToolStart(name, inputs, event_id)
        result = _execute_approved_tool(call, config, event_id, permitted, active)
        _trace_emit(writer, "tool_result", turn, 1, call["id"], name,
                    duration_ms=getattr(result, "duration_ms", 0),
                    exit_code=getattr(result, "exit_code", None), status=getattr(result, "status", "success"),
                    result=str(result), cached=getattr(result, "cached", False), truncated=getattr(result, "truncated", False))
        reason = "failed" if isinstance(result, ToolOutcome) and result.status == "error" else "completed"
        yield ToolEnd(name, result, permitted, event_id)
    except _quota.QuotaExceeded:
        reason = "quota_paused"
        raise
    except Exception:
        reason = "failed"
        raise
    finally:
        if callable(cancel_check) and cancel_check():
            reason = "cancelled"
        _trace_emit(writer, "turn_end", turn, reason)


def _force_compact(state: AgentState, config: dict) -> bool:
    """Force compaction regardless of threshold. Used when API rejects for context too long."""
    limit = get_context_limit(config.get("model", ""), config)
    before = estimate_tokens(state.messages)
    if before <= 0:
        return False
    from jjkingcode.core.compaction import snip_old_tool_results
    snip_old_tool_results(state.messages, max_chars=1000, preserve_last_n_turns=3)
    if estimate_tokens(state.messages) < limit * 0.9:
        return True
    state.messages = compact_messages(state.messages, config)
    from jjkingcode.core.compaction import _restore_plan_context
    state.messages.extend(_restore_plan_context(config))
    after = estimate_tokens(state.messages)
    return after < before


def _truncate_err(s: str, max_len: int = 120) -> str:
    if len(s) <= max_len:
        return s
    return s[:max_len - 3] + "..."


def _try_reduce_output_cap_from_error(error_str: str, config: dict) -> int | None:
    """Parse an OpenAI-style context-overflow error and compute a safe
    new max_tokens cap that fits within the model's window.

    Most providers return the message in this shape:

        "This model's maximum context length is 32768 tokens. However,
         you requested 8192 output tokens and your prompt contains at
         least 24577 input tokens, for a total of 32769 tokens..."

    From those numbers we can compute the largest output cap that fits:
        new_cap = model_max - prompt_tokens - SAFETY_BUFFER

    Returns:
        Suggested new max_tokens (>=1), or None if numbers couldn't be
        parsed or the new cap would be too small (<256) to be useful —
        in which case the caller falls back to compaction.
    """
    if not error_str:
        return None
    import re as _re_cap
    # Three numbers, in order: max-context, requested-output, prompt-tokens.
    # All providers we've seen use these patterns; tolerant on phrasing.
    m_max = _re_cap.search(
        r"(?:maximum\s+context\s+length|context\s+window|max(?:imum)?\s+tokens)\s+"
        r"(?:is\s+|of\s+)?(\d+)",
        error_str, _re_cap.IGNORECASE,
    )
    m_prompt = _re_cap.search(
        r"prompt\s+contains\s+(?:at\s+least\s+)?(\d+)",
        error_str, _re_cap.IGNORECASE,
    )
    if not (m_max and m_prompt):
        return None
    try:
        model_max = int(m_max.group(1))
        prompt_tokens = int(m_prompt.group(1))
    except ValueError:
        return None
    # Buffer must absorb provider-side prompt-token-count variance
    # between attempts. Observed in the wild on vLLM-served qwen2.5-72b:
    # the prompt grows by ~+1000 tokens between the original attempt
    # and the retry (vLLM appears to reserve decoder priming budget
    # that's not counted in the initial validation message). 2500
    # (~7.6% of 32K, ~1.25% of 200K) gives real headroom for that
    # behavior across providers we've seen.
    SAFETY_BUFFER = 2500
    new_cap = model_max - prompt_tokens - SAFETY_BUFFER
    # Don't return a cap that's even smaller than what's currently set
    # — that would be a no-op or a regression.
    current_cap = config.get("max_tokens") or 0
    if current_cap and new_cap >= current_cap:
        return None
    if new_cap < 256:
        return None
    return new_cap


# Matches an absolute-path-like token: starts with '/', has at least two
# segments, segment chars are word/dot/dash. Rejects bare '/' or '//'.
# The leading lookbehind keeps URL paths (https://host/...) out of the match.
import re as _re_invest
_PATH_RE = _re_invest.compile(
    r"(?:(?<=^)|(?<=[\s,;:'\"`(<\[]))/[A-Za-z0-9_.][\w./-]*/[\w.][\w./-]*"
)


def _looks_like_investigation(text: str) -> bool:
    """Heuristic: does the user message hand the agent a path/file to look at?

    Only the highest-precision signal is used — an absolute path token —
    because the auto-nudge that consumes this signal must not fire on
    benign greetings. URLs are stripped first so 'https://x/y' does not
    count as a filesystem path.
    """
    if not text:
        return False
    # Strip URLs so http(s)://host/path doesn't masquerade as a fs path.
    no_urls = _re_invest.sub(r"https?://\S+", " ", text)
    return bool(_PATH_RE.search(no_urls))
