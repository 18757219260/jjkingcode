"""
runtime.py — Live Web session context for JjKingCode.

Each Web session gets its own RuntimeContext keyed by session_id so concurrent
sessions never overwrite each other's callbacks, input events, or agent state.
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
    """Live references wired up for an active Web session. Not persisted to disk."""

    # Unique identifier for this session (matches config["_session_id"])
    session_id: str = "default"

    # The active AgentState — message history, token counts, turn count
    agent_state: Optional["AgentState"] = None

    # Live Web session hooks
    on_nested_event: Optional[Callable[[object], None]] = None
    on_artifact: Optional[Callable[[dict], None]] = None
    on_user_input: Optional[Callable[[dict, dict], dict]] = None

    # Web chat turn synchronization
    web_input_event: Optional[threading.Event] = None
    web_input_id: str = ""
    in_web_turn: bool = False

    # Transient per-turn multimodal image data (fed from Read / WebBrowse tools)
    pending_image: Optional[str] = None
    pending_images: list[str] = field(default_factory=list)

    # Plan mode
    plan_file: Optional[str] = None
    prev_permission_mode: Optional[str] = None

    # Session-lifetime scoped permission grants (never persisted)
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
        _registry.pop(session_id, None)


def get_ctx(config: dict) -> RuntimeContext:
    """Shortcut: return the RuntimeContext for the session stored in config."""
    return get_session_ctx(config.get("_session_id", "default"))
