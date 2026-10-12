"""Structured chat API for CheetahClaws web UI.

Bridges the synchronous agent.run() generator to WebSocket event streaming,
following the same pattern as the Telegram/Slack/WeChat bridges:
wire RuntimeContext callbacks → run agent on background thread → push events.
"""
from __future__ import annotations

import copy
import json
import os
import queue
import sys
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# Ensure the package root is importable (web/ is a subpackage)
_PKG_ROOT = str(Path(__file__).resolve().parent.parent)
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)


# ── Event envelope ─────────────────────────────────────────────────────────

@dataclass
class ChatEvent:
    """JSON-serializable event sent to browser via WebSocket."""
    type: str       # text_chunk | thinking_chunk | tool_start | tool_end |
                    # permission_request | permission_response | turn_done |
                    # error | status
    data: dict = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def to_json(self) -> str:
        return json.dumps({"type": self.type, "data": self.data, "ts": self.ts})


# ── Slash command handler (can't import from cheetahclaws.py — it has
#    top-level code that runs on import).  Build our own from commands/*.
# ──────────────────────────────────────────────────────────────────────────

_WEB_COMMANDS: dict | None = None


def _get_web_commands(config: dict | None = None) -> dict:
    """Keep only the core registry cached; optional commands are per session."""
    global _WEB_COMMANDS
    from cheetahclaws.commands.registry import core_commands
    from cheetahclaws.features import optional_commands
    if _WEB_COMMANDS is None:
        _WEB_COMMANDS = core_commands("web")
    return {**_WEB_COMMANDS, **optional_commands(config, "web")}


def _web_handle_slash(line: str, state, config):
    """Handle /command. Returns True if handled, or sentinel tuple."""
    if not line.startswith("/"):
        return False
    parts = line[1:].split(None, 1)
    if not parts:
        return False
    cmd = parts[0].lower()
    args = parts[1] if len(parts) > 1 else ""
    from cheetahclaws.features import disabled_command_message
    config["_command_surface"] = "web"
    message = disabled_command_message(cmd, config, "web")
    if message:
        print(message)
        return True
    commands = _get_web_commands(config)
    handler = commands.get(cmd)
    if handler:
        result = handler(args, state, config)
        if cmd == "config":
            from cheetahclaws.features import sync_session_features
            sync_session_features(config)
        # Sentinel tuples need special handling by the caller
        _SENTINELS = ("__voice__", "__image__", "__plan__")
        if isinstance(result, tuple) and result[0] in _SENTINELS:
            return result
        return True
    print(f"Unknown command: /{cmd}  (type /help for commands)")
    return True


# ── Chat Session ───────────────────────────────────────────────────────────

_IDLE_TIMEOUT = 1800  # 30 min before session is considered stale

_SAFE_CONFIG_KEYS = frozenset({
    "model", "permission_mode", "max_tokens", "verbose", "thinking",
    "thinking_budget", "max_tool_output", "max_agent_depth",
    "shell_policy", "log_level", "tool_profile", "optional_features", "input_suggest",
    "ollama_base_url",
})

_WRITABLE_CONFIG_KEYS = frozenset({
    "model", "permission_mode", "verbose", "thinking",
    "thinking_budget", "max_tokens", "tool_profile", "optional_features", "input_suggest",
    # API keys — never exposed; web-entered DashScope credentials stay session-only.
    "anthropic_api_key", "openai_api_key", "gemini_api_key",
    "kimi_api_key", "qwen_api_key", "zhipu_api_key", "dashscope_api_key",
    "deepseek_api_key", "minimax_api_key", "custom_api_key",
    "custom_base_url", "ollama_base_url",
})

# Keys that contain secrets — never expose in GET responses
_SECRET_KEYS = frozenset({
    "anthropic_api_key", "openai_api_key", "gemini_api_key",
    "kimi_api_key", "qwen_api_key", "zhipu_api_key", "dashscope_api_key",
    "deepseek_api_key", "minimax_api_key", "custom_api_key",
})

_API_KEY_CONFIG_MAP = {
    "anthropic": "anthropic_api_key",
    "openai": "openai_api_key",
    "gemini": "gemini_api_key",
    "kimi": "kimi_api_key",
    "qwen": "qwen_api_key",
    "dashscope": "dashscope_api_key",
    "zhipu": "zhipu_api_key",
    "deepseek": "deepseek_api_key",
    "minimax": "minimax_api_key",
    "custom": "custom_api_key",
}


class ChatSession:
    """One agent conversation, bridged to WebSocket clients.

    Persistence: session metadata and message history are mirrored to SQLite
    via web.db.repo. The in-memory `messages` list is a write-through cache
    for fast replay; event queue/buffer stay in-memory only.
    """

    def __init__(self, base_config: dict, user_id: int, *,
                 session_id: Optional[str] = None,
                 title: Optional[str] = None):
        from cheetahclaws.web import db as _db
        _db.init_db()

        # Hydrate-from-DB path vs new-session path
        existing = (_db.repo.get_session(session_id, user_id)
                    if session_id else None)

        self.session_id: str = (existing["id"] if existing
                                else (session_id or uuid.uuid4().hex[:12]))
        self.user_id: int = user_id
        self.title: str = (existing["title"] if existing
                           else (title or "New chat"))
        self.created_at: float = (existing["created_at"] if existing
                                  else time.time())
        self.last_active: float = time.time()

        # Deep-copy config so permission_mode changes don't leak
        base = copy.deepcopy(base_config)
        if existing and existing.get("config"):
            base.update(existing["config"])
        self.config: dict = base
        self.config["_command_surface"] = "web"
        self.config["_session_id"] = self.session_id

        # Event fan-out: multiple WS clients can subscribe
        self._subscribers: list[queue.Queue] = []
        self._sub_lock = threading.Lock()

        # Buffer recent events so late-joining subscribers don't miss them.
        # Capped at 500 events; covers the gap between agent start and WS connect.
        self._event_buffer: list[ChatEvent] = []
        self._EVENT_BUFFER_MAX = 500

        # Agent state (in-process, NOT a PTY subprocess)
        self._agent_state = None  # type: ignore[assignment]
        self._agent_thread: Optional[threading.Thread] = None
        self._busy = threading.Event()
        self._cancel_event = threading.Event()
        self._turn_lock = threading.Lock()

        # Message history for UI replay on reconnect (hydrated from DB)
        self.messages: list[dict] = (_db.repo.get_messages(self.session_id)
                                     if existing else [])
        self._msg_lock = threading.Lock()

        # Persist (create-or-update) metadata
        _db.repo.upsert_session(
            self.session_id, user_id,
            title=self.title,
            config={k: v for k, v in self.config.items()
                    if k in _SAFE_CONFIG_KEYS},
        )

        self._init_runtime()

    def _init_runtime(self):
        """Initialize RuntimeContext and AgentState."""
        from cheetahclaws.agent import AgentState
        from cheetahclaws import runtime

        self._agent_state = AgentState()
        ctx = runtime.get_session_ctx(self.session_id)
        ctx.agent_state = self._agent_state
        ctx.run_query = lambda msg: self.submit_prompt(msg)
        from cheetahclaws.features import sync_session_features
        sync_session_features(self.config)

    # ── Subscriber management ──────────────────────────────────────────

    def subscribe(self) -> queue.Queue:
        """Add a subscriber and replay any buffered events."""
        q: queue.Queue = queue.Queue(maxsize=2000)
        with self._sub_lock:
            # Replay buffered events so late-joiners don't miss anything
            for evt in self._event_buffer:
                try:
                    q.put_nowait(evt)
                except queue.Full:
                    break
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue):
        with self._sub_lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass

    def _broadcast(self, event: ChatEvent):
        with self._sub_lock:
            # Buffer for late-joining subscribers
            self._event_buffer.append(event)
            if len(self._event_buffer) > self._EVENT_BUFFER_MAX:
                self._event_buffer = self._event_buffer[-self._EVENT_BUFFER_MAX:]
            # Push to live subscribers
            for q in self._subscribers:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass

    # ── Prompt submission ──────────────────────────────────────────────

    def handle_slash_sync(self, line: str) -> list[dict]:
        """Handle a slash command synchronously. Returns list of event dicts
        to send back in the HTTP response.

        Synchronous events are returned via HTTP only — re-broadcasting them
        to WS subscribers would duplicate every reply in the chat UI, since
        the same client also iterates the HTTP `events` payload. Background
        threads spawned by the handler still broadcast normally, because
        `_broadcast` is restored before they emit anything.
        """
        events: list[dict] = []
        orig_broadcast = self._broadcast

        def capture_broadcast(event: ChatEvent):
            events.append({"type": event.type, "data": event.data})

        self._broadcast = capture_broadcast  # type: ignore
        try:
            self._handle_slash(line)
        finally:
            self._broadcast = orig_broadcast  # type: ignore
        return events

    def handle_slash_stream(self, line: str, event_callback):
        """Handle a slash command, calling event_callback(dict) for each event.
        Blocks until the command (including long-running ones) completes.
        Used by the SSE streaming endpoint.

        Events are delivered via the SSE callback only — re-broadcasting them
        to WS subscribers would duplicate every reply in the chat UI, since
        the same client also calls _handleEvent on the SSE stream.
        """
        done_event = threading.Event()
        orig_broadcast = self._broadcast

        def stream_broadcast(event: ChatEvent):
            event_callback({"type": event.type, "data": event.data})
            if event.type == "status" and event.data.get("state") == "idle":
                done_event.set()

        self._broadcast = stream_broadcast  # type: ignore
        try:
            self._handle_slash(line)
            # For long-running commands, wait until the bg thread finishes
            if self._busy.is_set():
                done_event.wait(timeout=600)  # 10 min max
        finally:
            self._broadcast = orig_broadcast  # type: ignore

    def submit_prompt(self, prompt: str) -> bool:
        """Submit a prompt or slash command. Returns False if agent is busy."""
        # Handle slash commands locally (don't send to LLM)
        if prompt.startswith("/"):
            return self._handle_slash(prompt)

        with self._turn_lock:
            if self._busy.is_set():
                busy = True
            else:
                busy = False
                self._cancel_event.clear()
                # Set busy synchronously before the worker is created so rapid
                # duplicate submissions cannot both enter the turn.
                self._busy.set()
        if busy:
            self._broadcast(ChatEvent("error", {"message": "Agent is busy"}))
            return False

        self.last_active = time.monotonic()
        # Clear event buffer for fresh turn — don't replay stale events
        with self._sub_lock:
            self._event_buffer.clear()
        self._append_msg({"role": "user", "content": prompt})
        self._broadcast(ChatEvent("status", {"state": "running"}))

        def _run():
            turn_done = None
            try:
                turn_done = self._run_agent(prompt)
            except Exception as exc:
                self._broadcast(ChatEvent("error", {
                    "message": str(exc),
                    "traceback": traceback.format_exc(),
                }))
            finally:
                with self._turn_lock:
                    self._busy.clear()
                    if turn_done is not None:
                        self._broadcast(ChatEvent("turn_done", turn_done))
                    self._broadcast(ChatEvent("status", {"state": "idle"}))

        self._agent_thread = threading.Thread(target=_run, daemon=True)
        self._agent_thread.start()
        return True

    def request_stop(self) -> bool:
        """Request cooperative cancellation; never interrupt a running call."""
        with self._turn_lock:
            if not self._busy.is_set():
                return False
            self._cancel_event.set()

        from cheetahclaws import runtime
        ctx = runtime.get_session_ctx(self.session_id)
        pending = ctx.web_input_event
        if pending is not None:
            # Cancellation is a denial, never an implicit approval.
            ctx.web_input_value = "n"
            pending.set()
        self._broadcast(ChatEvent("status", {"state": "stopping"}))
        return True

    def _handle_slash(self, line: str) -> bool:
        """Handle /commands locally, capture stdout, broadcast as system message.

        Some commands return sentinel tuples that require follow-up agent runs
        (e.g. __plan__). These are
        executed on a background thread exactly like a regular prompt.
        """
        import io
        import re as _re
        self.last_active = time.monotonic()

        self._append_msg({"role": "user", "content": line})

        # Parse command and args
        cmd_parts = line[1:].split(None, 1)
        cmd_name = cmd_parts[0].lower() if cmd_parts else ""
        cmd_args = cmd_parts[1].strip() if len(cmd_parts) > 1 else ""

        # Long-running commands — run on background thread with live events.
        # These call providers.stream() internally and take minutes.
        # We redirect stdout so their print() output streams to the browser.
        _LONG_RUNNING = {"agent", "plan"}
        if cmd_name in _LONG_RUNNING:
            self._broadcast(ChatEvent("status", {"state": "running"}))
            session_ref = self  # capture for closure

            # Thread-local stdout wrapper: intercepts print() calls from
            # the command handler and broadcasts them as text_chunk events.
            # Uses threading.current_thread() check to avoid affecting other threads.
            _target_thread_id = [None]  # set inside the thread

            class _ThreadLocalStdout:
                """Only intercepts writes from the target thread."""
                def __init__(self, broadcast_fn, real):
                    self._broadcast = broadcast_fn
                    self._real = real
                def write(self, s):
                    if not s:
                        return
                    if threading.current_thread().ident == _target_thread_id[0]:
                        import re as _re2
                        clean = _re2.sub(r'\x1b\[[0-9;]*m', '', s)
                        if clean.strip():
                            self._broadcast(ChatEvent("text_chunk",
                                                      {"text": clean}))
                    else:
                        self._real.write(s)
                def flush(self):
                    self._real.flush()
                # Forward attributes to real stdout for compatibility
                def fileno(self):
                    return self._real.fileno()
                @property
                def encoding(self):
                    return getattr(self._real, 'encoding', 'utf-8')

            def _run_long():
                _target_thread_id[0] = threading.current_thread().ident
                self._busy.set()
                from cheetahclaws import runtime
                ctx = runtime.get_session_ctx(self.session_id)
                ctx.in_web_turn = True
                wrapper = _ThreadLocalStdout(session_ref._broadcast,
                                            sys.stdout)
                old_out, old_err = sys.stdout, sys.stderr
                sys.stdout = wrapper
                sys.stderr = wrapper
                try:
                    result = _web_handle_slash(line, self._agent_state,
                                              self.config)
                    if isinstance(result, tuple):
                        self._process_sentinel(result)
                    elif result is True:
                        self._broadcast(ChatEvent("command_result", {
                            "command": line,
                            "output": "(done)",
                        }))
                except Exception as exc:
                    self._broadcast(ChatEvent("error",
                                              {"message": str(exc)}))
                finally:
                    sys.stdout = old_out
                    sys.stderr = old_err
                    ctx.in_web_turn = False
                    self._busy.clear()
                    self._broadcast(ChatEvent("status", {"state": "idle"}))

            self._agent_thread = threading.Thread(target=_run_long,
                                                  daemon=True)
            self._agent_thread.start()
            return True

        # Quick commands — capture stdout synchronously
        capture = io.StringIO()
        old_stdout, old_stderr = sys.stdout, sys.stderr
        try:
            sys.stdout = capture
            sys.stderr = capture
            result = _web_handle_slash(line, self._agent_state, self.config)
        except Exception as exc:
            self._broadcast(ChatEvent("error", {"message": str(exc)}))
            return True
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr

        output = capture.getvalue().strip()
        output = _re.sub(r'\x1b\[[0-9;]*m', '', output)

        if output:
            self._append_msg({"role": "assistant", "content": output})
            self._broadcast(ChatEvent("command_result", {
                "command": line, "output": output,
            }))

        # Handle sentinel tuples from quick commands (unlikely but safe)
        if isinstance(result, tuple):
            self._broadcast(ChatEvent("status", {"state": "running"}))

            def _run_sentinel():
                self._busy.set()
                try:
                    self._process_sentinel(result)
                except Exception as exc:
                    self._broadcast(ChatEvent("error",
                                              {"message": str(exc)}))
                finally:
                    self._busy.clear()
                    self._broadcast(ChatEvent("status", {"state": "idle"}))

            self._agent_thread = threading.Thread(target=_run_sentinel,
                                                  daemon=True)
            self._agent_thread.start()
            return True

        if not output and result is True:
            self._broadcast(ChatEvent("command_result", {
                "command": line, "output": "(done)",
            }))

        return True

    def _process_sentinel(self, result: tuple):
        """Execute the multi-step workflow described by a sentinel tuple."""
        sentinel = result[0]

        if sentinel == "__plan__":
            _, plan_desc = result
            self._broadcast(ChatEvent("command_result", {
                "command": "/plan",
                "output": f"Entering plan mode: {plan_desc}",
            }))
            self._run_agent(
                f"Please analyze the codebase and create a detailed "
                f"implementation plan for: {plan_desc}"
            )

        elif sentinel == "__image__":
            self._broadcast(ChatEvent("command_result", {
                "command": "/image",
                "output": "Image/vision: paste an image URL or use the terminal for clipboard support.",
            }))

        elif sentinel == "__voice__":
            self._broadcast(ChatEvent("command_result", {
                "command": "/voice",
                "output": "Voice input requires the terminal (microphone access).",
            }))

        else:
            # Unknown sentinel — try to extract a prompt if it has one
            if len(result) > 1 and isinstance(result[1], str) and result[1]:
                self._run_agent(result[1])
            else:
                self._broadcast(ChatEvent("command_result", {
                    "command": str(result[0]),
                    "output": "This feature may require the terminal for full support.",
                }))

    def _run_agent(self, prompt: str):
        """Iterate agent.run() cooperatively, persisting any partial reply."""
        from cheetahclaws.agent import (run, TextChunk, ThinkingChunk, ToolStart,
                           ToolEnd, TurnDone, PermissionRequest)
        from cheetahclaws.context import build_system_prompt
        from cheetahclaws import runtime

        ctx = runtime.get_session_ctx(self.session_id)
        ctx.in_web_turn = True

        text_chunks: list[str] = []
        tool_calls: list[dict] = []
        input_tokens = 0
        output_tokens = 0
        has_turn_done = False
        cancelled = False
        error = None
        final_text = ""
        event_stream = None

        # Do NOT wire RuntimeContext callbacks — we broadcast from the
        # generator loop below. Wiring callbacks would duplicate events.
        ctx.on_text_chunk = None
        ctx.on_tool_start = None
        ctx.on_tool_end = None

        try:
            system_prompt = build_system_prompt(self.config)
            event_stream = run(
                prompt, self._agent_state, self.config, system_prompt,
                cancel_check=self._cancel_event.is_set,
            )
            for event in event_stream:
                # A blocking provider/tool call is allowed to finish. Discard
                # its next event and close the generator once control returns.
                if self._cancel_event.is_set():
                    cancelled = True
                    break

                if isinstance(event, TextChunk):
                    text_chunks.append(event.text)
                    self._broadcast(ChatEvent("text_chunk", {"text": event.text}))

                elif isinstance(event, ThinkingChunk):
                    self._broadcast(ChatEvent("thinking_chunk", {"text": event.text}))

                elif isinstance(event, ToolStart):
                    tool_calls.append({
                        "name": event.name,
                        "inputs": event.inputs,
                        "status": "running",
                    })
                    self._broadcast(ChatEvent("tool_start", {
                        "name": event.name,
                        "inputs": event.inputs,
                    }))

                elif isinstance(event, PermissionRequest):
                    self._broadcast(ChatEvent("permission_request", {
                        "description": event.description,
                    }))
                    # Block until the browser responds or cancellation denies it.
                    evt = threading.Event()
                    ctx.web_input_event = evt
                    try:
                        if self._cancel_event.is_set():
                            event.granted = False
                        elif evt.wait(timeout=300):
                            val = ctx.web_input_value.strip().lower()
                            event.granted = (
                                not self._cancel_event.is_set()
                                and val in ("y", "yes", "true", "1")
                            )
                        else:
                            event.granted = False
                            if not self._cancel_event.is_set():
                                self._broadcast(ChatEvent("error", {
                                    "message": "权限确认已超时（5 分钟）",
                                }))
                    finally:
                        ctx.web_input_event = None
                        ctx.web_input_value = ""
                    self._broadcast(ChatEvent("permission_response", {
                        "granted": event.granted,
                    }))

                elif isinstance(event, ToolEnd):
                    for tc in reversed(tool_calls):
                        if tc["name"] == event.name and tc["status"] == "running":
                            tc["status"] = "done" if event.permitted else "denied"
                            tc["result"] = event.result[:2000] if event.result else ""
                            break
                    self._broadcast(ChatEvent("tool_end", {
                        "name": event.name,
                        "result": event.result[:2000] if event.result else "",
                        "permitted": event.permitted,
                    }))

                elif isinstance(event, TurnDone):
                    # run() may yield TurnDone between tool cycles. Publish one
                    # completion only after the entire generator has finished.
                    has_turn_done = True
                    input_tokens += event.input_tokens
                    output_tokens += event.output_tokens

            final_text = "".join(text_chunks)

        except Exception as exc:
            error = exc
        finally:
            if event_stream is not None:
                close = getattr(event_stream, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass
            ctx.on_text_chunk = None
            ctx.on_tool_start = None
            ctx.on_tool_end = None
            ctx.web_input_event = None
            ctx.web_input_value = ""
            ctx.in_web_turn = False

        final_text = "".join(text_chunks)
        cancelled = self._cancel_event.is_set()
        if cancelled:
            for tool_call in tool_calls:
                if tool_call["status"] == "running":
                    tool_call["status"] = "stopped"
                    tool_call["result"] = (
                        "已请求停止；当前工具可能已完成，但结果未返回。"
                    )
                    self._broadcast(ChatEvent("tool_stopped", {
                        "name": tool_call["name"],
                        "result": tool_call["result"],
                    }))

            # Keep partial assistant text in the agent state so a later turn
            # can continue with the visible conversation.
            state_messages = getattr(self._agent_state, "messages", None)
            if final_text and isinstance(state_messages, list):
                last = state_messages[-1] if state_messages else None
                if not (isinstance(last, dict)
                        and last.get("role") == "assistant"
                        and last.get("content", "") == final_text):
                    state_messages.append({"role": "assistant", "content": final_text})
        elif error is not None:
            self._broadcast(ChatEvent("error", {"message": str(error)}))

        if final_text or tool_calls or (error is None and not cancelled):
            msg: dict = {"role": "assistant", "content": final_text}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            self._append_msg(msg)

        if cancelled:
            self._broadcast(ChatEvent("status", {"state": "stopped"}))
            return None
        if error is None and has_turn_done:
            return {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            }
        return None

    # ── Permission approval ────────────────────────────────────────────

    def approve_permission(self, granted: bool):
        """Respond to a pending PermissionRequest."""
        from cheetahclaws import runtime
        ctx = runtime.get_session_ctx(self.session_id)
        evt = ctx.web_input_event
        if evt:
            ctx.web_input_value = "y" if granted else "n"
            evt.set()

    # ── Introspection ──────────────────────────────────────────────────

    def _append_msg(self, msg: dict):
        with self._msg_lock:
            self.messages.append(msg)
        # Persist to DB (best-effort; don't break streaming on DB failure)
        try:
            from cheetahclaws.web import db as _db
            _db.repo.append_message(
                self.session_id,
                msg.get("role", "system"),
                msg.get("content", "") or "",
                msg.get("tool_calls"),
            )
            # Keep in-memory title in sync with auto-titling in repo
            sess = _db.repo.get_session(self.session_id, self.user_id)
            if sess and sess["title"] != self.title:
                self.title = sess["title"]
        except Exception as exc:  # noqa: BLE001
            from cheetahclaws.web.logging_setup import get_logger
            get_logger("api").exception("message persist failed",
                                         extra={"session_id": self.session_id,
                                                "err": str(exc)})

    def get_messages(self) -> list[dict]:
        with self._msg_lock:
            return list(self.messages)

    def get_safe_config(self) -> dict:
        result = {k: self.config.get(k) for k in _SAFE_CONFIG_KEYS
                  if k in self.config}
        # Show which providers have API keys configured (without revealing them)
        disk_cfg = {}
        try:
            from cheetahclaws.config import load_config
            disk_cfg = load_config()
        except Exception:
            pass
        result["api_keys_configured"] = {
            provider: bool(self.config.get(cfg_key) or
                          os.environ.get(cfg_key.upper(), "") or
                          disk_cfg.get(cfg_key, ""))
            for provider, cfg_key in _API_KEY_CONFIG_MAP.items()
        }
        result["custom_base_url"] = self.config.get("custom_base_url", "")
        result["ollama_base_url"] = self.config.get("ollama_base_url",
                                                     "http://localhost:11434")
        return result

    def update_config(self, updates: dict) -> dict:
        if not isinstance(updates, dict):
            raise ValueError("Config update must be an object.")
        if "dashscope_api_key" in updates and not isinstance(updates["dashscope_api_key"], str):
            raise ValueError("DashScope API Key must be text.")
        normalized_profile = None
        normalized_features = None
        if "optional_features" in updates:
            from cheetahclaws.features import normalize_optional_features
            normalized_features = normalize_optional_features(updates["optional_features"])
        if "input_suggest" in updates and not isinstance(updates["input_suggest"], bool):
            raise ValueError("input_suggest must be a boolean")
        if "tool_profile" in updates:
            from cheetahclaws.tool_registry import normalize_tool_profile
            normalized_profile = normalize_tool_profile(updates["tool_profile"])
        secret_updates = {}
        for k, v in updates.items():
            if k in _WRITABLE_CONFIG_KEYS:
                if k == "tool_profile":
                    v = normalized_profile
                elif k == "optional_features":
                    v = normalized_features
                self.config[k] = v
                # ASR credentials entered on the web stay in this session, never in global config.
                if k in _SECRET_KEYS and v and k != "dashscope_api_key":
                    secret_updates[k] = v
        from cheetahclaws.features import sync_session_features
        sync_session_features(self.config)
        if secret_updates:
            try:
                from cheetahclaws.config import load_config, save_config
                d_cfg = load_config()
                d_cfg.update(secret_updates)
                save_config(d_cfg)
            except Exception:
                pass
        # Persist non-secret config keys to DB (secrets stay session-only)
        try:
            from cheetahclaws.web import db as _db
            _db.repo.upsert_session(
                self.session_id, self.user_id,
                title=self.title,
                config={k: v for k, v in self.config.items()
                        if k in _SAFE_CONFIG_KEYS},
            )
        except Exception as exc:  # noqa: BLE001
            from cheetahclaws.web.logging_setup import get_logger
            get_logger("api").exception("config persist failed",
                                         extra={"session_id": self.session_id,
                                                "err": str(exc)})
        return self.get_safe_config()

    def is_idle(self) -> bool:
        return not self._busy.is_set()

    def is_stale(self) -> bool:
        return (time.monotonic() - self.last_active) > _IDLE_TIMEOUT

    # ── Cleanup ────────────────────────────────────────────────────────

    def cleanup(self):
        from cheetahclaws import runtime
        runtime.release_session_ctx(self.session_id)


# ── Session registry ───────────────────────────────────────────────────────

_chat_sessions: dict[str, ChatSession] = {}
_chat_lock = threading.Lock()


def create_chat_session(base_config: dict, user_id: int) -> ChatSession:
    session = ChatSession(base_config, user_id=user_id)
    with _chat_lock:
        _chat_sessions[session.session_id] = session
    return session


def get_chat_session(sid: str,
                    user_id: Optional[int] = None,
                    base_config: Optional[dict] = None) -> Optional[ChatSession]:
    """Return a live ChatSession, hydrating from DB if necessary.

    If the session isn't in the in-memory cache but exists in the DB (and is
    owned by `user_id`), it's lazily rehydrated so restarts don't lose state.
    `user_id` is required for DB hydration; pass None to skip hydration and
    only look in memory (used by internal callers that already validated).
    """
    with _chat_lock:
        sess = _chat_sessions.get(sid)
        if sess:
            # Enforce ownership even on cache hits — otherwise users could
            # read each other's sessions whenever the cache is warm.
            if user_id is not None and sess.user_id != user_id:
                return None
            if base_config:
                for k in _SECRET_KEYS:
                    if k in base_config and not sess.config.get(k):
                        sess.config[k] = base_config[k]
            return sess
    if user_id is None or base_config is None:
        return None
    # Try to hydrate from DB
    try:
        from cheetahclaws.web import db as _db
        row = _db.repo.get_session(sid, user_id)
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    session = ChatSession(base_config, user_id=user_id, session_id=sid)
    with _chat_lock:
        # Guard against a race where another thread hydrated concurrently.
        existing = _chat_sessions.get(sid)
        if existing:
            return existing
        _chat_sessions[sid] = session
    return session


def list_chat_sessions(user_id: int) -> list[dict]:
    """List this user's sessions (DB is the source of truth, not memory)."""
    try:
        from cheetahclaws.web import db as _db
        rows = _db.repo.list_sessions(user_id)
    except Exception as exc:  # noqa: BLE001
        from cheetahclaws.web.logging_setup import get_logger
        get_logger("api").exception("list_sessions failed",
                                     extra={"user_id": user_id,
                                            "err": str(exc)})
        rows = []
    busy_ids = set()
    with _chat_lock:
        for sid, s in _chat_sessions.items():
            if s._busy.is_set():
                busy_ids.add(sid)
    return [{**r, "busy": r["id"] in busy_ids} for r in rows]


def remove_chat_session(sid: str, user_id: int) -> bool:
    """Remove session from DB and in-memory cache. Returns True if removed."""
    try:
        from cheetahclaws.web import db as _db
        deleted = _db.repo.delete_session(sid, user_id)
    except Exception as exc:  # noqa: BLE001
        from cheetahclaws.web.logging_setup import get_logger
        get_logger("api").exception("delete_session failed",
                                     extra={"session_id": sid,
                                            "user_id": user_id,
                                            "err": str(exc)})
        deleted = False
    with _chat_lock:
        session = _chat_sessions.pop(sid, None)
    if session:
        session.cleanup()
    return deleted


def list_folders(user_id: int) -> list[dict]:
    from cheetahclaws.web import db as _db
    return _db.repo.list_folders(user_id)


def create_folder(user_id: int, name: str) -> Optional[dict]:
    from cheetahclaws.web import db as _db
    return _db.repo.create_folder(user_id, name)


def rename_folder(folder_id: int, user_id: int, name: str) -> bool:
    from cheetahclaws.web import db as _db
    return _db.repo.rename_folder(folder_id, user_id, name)


def remove_folder(folder_id: int, user_id: int) -> bool:
    from cheetahclaws.web import db as _db
    return _db.repo.delete_folder(folder_id, user_id)


def move_session_to_folder(sid: str, user_id: int,
                            folder_id: Optional[int]) -> bool:
    from cheetahclaws.web import db as _db
    return _db.repo.move_session_to_folder(sid, user_id, folder_id)


def batch_remove_chat_sessions(sids: list, user_id: int) -> dict:
    """Delete multiple sessions for a user. Cross-user IDs are silently
    skipped (delete_session enforces ownership). Returns counts."""
    deleted = 0
    failed: list[str] = []
    for sid in sids:
        try:
            if remove_chat_session(sid, user_id):
                deleted += 1
            else:
                failed.append(sid)
        except Exception:  # noqa: BLE001
            failed.append(sid)
    return {"deleted": deleted, "failed": failed, "requested": len(sids)}


def batch_export_chat_sessions_markdown(sids: list,
                                         user_id: int) -> Optional[str]:
    """Combine multiple sessions into a single markdown document. Returns
    None when no requested session belongs to the user."""
    parts: list[str] = []
    rendered = 0
    for sid in sids:
        md = export_chat_session_markdown(sid, user_id)
        if md is None:
            continue
        rendered += 1
        if parts:
            parts.append("\n\n---\n\n")
        parts.append(md)
    if rendered == 0:
        return None
    import datetime as _dt
    header = (
        f"# Chat Export — {rendered} session"
        f"{'s' if rendered != 1 else ''}\n\n"
        f"- Exported: {_dt.datetime.now():%Y-%m-%d %H:%M}\n"
        f"- User ID: {user_id}\n\n---\n\n"
    )
    return header + "".join(parts)


def rename_chat_session(sid: str, user_id: int, title: str) -> bool:
    try:
        from cheetahclaws.web import db as _db
        ok = _db.repo.rename_session(sid, user_id, title)
    except Exception:  # noqa: BLE001
        return False
    if ok:
        with _chat_lock:
            s = _chat_sessions.get(sid)
            if s:
                s.title = title.strip()[:200] or "Untitled"
    return ok


def export_chat_session_markdown(sid: str, user_id: int) -> Optional[str]:
    """Render a session's messages as Markdown. Returns None if not found."""
    try:
        from cheetahclaws.web import db as _db
        meta = _db.repo.get_session(sid, user_id)
        if not meta:
            return None
        msgs = _db.repo.get_messages(sid)
    except Exception:  # noqa: BLE001
        return None
    import datetime as _dt
    lines: list[str] = []
    lines.append(f"# {meta['title']}")
    lines.append("")
    lines.append(f"- Session ID: `{sid}`")
    lines.append(f"- Created: {_dt.datetime.fromtimestamp(meta['created_at']):%Y-%m-%d %H:%M}")
    lines.append(f"- Messages: {len(msgs)}")
    lines.append("")
    lines.append("---")
    lines.append("")
    for m in msgs:
        role = m.get("role", "?")
        when = _dt.datetime.fromtimestamp(m.get("created_at", 0)).strftime("%H:%M:%S")
        lines.append(f"## {role.title()} · {when}")
        lines.append("")
        lines.append(m.get("content", "") or "_(no content)_")
        if m.get("tool_calls"):
            lines.append("")
            lines.append("<details><summary>Tool calls</summary>")
            lines.append("")
            for tc in m["tool_calls"]:
                lines.append(f"- **{tc.get('name','?')}** "
                             f"(status: {tc.get('status','?')})")
                if tc.get("inputs"):
                    import json as _j
                    lines.append("  ```json")
                    lines.append("  " + _j.dumps(tc["inputs"], indent=2)
                                 .replace("\n", "\n  "))
                    lines.append("  ```")
            lines.append("")
            lines.append("</details>")
        lines.append("")
    return "\n".join(lines)


def get_available_models() -> list[dict]:
    """Return all providers and their models for the UI model picker."""
    try:
        from cheetahclaws.providers import PROVIDERS
    except ImportError:
        return []
    disk_cfg = {}
    try:
        from cheetahclaws.config import load_config
        disk_cfg = load_config()
    except Exception:
        pass
    result = []
    for name, info in PROVIDERS.items():
        result.append({
            "provider": name,
            "models": list(info.get("models", [])),
            "context_limit": info.get("context_limit", 128000),
            "needs_api_key": info.get("api_key_env") is not None,
            "has_api_key": bool(
                os.environ.get(info.get("api_key_env") or "", "") or
                disk_cfg.get(f"{name}_api_key", "") or
                info.get("api_key", "")
            ),
        })
    return result


def reap_stale_chat_sessions():
    """Called periodically by server.py's reaper thread.

    `remove_chat_session` requires the owning user_id for ownership-check
    parity with the per-user DELETE endpoint, so we capture it from the
    cached ChatSession object — collecting `(sid, user_id)` pairs under the
    lock and applying outside it (remove_chat_session re-acquires).
    """
    stale: list[tuple[str, int]] = []
    with _chat_lock:
        for sid, session in _chat_sessions.items():
            if session.is_stale() and session.is_idle():
                stale.append((sid, session.user_id))
    for sid, user_id in stale:
        remove_chat_session(sid, user_id)
