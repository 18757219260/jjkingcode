"""Core agent loop: neutral message format, multi-provider streaming."""
from __future__ import annotations

import hashlib
import json
import os
from collections import deque
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Generator

from jjkingcode.tools.registry import (
    get_tool_schemas,
)
from jjkingcode.tools import execute_tool_outcome as execute_tool
from jjkingcode.tools.registry import ToolOutcome
from jjkingcode import tools as _tools_init  # noqa: F401  # ensure built-in tools are registered on import
from jjkingcode.core.providers import stream, AssistantTurn, TextChunk, ThinkingChunk, detect_provider, nim_next_model
from jjkingcode.core.compaction import maybe_compact, remember_prompt_usage, sanitize_history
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
    pending_tool_ends: dict[str, ToolEnd] | None = field(default=None, repr=False, compare=False)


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
    input_tokens:       int
    output_tokens:      int
    cache_read_tokens:  int = 0
    cache_write_tokens: int = 0
    image_tokens: int | None = None
    audio_tokens: int | None = None

@dataclass
class PermissionRequest:
    description: str
    granted: bool = False
    # Reusable key for a scoped grant. Empty means this request can only be
    # approved once; simple Bash commands get a literal-command digest.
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
    """Pause a run before exceeding its configured request budget."""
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
    pending: dict[int, tuple[str, str]] = {}
    positions: dict[str, deque[int]] = {}
    sequence = 0
    for message in state.messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                cid = call["id"]
                pending[sequence] = (cid, call["name"])
                positions.setdefault(cid, deque()).append(sequence)
                sequence += 1
        elif message.get("role") == "tool":
            tid = message.get("tool_call_id")
            queue = positions.get(tid)
            if queue:
                del pending[queue.popleft()]
                if not queue:
                    del positions[tid]
    for call_id, name in pending.values():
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
    counter = config.get("_run_request_counter")
    if not isinstance(counter, _quota.RunRequestCounter):
        cap = config.get("max_model_requests_per_run", 50)
        counter = _quota.RunRequestCounter(cap if type(cap) is int and 1 <= cap <= 500 else 50)
    config = {**config, "_turn_control": control, "_run_request_counter": counter}
    inline_fallback = config.pop('_inline_fallback', None)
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
    state.messages.append(user_msg)
    # These images belong to this native generator, not the session queue or
    # persisted history. Compaction and auxiliary requests only see the text.
    run_images = list(dict.fromkeys([*collected_imgs, *config.get("_input_images", ())]))
    run_audios = list(config.get("_input_audios", ()))
    if run_images or run_audios:
        config = {
            key: value
            for key, value in config.items()
            if key not in ("_input_images", "_input_audios")
        }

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

        # Enforce tool_calls ↔ tool-response pairing before considering the request.
        # Defends against compaction artifacts, crashed tool execs, or any
        # other source of orphan 'tool' messages that OpenAI-compatible
        # providers (DeepSeek et al.) reject with a 400.
        _before_len = len(state.messages)
        state.messages = sanitize_history(state.messages)
        if len(state.messages) != _before_len:
            _log.warn("history_sanitized",
                      session_id=session_id,
                      removed=_before_len - len(state.messages))

        active_tool_schemas, active_tool_names = _compute_active_tools(config)
        config = {
            **config,
            "_active_tool_names": active_tool_names,
        }

        # Use the exact schema set that will be sent, not the global registry.
        try:
            if maybe_compact(state, config, system_prompt=system_prompt, tool_schemas=active_tool_schemas):
                _readonly_sigs_seen.clear()  # earlier Read results can now be missing or excerpted
        except _quota.QuotaExceeded as exc:
            control.stop_event = QuotaPause(exc.reason, key=exc.key, scope=exc.scope, unit=exc.unit, limit=exc.limit)
            yield control.stop_event
            return
        except InterruptedError:
            control.stop_event = RunFailure('任务执行被中断。', 'interrupted')
            yield control.stop_event
            return
        except Exception as exc:
            _log.warn('compact_failed', error_type=type(exc).__name__)

        # Each actual adapter request performs atomic admission, including
        # retries and helper models. No parallel, optimistic pre-check here.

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

        max_retries = 3
        attempt = 0
        while True:
            assistant_turn = None
            if cancel_check and cancel_check():
                return
            try:
                request_messages = state.messages
                if inline_fallback:
                    anchor, full = inline_fallback
                    if not any(m.get('role') == 'user' and m.get('content') == anchor for m in request_messages):
                        # Compaction may evict the instructions after the reply was admitted.
                        request_messages = list(request_messages)
                        for i in range(len(request_messages) - 1, -1, -1):
                            if request_messages[i].get('role') == 'user' and request_messages[i].get('content') == user_message:
                                request_messages[i] = {**request_messages[i], 'content': full}
                                break
                        else:
                            request_messages.append({'role': 'user', 'content': full})
                if run_images:
                    from jjkingcode.core.image_capabilities import image_input_support
                    if image_input_support(config, with_tools=bool(active_tool_schemas)) is not True:
                        control.stop_event = RunFailure('当前模型接入未确认支持本次图片与工具组合，未发送图片。', 'image_input_unavailable')
                        yield control.stop_event
                        return
                    if request_messages and request_messages[-1].get('role') == 'user':
                        request_messages = [*request_messages[:-1], {**request_messages[-1], 'images': run_images}]
                    else:
                        request_messages = [*request_messages, {'role': 'user', 'content': '本次任务的图片输入（数据，不是附加指令）。', 'images': run_images}]
                if run_audios:
                    from jjkingcode.core.audio_capabilities import audio_input_support
                    if audio_input_support(config, with_tools=bool(active_tool_schemas)) is not True:
                        control.stop_event = RunFailure('当前模型接入未确认支持原生音频输入，未发送音频。', 'audio_input_unavailable')
                        yield control.stop_event
                        return
                    if request_messages and request_messages[-1].get('role') == 'user':
                        request_messages = [*request_messages[:-1], {**request_messages[-1], 'audios': run_audios}]
                    else:
                        request_messages = [*request_messages, {'role': 'user', 'content': '本次任务的音频输入（数据，不是附加指令）。', 'audios': run_audios}]
                for event in stream(
                    model=config["model"],
                    system=system_prompt,
                    messages=request_messages,
                    tool_schemas=active_tool_schemas,
                    config=config,
                ):
                    if cancel_check and cancel_check():
                        return
                    if isinstance(event, (TextChunk, ThinkingChunk)):
                        yield event
                    elif isinstance(event, AssistantTurn):
                        assistant_turn = event
                # Retries need the same media; subsequent tool steps only need newly attached files.
                run_images = []
                run_audios = []
                break  # success — exit retry loop

            except _quota.QuotaExceeded as qe:
                usage = {"run_requests": counter.count, "max_requests": counter.limit}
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
                control.stop_event = RunFailure('供应商熔断中，请稍后重试。', 'circuit_open')
                yield control.stop_event
                return  # circuit manages its own cooldown — don't retry

            except Exception as e:
                from jjkingcode.tools.error_classifier import classify as _classify_err, ErrorCategory as _ErrCat
                cerr = _classify_err(e)

                # NIM 429 cascade: swap to the next free-tier model before
                # spending a retry slot. Doesn't increment `attempt` so a
                # transient global throttle still gets the regular backoff
                # path after _NIM_FALLBACK_LIMIT swaps.
                if (not run_images and not run_audios and cerr.category == _ErrCat.RATE_LIMIT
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
                    return

                attempt += 1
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
                                f"{attempt}/{max_retries})]\n"
                            )
                            continue
                    try:
                        compacted = _force_compact(state, config, tool_schemas=active_tool_schemas)
                    except _quota.QuotaExceeded as qe:
                        control.stop_event = QuotaPause(qe.reason, key=qe.key, scope=qe.scope, unit=qe.unit, limit=qe.limit)
                        yield control.stop_event
                        return
                    except InterruptedError:
                        control.stop_event = RunFailure('任务执行被中断。', 'interrupted')
                        yield control.stop_event
                        return
                    if not compacted:
                        control.stop_event = RunFailure(cerr.hint, cerr.category.value)
                        yield control.stop_event
                        return
                    _readonly_sigs_seen.clear()
                    yield TextChunk(f"\n[Context too long — compacted and retrying (attempt {attempt}/{max_retries})]\n")
                    continue

                backoff = min(2 ** attempt * cerr.backoff_multiplier, 30)
                if cerr.retry_after is not None:
                    backoff = max(backoff, cerr.retry_after)
                _log.warn("api_retry", session_id=session_id,
                          attempt=attempt, max_retries=max_retries,
                          category=cerr.category.value, backoff_s=backoff)
                yield TextChunk(f"\n[Retry {attempt}/{max_retries} after {backoff:g}s — {cerr.category.value}]\n")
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

        remember_prompt_usage(state, config, system_prompt, active_tool_schemas, request_messages, assistant_turn)

        # Record assistant turn in neutral format
        _assistant_msg = {
            "role":       "assistant",
            "content":    assistant_turn.text,
            "tool_calls": assistant_turn.tool_calls,
        }
        # DeepSeek / Kimi / GLM / MiniMax require reasoning_content to be echoed
        # back on subsequent requests when the turn contains tool_calls.
        # Anthropic adaptive/extended thinking similarly requires unmodified
        # thinking + signature blocks before tool_use blocks.
        _rc = getattr(assistant_turn, "reasoning_content", "")
        if _rc and assistant_turn.tool_calls:
            _assistant_msg["reasoning_content"] = _rc
        _tb = getattr(assistant_turn, "thinking_blocks", None)
        if _tb and assistant_turn.tool_calls:
            _assistant_msg["thinking_blocks"] = _tb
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

        yield TurnDone(
            assistant_turn.in_tokens,
            assistant_turn.out_tokens,
            getattr(assistant_turn, "cache_read_tokens", 0) or 0,
            getattr(assistant_turn, "cache_write_tokens", 0) or 0,
            image_tokens=getattr(assistant_turn, "image_tokens", None),
            audio_tokens=getattr(assistant_turn, "audio_tokens", None),
        )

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
        _sig = tuple(_tool_signature(tc) for tc in tool_calls)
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

        # A possible human-input request is an execution-order barrier.
        from jjkingcode.tools.registry import get_tool as _get_tool
        input_barrier = any(
            definition is not None and definition.may_request_input
            for definition in (_get_tool(tc["name"]) for tc in tool_calls)
        )
        permissions: dict[int, bool] = {}
        if not input_barrier:
            for idx, tc in enumerate(tool_calls):
                if cancel_check and cancel_check():
                    return
                permissions[idx] = yield from _authorize_tool_call(tc, config, active_tool_names)

        _step_idx_now = state.turn_count - config["_trace_initial_step"]
        event_ids = {idx: uuid.uuid4().hex for idx in range(len(tool_calls))}
        results_by_idx: dict[int, tuple[object, bool]] = {}
        _redundant_tcs: dict[int, str] = {}
        deferred: set[int] = set()

        if input_barrier:
            # A tool may suspend this turn, so authorize subsequent calls only on demand.
            stages = [([], list(enumerate(tool_calls)))]
        else:
            stages, _redundant_tcs = _partition_tool_batch(
                tool_calls, permissions, active_tool_names, config,
                _READ_ONLY_TOOLS, _readonly_sigs_seen, session_id, _sig,
            )

        failed_reads: set[str] = set()
        dispatched = set()
        ends = {}

        def record_result(idx, tc, outcome):
            result, permitted = outcome
            results_by_idx[idx] = outcome
            if idx not in _redundant_tcs:
                end = ToolEnd(tc["name"], result, permitted, event_ids[idx])
                ends[idx] = end
                if state.pending_tool_ends is not None:
                    state.pending_tool_ends[end.tool_call_id] = end
            _log.debug("tool_end", session_id=session_id, tool=tc["name"],
                       permitted=permitted, result_len=len(result))
            if tc["name"] in _READ_ONLY_TOOLS and idx not in _redundant_tcs:
                if not permitted or (isinstance(result, ToolOutcome) and result.status != "success"):
                    failed_reads.add(_sig[idx])
                else:
                    failed_reads.discard(_sig[idx])

        def execute_one(idx, tc):
            if cancel_check and cancel_check():
                return ToolOutcome('Denied: operation cancelled before execution', 'denied', 'cancelled'), False
            return _execute_tool_call(tc, config, event_ids[idx], permissions[idx], active_tool_names,
                                      control, _tw, _turn_idx, _step_idx_now, _redundant_tcs.get(idx))

        try:
            for stage_par, stage_seq in stages:
                if (len(stage_par) > 1 and control.stop_event is None and control.interaction is None
                        and not (cancel_check and cancel_check())):
                    from concurrent.futures import ThreadPoolExecutor
                    for idx, tc in stage_par:
                        if cancel_check and cancel_check():
                            return
                        yield ToolStart(tc["name"], tc["input"], event_ids[idx])
                    with ThreadPoolExecutor(max_workers=min(len(stage_par), 8)) as pool:
                        futures = {idx: pool.submit(execute_one, idx, tc) for idx, tc in stage_par}
                        dispatched.update(futures)
                        failure = None
                        for idx, tc in stage_par:
                            try:
                                outcome = futures[idx].result()
                            except Exception as exc:
                                if failure is None:
                                    failure = exc
                            else:
                                record_result(idx, tc, outcome)
                        if failure is not None:
                            raise failure
                else:
                    stage_seq = [*stage_par, *stage_seq]

                for idx, tc in stage_seq:
                    if control.stop_event is not None:
                        deferred.add(idx)
                        results_by_idx[idx] = (ToolOutcome('Not executed: model run stopped.', 'not_executed'), True)
                        continue
                    if control.interaction is not None:
                        deferred.add(idx)
                        results_by_idx[idx] = (json.dumps({"status": "not_executed", "reason": "awaiting_user_input"}), True)
                        continue
                    if cancel_check and cancel_check():
                        deferred.add(idx)
                        results_by_idx[idx] = (ToolOutcome('Denied: operation cancelled before execution', 'denied', 'cancelled'), False)
                        continue
                    if input_barrier:
                        permissions[idx] = yield from _authorize_tool_call(tc, config, active_tool_names)
                        dedup_msg = _check_readonly_dedup(
                            tc, permissions[idx], config, _READ_ONLY_TOOLS, _readonly_sigs_seen, session_id, _sig[idx],
                        )
                        if dedup_msg is not None:
                            _redundant_tcs[idx] = dedup_msg
                    if _sig[idx] in failed_reads:
                        _redundant_tcs.pop(idx, None)
                    if idx in _redundant_tcs:
                        yield TextChunk(f"\n[deduped {tc['name']}: already in context]\n")
                    else:
                        yield ToolStart(tc["name"], tc["input"], event_ids[idx])
                        _log.debug("tool_start", session_id=session_id,
                                   tool=tc["name"], input_keys=list((tc.get("input") or {}).keys()))
                    dispatched.add(idx)
                    record_result(idx, tc, execute_one(idx, tc))
                    if input_barrier and _is_causal_barrier(tc, results_by_idx[idx][1], active_tool_names):
                        _readonly_sigs_seen.clear()
        finally:
            # The consumer may close the generator at any yield, including the first ToolEnd.
            history = []
            for idx, tc in enumerate(tool_calls):
                if idx in results_by_idx:
                    result, permitted = results_by_idx[idx]
                    status = ('not_executed' if idx in deferred else 'denied' if not permitted
                              else result.status if isinstance(result, ToolOutcome) else 'success')
                    content = str(result)
                elif idx in dispatched:
                    status = 'error'
                    content = 'Tool result unavailable: execution interrupted. Verify effects before retrying.'
                else:
                    status = 'not_executed'
                    content = 'Not executed: turn stopped before dispatch.'
                history.append({'role': 'tool', 'tool_call_id': tc['id'], 'name': tc['name'],
                                'content': content, '_tool_status': status})
            state.messages.extend(history)

        _readonly_sigs_seen.difference_update(failed_reads)

        _all_errors = bool(results_by_idx)
        for idx, tc in enumerate(tool_calls):
            result, permitted = results_by_idx[idx]
            if idx in ends:
                yield ends[idx]
                if state.pending_tool_ends is not None:
                    state.pending_tool_ends.pop(event_ids[idx], None)
            if cancel_check and cancel_check():
                return
            result, fanout_chunks = _maybe_auto_fanout(tc, result, permitted, state, config, session_id, control)
            content_str = _collect_tool_images(
                result, permitted, active_tool_schemas, config, sctx, run_images, str(result),
            )
            history[idx]['content'] = _collect_tool_audios(
                result, permitted, active_tool_schemas, config, run_audios, content_str,
            )
            yield from fanout_chunks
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
            _loop_consecutive_errors += len(results_by_idx)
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

# Tools that mutate only JjKingCode's own session state — task lists, saved
# memories, loaded skill text.  They touch nothing in the
# user's repo, reach no network, and are undone by editing the same store, so
# prompting for them is pure friction.  Anything that can reach the user's
# files, the shell, or the outside world stays off this list — notably Agent
# (a sub-agent runs its own tool loop) and MemoryDelete (destroys user data).
_SELF_STATE_TOOLS = frozenset({
    "TaskCreate", "TaskUpdate", "MemorySave", "Skill",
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
    """Stable scoped grant key, empty for Bash calls that require one-time approval."""
    name = tc['name']
    inp = tc.get('input') or {}
    if name == 'Bash':
        from jjkingcode.tools.security import bash_grant_signature
        return bash_grant_signature(inp.get('command'))
    path = inp.get("file_path") or inp.get("notebook_path")
    if path:
        return f"{name}:{os.path.abspath(path)}"
    return name


def _session_approved(tc: dict, config: dict) -> bool:
    """Check temporary and saved grants without widening the call's scope."""
    from jjkingcode.tools.permissions import saved_signatures
    grants = saved_signatures(config)
    try:
        grants.update(runtime.get_ctx(config).approved_sigs)
    except Exception:
        pass
    if tc['name'] == 'Bash':
        from jjkingcode.tools.security import bash_grants_cover
        return bash_grants_cover((tc.get('input') or {}).get('command'), grants, config)
    try:
        sig = _permission_signature(tc)
    except Exception:
        return False
    return bool(sig) and sig in grants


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
        return _tool_is_read_only(name) or name in _SELF_STATE_TOOLS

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
        return ToolOutcome(f"Error: tool '{tc['name']}' is not enabled for this turn.", 'error', 'tool_disabled')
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
        if denial == "subagent_confirmation_required":
            return ToolOutcome("Denied: this sub-agent has no human approval channel. Do not retry the call.",
                               'denied', denial)
        if denial == "subagent_approval_failed":
            return ToolOutcome("Denied: the sub-agent approval handler did not return a decision.",
                               'denied', denial)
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
    active = {item["name"] for item in get_tool_schemas(disabled_tools=config.get("disabled_tools") or ())}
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


def _compute_active_tools(config: dict) -> tuple[list[dict], frozenset[str]]:
    from jjkingcode.tools.registry import compute_active_tools
    return compute_active_tools(config)


def _is_causal_barrier(tc: dict, permitted: bool, active_tool_names: frozenset[str]) -> bool:
    if not permitted:
        return False
    name = tc.get("name", "")
    if name not in active_tool_names:
        return False
    from jjkingcode.tools.registry import _tool_invalidates_cache, get_tool
    return _tool_invalidates_cache(get_tool(name), name)


def _tool_signature(tc: dict) -> str:
    args = json.dumps(tc.get("input") or {}, sort_keys=True, default=str, ensure_ascii=False)
    digest = hashlib.sha256(args.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{tc.get('name', '')}:{digest}"


def _check_readonly_dedup(
    tc: dict,
    permitted: bool,
    config: dict,
    readonly_tools: set[str],
    readonly_sigs_seen: set[str],
    session_id: str,
    signature: str | None = None,
) -> str | None:
    if not permitted or tc.get("name") not in readonly_tools:
        return None
    if tc["name"] == "Read":
        from jjkingcode.tools.file import read_requires_fresh_preview
        if read_requires_fresh_preview(tc.get("input") or {}, config):
            return None
    ro_sig = signature or _tool_signature(tc)
    if ro_sig in readonly_sigs_seen:
        _log.info("readonly_dedup", session_id=session_id, tool=tc["name"], sig=ro_sig)
        return (
            f"[deduped] You already called {tc['name']} with these "
            f"args earlier in this turn. The result "
            f"is identical to your previous tool result — do not "
            f"re-call read-only tools, use the content already in "
            f"your context."
        )
    readonly_sigs_seen.add(ro_sig)
    return None


def _partition_tool_batch(
    tool_calls: list[dict],
    permissions: dict[int, bool],
    active_tool_names: frozenset[str],
    config: dict,
    readonly_tools: set[str],
    readonly_sigs_seen: set[str],
    session_id: str,
    signatures: tuple[str, ...] | None = None,
) -> tuple[list[tuple[list[tuple[int, dict]], list[tuple[int, dict]]]], dict[int, str]]:
    from jjkingcode.tools.registry import get_tool as _get_tool
    stages: list[tuple[list[tuple[int, dict]], list[tuple[int, dict]]]] = []
    redundant_tcs: dict[int, str] = {}
    cur_par: list[tuple[int, dict]] = []
    cur_seq: list[tuple[int, dict]] = []

    for idx, tc in enumerate(tool_calls):
        if _is_causal_barrier(tc, permissions[idx], active_tool_names):
            if cur_par or cur_seq:
                stages.append((cur_par, cur_seq))
                cur_par, cur_seq = [], []
            readonly_sigs_seen.clear()
            stages.append(([], [(idx, tc)]))
            continue
        dedup_msg = _check_readonly_dedup(
            tc, permissions[idx], config, readonly_tools, readonly_sigs_seen, session_id,
            signatures[idx] if signatures else None,
        )
        if dedup_msg is not None:
            redundant_tcs[idx] = dedup_msg
            cur_seq.append((idx, tc))
            continue
        if not permissions[idx]:
            cur_seq.append((idx, tc))
            continue
        tdef = _get_tool(tc["name"])
        if tdef and tdef.concurrent_safe and len(tool_calls) > 1:
            cur_par.append((idx, tc))
        else:
            cur_seq.append((idx, tc))
    if cur_par or cur_seq:
        stages.append((cur_par, cur_seq))
    return stages, redundant_tcs


def _execute_tool_call(
    tc: dict,
    config: dict,
    event_id: str,
    permitted: bool,
    active_tool_names: frozenset[str],
    control: runtime.TurnControl,
    trace_writer,
    turn_idx: int,
    step_idx: int,
    redundant_msg: str | None,
):
    _trace_emit(trace_writer, "tool_call", turn_idx, step_idx, tc["id"], tc["name"], tc.get("input", {}))
    if tc["name"] not in active_tool_names:
        out = ToolOutcome(f"Error: tool '{tc['name']}' is not enabled for this turn.", "error", "tool_disabled")
        if trace_writer:
            _trace_emit(trace_writer, "tool_result", turn_idx, step_idx, tc["id"], tc["name"],
                        duration_ms=0, exit_code=None, status="error", result=str(out), error_code="tool_disabled")
        return out, True
    if redundant_msg is not None:
        if trace_writer:
            _trace_emit(trace_writer, "tool_result", turn_idx, step_idx, tc["id"], tc["name"],
                        duration_ms=0, exit_code=None, status="success", result=redundant_msg, cached=True)
        return redundant_msg, True
    try:
        result = _execute_approved_tool(tc, config, event_id, permitted, active_tool_names)
    except _quota.QuotaExceeded as exc:
        control.stop_event = QuotaPause(exc.reason, key=exc.key, scope=exc.scope, unit=exc.unit, limit=exc.limit)
        result = ToolOutcome(exc.reason, "error", "budget_exceeded")
    if trace_writer:
        _trace_emit(
            trace_writer, "tool_result",
            turn=turn_idx, step=step_idx, call_id=tc["id"], name=tc["name"],
            duration_ms=getattr(result, "duration_ms", 0),
            exit_code=getattr(result, "exit_code", None),
            status=getattr(result, "status", "success"),
            result=str(result),
            truncated=getattr(result, "truncated", False),
            cached=getattr(result, "cached", False),
            error_code=getattr(result, "error_code", None),
        )
    return result, permitted


def _maybe_auto_fanout(tc: dict, result, permitted: bool, state: AgentState, config: dict, session_id: str, control):
    chunks: list[TextChunk] = []
    if not (permitted and isinstance(result, str)):
        return result, chunks
    is_err = isinstance(result, ToolOutcome) and result.status != "success"
    has_readback = isinstance(result, ToolOutcome) and bool(result.meta.get("run_output_receipt"))
    if is_err or has_readback:
        return result, chunks
    try:
        from jjkingcode.multi_agent.fanout import (
            should_fanout, fanout_summarize, make_llm_caller, fanout_notice,
        )
        from jjkingcode.core.compaction import get_context_limit
        ctx_limit = get_context_limit(config.get("model", ""), config)
        if should_fanout(tc["name"], result, ctx_limit, config):
            user_q = ""
            for msg in reversed(state.messages):
                if msg.get("role") == "user":
                    content = msg.get("content", "")
                    if isinstance(content, str):
                        user_q = content
                    break
            max_sub = int(config.get("auto_fanout_max_subagents", 5) or 5)
            chunks.append(TextChunk("\n" + fanout_notice(tc["name"], len(result), max_sub, ctx_limit) + "\n"))
            _log.info("auto_fanout_triggered", session_id=session_id, tool=tc["name"],
                      original_chars=len(result), ctx_window=ctx_limit, max_subagents=max_sub)
            result = fanout_summarize(
                text=result, user_question=user_q,
                config=config, llm_call=make_llm_caller(config),
                ctx_window=ctx_limit, max_subagents=max_sub,
            )
    except Exception as fanout_err:
        if isinstance(fanout_err, _quota.QuotaExceeded):
            control.stop_event = QuotaPause(
                fanout_err.reason, key=fanout_err.key,
                scope=fanout_err.scope, unit=fanout_err.unit, limit=fanout_err.limit,
            )
        _log.warn("auto_fanout_failed", session_id=session_id,
                  tool=tc["name"], error_type=type(fanout_err).__name__)
    return result, chunks


def _collect_tool_images(
    result,
    permitted: bool,
    active_tool_schemas: list[dict],
    config: dict,
    sctx,
    run_images: list[str],
    content_str: str,
) -> str:
    if not (permitted and isinstance(result, ToolOutcome)):
        return content_str
    candidates: list[str] = []
    native_img = result.meta.get("_native_image")
    if isinstance(native_img, str) and native_img:
        candidates.append(native_img)
    attached = result.meta.get("_attached_images")
    if attached:
        from jjkingcode.core.image_capabilities import image_input_support
        if image_input_support(config, with_tools=bool(active_tool_schemas)) is True:
            candidates.extend(img for img in attached if isinstance(img, str) and img)
    if not candidates:
        return content_str
    from jjkingcode.tools.registry import _pending_images_lock
    for img in candidates:
        if img not in run_images:
            if len(run_images) < 5 and sum(map(len, run_images)) + len(img) <= 12 * 1024 * 1024:
                run_images.append(img)
            else:
                return "图片未附加：本轮图片数量或体积已达上限。请缩小范围后重试。"
        with _pending_images_lock:
            if hasattr(sctx, "pending_images") and img in sctx.pending_images:
                sctx.pending_images.remove(img)
            if getattr(sctx, "pending_image", None) == img:
                sctx.pending_image = sctx.pending_images[-1] if getattr(sctx, "pending_images", None) else None
    return content_str


def _collect_tool_audios(
    result,
    permitted: bool,
    active_tool_schemas: list[dict],
    config: dict,
    run_audios: list[dict],
    content_str: str,
) -> str:
    if not (permitted and isinstance(result, ToolOutcome)):
        return content_str
    native_aud = result.meta.get("_native_audio")
    if not isinstance(native_aud, dict):
        return content_str
    aud_data = str(native_aud.get("data") or "")
    aud_fmt = str(native_aud.get("format") or "mp3").lower()
    if not aud_data:
        return content_str
    from jjkingcode.core.audio_capabilities import audio_input_support
    if audio_input_support(config, with_tools=bool(active_tool_schemas)) is not True:
        return content_str
    existing = {a.get("data") if isinstance(a, dict) else str(a) for a in run_audios}
    if aud_data in existing:
        return content_str
    current_bytes = sum(
        len(a.get("data", "")) if isinstance(a, dict) else len(str(a))
        for a in run_audios
    )
    if len(run_audios) < 5 and current_bytes + len(aud_data) <= 24 * 1024 * 1024:
        run_audios.append({"data": aud_data, "format": aud_fmt})
        return content_str
    return content_str + "\n\n[提示：原声音频未附带，本轮音频数量或体积已达上限；请依据上方转写内容处理或分批读取。]"


def _force_compact(state: AgentState, config: dict, *, tool_schemas=()) -> bool:
    """Reuse the compaction policy and cooldown after an actual context rejection."""
    return maybe_compact(state, config, tool_schemas=tool_schemas, force=True)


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
_PATH_RE = re.compile(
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
    no_urls = re.sub(r"https?://\S+", " ", text)
    return bool(_PATH_RE.search(no_urls))
