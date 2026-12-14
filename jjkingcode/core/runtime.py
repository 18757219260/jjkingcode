"""
runtime.py — Live session context for JjKingCode.

Each REPL session (and each bridge connection) gets its own RuntimeContext
keyed by session_id.  This prevents concurrent sessions from corrupting
each other's callbacks, input events, and agent state.

Use get_session_ctx(session_id) to obtain the context for a specific session.
Use release_session_ctx(session_id) when a session ends to free the entry.
Use get_ctx(config) as a shortcut: reads config["_session_id"] and returns
the corresponding RuntimeContext.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from jjkingcode.core.agent import AgentState


@dataclass
class TurnControl:
    """Internal yield signal shared by foreground nested Agent calls."""

    interaction: dict | None = None
    stop_event: object | None = None


@dataclass
class RuntimeContext:
    """Live references wired up when the REPL starts.  Not persisted to disk."""

    # Unique identifier for this session (matches config["_session_id"])
    session_id: str = "default"

    # Fire a background query from any thread (set by repl())
    run_query: Optional[Callable[[str], None]] = None

    # Process a /slash command coming in from a bridge (set by repl())
    handle_slash: Optional[Callable[[str], str]] = None

    # The active AgentState — message history, token counts, turn count
    agent_state: Optional["AgentState"] = None

    # ── Live-streaming hooks (set by bridges before run_query; cleared after) ──
    # on_text_chunk(text)          — called for every TextChunk as it streams
    # on_tool_start(name, inputs)  — called when a tool call begins
    # on_tool_end(name, result)    — called when a tool call finishes
    on_text_chunk:  Optional[Callable[[str], None]] = None
    on_tool_start:  Optional[Callable[[str, dict], None]] = None
    on_tool_end:    Optional[Callable[[str, str], None]] = None
    on_nested_event: Optional[Callable[[object], None]] = None
    on_artifact: Optional[Callable[[dict], None]] = None
    on_user_input: Optional[Callable[[dict, dict], dict]] = None

    # ── Runtime state (previously stored in config["_xxx"]) ──────────────────

    # Proactive polling
    proactive_enabled:  bool = False
    proactive_interval: int = 300
    proactive_thread:   Optional[threading.Thread] = None
    proactive_stop: threading.Event = field(default_factory=threading.Event)
    last_interaction_time: float = 0.0
    proactive_custom_prompt: str = ""
    proactive_force:    bool = False
    proactive_target:   str = "auto"   # "auto" | "local" | "daemon"

    # Bridge turn flags
    in_qq_turn: bool = False
    in_telegram_turn: bool = False
    in_wechat_turn:   bool = False
    in_slack_turn:    bool = False
    # Web (chat API) bridge synchronization
    web_input_event:  Optional[threading.Event] = None
    web_input_id: str = ""
    in_web_turn:      bool = False

    # Transient per-turn data
    pending_image: Optional[str] = None
    pending_images: list[str] = field(default_factory=list)

    # Plan mode
    plan_file: Optional[str] = None
    prev_permission_mode: Optional[str] = None

    # Scoped permission grants made by answering "s" at a prompt — e.g.
    # {"Bash:git push", "Edit:/repo/src/app.py"}.  Session-lifetime only:
    # never persisted, and dropped with the RuntimeContext, so a broad grant
    # can't outlive the task it was given for.  See agent._check_permission.
    approved_sigs: set = field(default_factory=set)

    # Native file read observations are live session state, never persisted.
    file_read_versions: dict = field(default_factory=dict)


# ── Per-session registry ───────────────────────────────────────────────────

_registry: dict[str, RuntimeContext] = {}
_registry_lock = threading.Lock()


def get_session_ctx(session_id: str = "default") -> RuntimeContext:
    """Return (creating if needed) the RuntimeContext for the given session."""
    with _registry_lock:
        if session_id not in _registry:
            _registry[session_id] = RuntimeContext(session_id=session_id)
        return _registry[session_id]


def release_session_ctx(session_id: str) -> None:
    """Remove the RuntimeContext for a session that has ended."""
    with _registry_lock:
        session = _registry.pop(session_id, None)
        if session is not None:
            session.proactive_enabled = False
            session.proactive_stop.set()


def get_ctx(config: dict) -> RuntimeContext:
    """Shortcut: return the RuntimeContext for the session stored in config."""
    return get_session_ctx(config.get("_session_id", "default"))
