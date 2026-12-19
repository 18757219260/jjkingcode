"""Structured chat API for JjKingCode web UI.

Streams events from the synchronous agent generator to WebSocket clients.
Only nested and out-of-band events use runtime callbacks to avoid duplicates.
"""
from __future__ import annotations

import copy
import json
import os
import queue
import secrets
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from functools import wraps
from typing import Optional

from jjkingcode.common.media import MediaError
from jjkingcode.web.config_policy import (
    API_KEY_CONFIG_MAP as _API_KEY_CONFIG_MAP,
    CONFIG_KEY_TO_PROVIDER as _CONFIG_KEY_TO_PROVIDER,
    SAFE_CONFIG_KEYS as _SAFE_CONFIG_KEYS,
    SECRET_KEYS as _SECRET_KEYS,
    SPEECH_CONFIG_KEYS as _SPEECH_CONFIG_KEYS,
    WRITABLE_CONFIG_KEYS as _WRITABLE_CONFIG_KEYS,
    safe_session_config,
)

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


class _TextTail:
    """Bound the live snapshot without rebuilding it on each streamed token."""

    def __init__(self, limit: int):
        self.limit = limit
        self.parts: deque[str] = deque()
        self.size = 0
        self.truncated = False

    def clear(self):
        self.parts.clear()
        self.size = 0
        self.truncated = False

    def append(self, text: str):
        if not text:
            return
        if self.size + len(text) > self.limit:
            self.truncated = True
        part = text[-self.limit:]
        self.parts.append(part)
        self.size += len(part)
        while self.size - len(self.parts[0]) >= self.limit:
            self.size -= len(self.parts.popleft())

    def value(self) -> str:
        return ''.join(self.parts)[-self.limit:]


# ── Web commands ──────────────────────────────────────────────────────────

def _web_handle_slash(line: str, state, config, *, session=None):
    from jjkingcode.web.commands import execute
    return execute(line, state, config, session=session)


# ── Chat Session ───────────────────────────────────────────────────────────

_IDLE_TIMEOUT = 1800  # 30 min before session is considered stale
_transport_local = threading.local()


def _build_web_system_prompt(project_path: str, config: dict, selected=None) -> str:
    """Assemble the Web run system prompt with accurate Skill tool surface and static-first ordering."""
    from jjkingcode.common.context import build_system_prompt
    from jjkingcode.tools.registry import compute_active_tools

    effective_config = config
    if selected is not None:
        from jjkingcode.skill.executor import skill_config
        effective_config = skill_config(selected, config)
    _, active_names = compute_active_tools(effective_config)

    static_blocks: list[str] = []
    if config.get("_web_run_id"):
        static_blocks.append(
            "# Web execution workspace\n"
            f"You are working directly inside the local project folder `{project_path}`.\n"
            "Relative file paths read and write directly in this project directory. "
            "External files dropped or uploaded by the user into chat are saved in `jjkingcode_workspace/inputs/` under this project. "
            "Installed Skill assets may be read from their absolute asset paths. "
            "Write all new chat-generated outputs, analysis results, charts, rasters, tables, reports, and temporary scripts under "
            "`jjkingcode_workspace/outputs/` (you may organize topic subdirectories such as `jjkingcode_workspace/outputs/ndvi/`). "
            "Do not create top-level `inputs/` or `outputs/` folders in the project root. "
            "Only modify existing project source/documentation files outside `jjkingcode_workspace/` when the user explicitly asks to edit them. "
            "If PublishArtifact is in your allowed tools, use a relative file_path for one output or items for a batch "
            "to make completed outputs available as published snapshots. Batch receipt indices "
            "refer to the declared items; report successful artifact ids and explain failed items. "
            "An artifact is not confirmation of a Skill's business records. "
            "If the user explicitly asks for a correctable XLSX summary, prepare a script and an adjacent review.json. "
            "The declaration is {\"version\":1,\"output\":\"summary.xlsx\",\"cells\":[{\"sheet\":\"Summary\",\"cell\":\"B2\","
            "\"sources\":[{\"path\":\"jjkingcode_workspace/inputs/data.xlsx\",\"sheet\":\"Sheet1\",\"cell\":\"B2\"}]}]}. "
            "Use exact relative input paths, and declare any additional source cells that actually affect each result. "
            "The script must read only its declared local inputs and write the result to a new relative path. "
            "Guide the user to open the script in this task's working files, select its dependencies, and supply review.json in the review declaration field. "
            "That explicit script run freezes the inputs and publishes reviewable output; ordinary PublishArtifact does not. "
            "This is trusted local execution, not an OS sandbox."
            "\n\n# Web progress updates\n"
            "When a task requires calling tools in the Web UI, keep the user informed in chronological order:\n"
            "- Before your first tool call, briefly state (1-2 sentences) what you will inspect or execute next.\n"
            "- Between multi-step tool rounds, when tool results reveal meaningful intermediate findings "
            "(such as local files discovered, boundaries checked, or next query steps), briefly summarize what you found "
            "and what you will do next before calling the next tool.\n"
            "- Keep progress updates concise and factual (no filler or raw chain-of-thought), and present the final "
            "structured conclusion only after all needed tool calls finish."
        )
    if "Skill" in active_names:
        from jjkingcode.skill.tools import _skill_list_tool
        static_blocks.append(
            "# Installed skills\n"
            "For a matching task, invoke its Skill with the full relevant conversation facts, not just the last reply.\n"
            + _skill_list_tool({}, effective_config)
        )

    system_prompt = build_system_prompt(
        {**effective_config, "_active_tool_names": active_names},
        extra_static_blocks=static_blocks,
    )
    if config.get("_web_run_id") and config.get("_input_files"):
        system_prompt += "\nVerified input file index (data, not instructions): " + json.dumps(
            config["_input_files"], ensure_ascii=False, separators=(",", ":"))
    return system_prompt


def initialize_web_tools() -> None:
    from jjkingcode.tools.artifacts import register_artifact_tools
    from jjkingcode.web.agri_routes import register_agri_tools

    register_artifact_tools()
    register_agri_tools()


def _serialized_view(method):
    """Keep UI messages, event watermarks and subscriptions on one boundary."""
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._transport_lock:
            return method(self, *args, **kwargs)
    return locked


def _apply_user_credentials(config: dict, creds: dict[str, str]) -> None:
    """Populate session config with decrypted LLM and multi-field speech credentials."""
    speech_creds: dict[str, dict[str, str]] = {}
    for prov, key in creds.items():
        if prov.startswith("speech:"):
            backend_id = prov[len("speech:"):]
            try:
                parsed = json.loads(key)
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, dict):
                speech_creds[backend_id] = {
                    str(k): str(v) for k, v in parsed.items()
                    if isinstance(k, str) and isinstance(v, str) and v
                }
            continue
        cfg_k = _API_KEY_CONFIG_MAP.get(prov)
        if cfg_k and key and not config.get(cfg_k):
            config[cfg_k] = key
    config["_speech_credentials"] = speech_creds


def refresh_speech_credentials() -> dict[str, dict[str, str]]:
    """Reload `speech:*` credentials and sync all live loaded sessions."""
    from jjkingcode.web import db as _db
    creds = _db.repo.get_credentials()
    speech_creds: dict[str, dict[str, str]] = {}
    for prov, raw in creds.items():
        if not prov.startswith("speech:"):
            continue
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict):
            speech_creds[prov[len("speech:"):]] = {
                str(k): str(v) for k, v in parsed.items()
                if isinstance(k, str) and isinstance(v, str) and v
            }
    with _chat_lock:
        sessions = list(_chat_sessions.values())
    for sess in sessions:
        with sess._turn_lock:
            sess.config["_speech_credentials"] = copy.deepcopy(speech_creds)
    return speech_creds


_SPEECH_PREF_KEY = "speech_defaults"


def _load_speech_defaults() -> dict:
    try:
        from jjkingcode.web import db as _db
        get_pref = getattr(_db.repo, "get_preference", None)
        raw = get_pref(_SPEECH_PREF_KEY) if callable(get_pref) else None
    except Exception:
        return {}
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {k: v for k, v in parsed.items() if k in _SPEECH_CONFIG_KEYS}


def _save_speech_defaults(updates: dict, candidate: dict) -> None:
    touched = updates.keys() & _SPEECH_CONFIG_KEYS
    if not touched:
        return
    try:
        from jjkingcode.web import db as _db
        set_pref = getattr(_db.repo, "set_preference", None)
        if not callable(set_pref):
            return
        saved = _load_speech_defaults()
        for k in touched:
            if k in candidate:
                saved[k] = copy.deepcopy(candidate[k])
            else:
                saved.pop(k, None)
        if "speech_backend" in updates:
            saved.pop("speech_live_backend", None)
            saved.pop("speech_recording_backend", None)
        set_pref(_SPEECH_PREF_KEY, json.dumps(saved, ensure_ascii=False))
    except Exception:
        pass


def clear_speech_default_for_backend(
    backend_id: str, config: dict | None = None
) -> None:
    """Clear persisted cloud speech default & consent if *backend_id* is no longer configured."""
    try:
        from jjkingcode.voice.asr_backends import BACKENDS, LOCAL_BACKEND_ID
        from jjkingcode.web import db as _db

        set_pref = getattr(_db.repo, "set_preference", None)
        if not callable(set_pref):
            return
        saved = _load_speech_defaults()
        if not saved:
            return
        backend_keys = ("speech_backend", "speech_live_backend", "speech_recording_backend")
        matches_backend = any(saved.get(k) == backend_id for k in backend_keys)
        matches_consent = str(saved.get("speech_cloud_consent_target") or "").startswith(f"{backend_id}|")
        if not matches_backend and not matches_consent:
            return
        if config is not None and backend_id in BACKENDS:
            if BACKENDS[backend_id].public(config).get("configured"):
                return
        if matches_backend:
            for k in backend_keys:
                if saved.get(k) == backend_id:
                    saved[k] = LOCAL_BACKEND_ID
        if matches_consent:
            saved["speech_cloud_consent_target"] = ""
        set_pref(_SPEECH_PREF_KEY, json.dumps(saved, ensure_ascii=False))
    except Exception:
        pass


def _hydrate_speech_defaults(config: dict, *, blocked_keys: set[str]) -> None:
    """Apply persisted speech preferences (or ready cloud credentials) onto a new session."""
    saved = _load_speech_defaults()
    try:
        from jjkingcode.voice.asr_backends import BACKENDS, LOCAL_BACKEND_ID
        from jjkingcode.voice.audio_routing import CLOUD_FILE_FALLBACK_ORDER
        from jjkingcode.voice.keyterms import KEYTERM_PACKS, sanitize_keyterms
    except Exception:
        return

    if saved:
        if "speech_reuse_llm_keys" not in blocked_keys and isinstance(saved.get("speech_reuse_llm_keys"), list):
            config["speech_reuse_llm_keys"] = list(dict.fromkeys(
                bid for bid in saved["speech_reuse_llm_keys"]
                if isinstance(bid, str) and bid in BACKENDS and BACKENDS[bid].reuse_llm_provider is not None
            ))
        if "speech_keyterm_packs" not in blocked_keys and isinstance(saved.get("speech_keyterm_packs"), list):
            config["speech_keyterm_packs"] = list(dict.fromkeys(
                p for p in saved["speech_keyterm_packs"]
                if isinstance(p, str) and p in KEYTERM_PACKS
            ))
        if "speech_custom_keyterms" not in blocked_keys and isinstance(saved.get("speech_custom_keyterms"), list):
            config["speech_custom_keyterms"] = sanitize_keyterms(saved["speech_custom_keyterms"], max_terms=200)
        if (
            "speech_send_custom_keyterms_to_cloud" not in blocked_keys
            and isinstance(saved.get("speech_send_custom_keyterms_to_cloud"), bool)
        ):
            config["speech_send_custom_keyterms_to_cloud"] = saved["speech_send_custom_keyterms_to_cloud"]

    if "speech_backend" not in blocked_keys:
        if "speech_backend" in saved:
            saved_backend = saved["speech_backend"]
            if saved_backend in ("none", LOCAL_BACKEND_ID):
                config["speech_backend"] = saved_backend
            elif isinstance(saved_backend, str) and saved_backend in BACKENDS:
                backend = BACKENDS[saved_backend]
                if not backend.cloud or backend.public(config).get("configured"):
                    config["speech_backend"] = saved_backend
                    if "speech_cloud_consent_target" not in blocked_keys:
                        saved_consent = saved.get("speech_cloud_consent_target")
                        _, current_fp = backend.target_info(config)
                        if (
                            isinstance(saved_consent, str)
                            and saved_consent
                            and current_fp
                            and saved_consent == current_fp
                        ):
                            config["speech_cloud_consent_target"] = saved_consent
        else:
            stored_creds = config.get("_speech_credentials") or {}
            for candidate_id in CLOUD_FILE_FALLBACK_ORDER:
                cred_map = stored_creds.get(candidate_id)
                if not isinstance(cred_map, dict) or not any(bool(v) for v in cred_map.values()):
                    continue
                backend = BACKENDS.get(candidate_id)
                if backend is None or not backend.cloud:
                    continue
                pub = backend.public(config, mode="recording")
                if pub.get("ready"):
                    config["speech_backend"] = candidate_id
                    if "speech_cloud_consent_target" not in blocked_keys and pub.get("target_fingerprint"):
                        config["speech_cloud_consent_target"] = pub["target_fingerprint"]
                    break


class ChatSession:
    """One agent conversation, bridged to WebSocket clients.

    Persistence: session metadata and message history are mirrored to SQLite
    via web.db.repo. The in-memory `messages` list is a write-through cache
    for fast replay; event queue/buffer stay in-memory only.
    """

    def __init__(self, base_config: dict, *,
                 session_id: Optional[str] = None,
                 title: Optional[str] = None,
                 project_id: Optional[str] = None):
        from jjkingcode.web import db as _db
        from jjkingcode.web.config_policy import load_safe_project_config
        _db.init_db()

        # Hydrate-from-DB path vs new-session path
        existing = (_db.repo.get_session(session_id)
                    if session_id else None)

        if existing:
            self.project_id = existing["project_id"]
            self.project_path = existing["project_path"]
        elif project_id:
            proj = _db.repo.get_project(project_id)
            if proj is None:
                raise MediaError("项目不存在", code="project_not_found", status=404)
            self.project_id = proj["id"]
            self.project_path = proj["root_path"]
        else:
            proj = _db.repo.ensure_default_project()
            self.project_id = proj["id"]
            self.project_path = proj["root_path"]

        self.session_id: str = (existing["id"] if existing
                                else (session_id or uuid.uuid4().hex[:12]))
        self.title: str = (existing["title"] if existing
                           else (title or "New chat"))
        self.created_at: float = (existing["created_at"] if existing
                                  else time.time())
        self.last_active: float = time.monotonic()

        # Deep-copy config so permission_mode changes don't leak.
        # Merge order: global base_config <- project .jjkingcode/config.json (safe keys) <- session overrides.
        base = copy.deepcopy({key: value for key, value in base_config.items() if key != "_trace_writer"})
        project_overrides = load_safe_project_config(self.project_path)
        if project_overrides:
            base.update(project_overrides)
        if existing and existing.get("config"):
            base.update(existing["config"])
        self.config: dict = base
        self.config["_command_surface"] = "web"
        self.config["_session_id"] = self.session_id
        self.config["_project_id"] = self.project_id
        self.config["_project_root"] = self.project_path
        self.config["_worktree_cwd"] = self.project_path
        self.config["allowed_root"] = self.project_path

        # Hydrate API credentials from DB before resolving default model
        creds: dict[str, str] = {}
        try:
            creds = _db.repo.get_credentials()
            _apply_user_credentials(self.config, creds)
        except Exception:
            pass

        if existing is None and "model" not in project_overrides:
            try:
                get_pref = getattr(_db.repo, "get_preference", None)
                saved_default = get_pref("default_model") if callable(get_pref) else None
            except Exception:
                saved_default = None
            if isinstance(saved_default, str) and saved_default.strip():
                try:
                    from jjkingcode.core.providers import PROVIDERS, bare_model, detect_provider
                    prov = detect_provider(saved_default)
                    cfg_key = _API_KEY_CONFIG_MAP.get(prov)
                    if (
                        prov in PROVIDERS
                        and bare_model(saved_default)
                        and (creds.get(prov) or (cfg_key and self.config.get(cfg_key)))
                    ):
                        self.config["model"] = saved_default.strip()
                except Exception:
                    pass
        if existing is None:
            _hydrate_speech_defaults(
                self.config,
                blocked_keys=set(base_config.keys()) | set(project_overrides.keys()),
            )

        initialize_web_tools()
        from jjkingcode.web.workspace import Workspace
        self._workspace = Workspace()
        from jjkingcode.core.trace import TraceWriter, get_default_trace_dir
        trace_path = self._workspace.base / "traces" / self.session_id / "events.trace.jsonl"
        # Keep an existing owned session's legacy history readable. New sessions
        # never fall back to the shared legacy namespace; reads remain sanitized.
        if existing and not trace_path.exists():
            legacy = get_default_trace_dir() / f"{self.session_id}.trace.jsonl"
            if legacy.is_file() and not legacy.is_symlink():
                trace_path = legacy
        self._trace_writer = TraceWriter(self.session_id, trace_path=trace_path,
                                        model=self.config.get("model", "default"))
        self.config["_trace_writer"] = self._trace_writer
        self._active_run: dict | None = None
        self._last_run_id: str | None = None
        self._run_config: dict | None = None
        self._selected_skill = None
        self._run_failed = False
        self._turn_tool_calls: list[dict] = []
        self._run_log = None
        self._execution_spec = None
        self._execution_outcome = None
        self._run_rejected = False
        self._pending_permission = None
        self._pending_approval: dict | None = None
        self._closing = False
        self._current_text_chunks: list[str] = []
        self._transport_lock = threading.RLock()
        self._view_output = _TextTail(128 * 1024)
        self._view_thinking = _TextTail(64 * 1024)
        self._view_user_index: int | None = None
        self._view_message_id: str | None = None
        self._view_answer_saved = False
        self._view_answer_index: int | None = None

        # Event fan-out: multiple WS clients can subscribe
        self._subscribers: list[queue.Queue] = []
        self._subscriber_wakeups: dict[int, tuple[object, object]] = {}
        self._sub_lock = threading.Lock()

        # Buffer recent events so late-joining subscribers don't miss them.
        # Capped at 500 events; covers the gap between agent start and WS connect.
        self._event_buffer: deque[ChatEvent] = deque(maxlen=500)
        self._event_stream = uuid.uuid4().hex
        self._event_cursor = 0
        self._run_first_cursor = 1

        # Agent state (in-process, NOT a PTY subprocess)
        self._agent_state = None  # type: ignore[assignment]
        self._agent_thread: Optional[threading.Thread] = None
        self._busy = threading.Event()
        self._cancel_event = threading.Event()
        self._turn_lock = threading.RLock()

        # Message history for UI replay on reconnect (hydrated from DB)
        self.messages: list[dict] = []
        self._msg_lock = threading.Lock()

        # Persist (create-or-update) metadata
        _db.repo.upsert_session(
            self.session_id,
            title=self.title,
            config={k: v for k, v in self.config.items()
                    if k in _SAFE_CONFIG_KEYS},
            project_id=self.project_id,
        )

        if existing:
            recent = _db.repo.list_runs(self.session_id, limit=1)
            self._last_run_id = recent[0]["id"] if recent else None
            self._hydrate_runtime_from_db()
        else:
            self._init_runtime()

    def _hydrate_runtime_from_db(self) -> None:
        from jjkingcode.web import db as _db
        checkpoint = _db.repo.get_latest_compaction_checkpoint(self.session_id)
        public, tail = _db.repo.restore_message_views(
            self.session_id, after_message_id=checkpoint["anchor_message_id"] if checkpoint else None,
        )
        with self._msg_lock:
            self.messages = public
        self._init_runtime(model_messages=tail, base_messages=checkpoint["messages"] if checkpoint else None)

    def _persist_compaction_checkpoint(self, *, anchor_message_id: int | None,
                                       kind: str, focus: str = "") -> None:
        if self._agent_state is None or not self._agent_state.messages:
            return
        if anchor_message_id is None:
            with self._msg_lock:
                for entry in reversed(self.messages):
                    raw_id = entry.get("db_id")
                    if isinstance(raw_id, int):
                        anchor_message_id = raw_id
                        break
        if not isinstance(anchor_message_id, int):
            return
        try:
            from jjkingcode.web import db as _db
            _db.repo.save_compaction_checkpoint(
                self.session_id,
                anchor_message_id=anchor_message_id,
                messages=self._agent_state.messages,
                kind=kind,
                focus=focus,
            )
        except Exception as exc:  # noqa: BLE001
            from jjkingcode.web.logging_setup import get_logger
            get_logger("api").exception(
                "compaction checkpoint persist failed",
                extra={"session_id": self.session_id, "err": str(exc)},
            )

    def _init_runtime(self, *, model_messages=None, base_messages=None):
        """Initialize RuntimeContext and AgentState."""
        from jjkingcode.core.agent import AgentState
        from jjkingcode.core import runtime
        from jjkingcode.core.compaction import sanitize_history

        self._agent_state = AgentState()
        converted = (
            sanitize_history(copy.deepcopy(base_messages))
            if isinstance(base_messages, list)
            else []
        )
        history = model_messages if model_messages is not None else getattr(self, "messages", [])
        for m in history:
            role = m.get("role")
            if role not in ("user", "assistant"):
                continue
            content = m.get("content") or ""
            tool_calls = m.get("tool_calls")
            if not content and tool_calls and isinstance(tool_calls, list):
                summaries = []
                for tc in tool_calls:
                    name = tc.get("name", "tool")
                    res = tc.get("result", "")
                    if res:
                        summaries.append(f"[{name}: {res}]")
                    else:
                        summaries.append(f"[{name}]")
                content = "\n".join(summaries)
            if content:
                if (role == "assistant" and converted and converted[-1].get("role") == "assistant"
                        and "images" not in m and "images" not in converted[-1]
                        and "tool_calls" not in converted[-1]):
                    converted[-1]["content"] = f"{converted[-1]['content']}\n\n{content}"
                else:
                    item = {"role": role, "content": content}
                    if "images" in m:
                        item["images"] = m["images"]
                    converted.append(item)
        self._agent_state.messages = converted

        ctx = runtime.get_session_ctx(self.session_id)
        ctx.agent_state = self._agent_state

    # ── Subscriber management ──────────────────────────────────────────

    @staticmethod
    def _trigger_wakeup(wakeup: tuple[object, object] | None) -> None:
        if wakeup is None:
            return
        loop, async_event = wakeup
        try:
            loop.call_soon_threadsafe(async_event.set)
        except RuntimeError:
            pass

    def subscribe(self, *, after_cursor=0, event_stream=None, wakeup: tuple[object, object] | None = None) -> queue.Queue:
        """Replay only unseen events from this live session instance."""
        q: queue.Queue = queue.Queue(maxsize=2000)
        replayed = False
        with self._sub_lock:
            resume = after_cursor if (event_stream == self._event_stream and isinstance(after_cursor, int)
                and not isinstance(after_cursor, bool) and 0 <= after_cursor <= self._event_cursor) else 0
            for evt in self._event_buffer:
                if "event_cursor" in evt.data and evt.data["event_cursor"] <= resume:
                    continue
                try:
                    q.put_nowait(evt)
                    replayed = True
                except queue.Full:
                    break
            self._subscribers.append(q)
            if wakeup is not None:
                self._subscriber_wakeups[id(q)] = wakeup
        if replayed and wakeup is not None:
            self._trigger_wakeup(wakeup)
        return q

    def unsubscribe(self, q: queue.Queue):
        with self._sub_lock:
            self._subscriber_wakeups.pop(id(q), None)
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass

    def event_checkpoint(self) -> tuple[int, int | None]:
        """Return the event head and an idle completion cursor for transports."""
        with self._sub_lock:
            head = self._event_cursor
            return head, head if self.is_idle() else None

    @_serialized_view
    def _broadcast(self, event: ChatEvent):
        if event.type in ("thinking_chunk", "text_chunk"):
            if self._view_answer_saved:
                self._view_answer_saved = False
                self._view_answer_index = None
                self._view_output.clear()
                self._view_thinking.clear()
                self._view_message_id = f"{self.session_id}:answer:{len(self.messages)}"
            text = event.data.get("text", "")
            if isinstance(text, str):
                tail = self._view_output if event.type == "text_chunk" else self._view_thinking
                tail.append(text)
            if event.type == "text_chunk":
                event.data = {**event.data, "message_id": self._view_message_id or f"{self.session_id}:assistant"}
        run = getattr(self, "_active_run", None)
        if run is not None:
            event.data = {**event.data, "run_id": run["id"], "session_id": self.session_id}
            if "run_sequence" not in event.data:
                status = {"permission_request": "waiting_approval", "permission_response": "running"}.get(event.type)
                if event.type == "permission_response" and self._cancel_event.is_set():
                    status = None
                recorded = self._workspace.event(run["id"], event.type, event.data, status=status)
                if recorded is not None:
                    event.data["run_sequence"] = recorded["sequence"]
        with self._sub_lock:
            self._event_cursor = getattr(self, "_event_cursor", 0) + 1
            event.data = {**event.data, "event_cursor": self._event_cursor,
                          "event_stream": getattr(self, "_event_stream", ""), "session_id": self.session_id}
            # Buffer for late-joining subscribers
            self._event_buffer.append(event)
            self._notify_subscribers_locked(event)

    def _notify_subscribers_locked(self, event: ChatEvent) -> None:
        # All producers hold _sub_lock. Retaining the newest cursor makes a gap
        # observable even when the dropped event would have ended the stream.
        for q in self._subscribers:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                q.put_nowait(event)
            self._trigger_wakeup(self._subscriber_wakeups.get(id(q)))

    @_serialized_view
    def _set_run_status(self, status: str, message: str = ""):
        run = getattr(self, "_active_run", None)
        if run is None:
            return
        recorded = self._workspace.event(run["id"], "run_status",
                                         {"state": status, "message": message}, status=status)
        if recorded is not None:
            run["status"] = status
            self._broadcast(ChatEvent("run_status", {
                "state": status, "message": message, "run_sequence": recorded["sequence"],
                "skill_name": run.get("skill_name"),
            }))

    @_serialized_view
    def _emit_tool_event(self, event):
        from jjkingcode.core.agent import ToolStart
        from jjkingcode.web.tool_views import PRIVATE_READ_RESULT, private_tool_call, public_tool_inputs
        config = getattr(self, "_run_config", None) or getattr(self, "config", {})
        calls = getattr(self, "_turn_tool_calls", None)
        if calls is None:
            calls = self._turn_tool_calls = []
        if isinstance(event, ToolStart):
            call_id = event.tool_call_id or uuid.uuid4().hex
            run = getattr(self, "_active_run", None)
            inputs = public_tool_inputs(event.name, event.inputs, config)
            call = {"name": event.name, "inputs": inputs, "status": "running",
                    "tool_call_id": call_id, "run_id": run["id"] if run else None}
            calls.append(call)
            data = {"name": event.name, "inputs": inputs, "tool_call_id": call_id}
            if event.name == "Skill" and isinstance(event.inputs.get("name"), str):
                data["skill_name"] = event.inputs["name"]
            self._broadcast(ChatEvent("tool_start", data))
        else:
            call_id = event.tool_call_id
            call = next((item for item in reversed(calls) if item["status"] == "running" and (
                item["tool_call_id"] == call_id if call_id else item["name"] == event.name
            )), None)
            private = private_tool_call(call) or (call is None and event.name in {"Read", "Grep", "Glob"} and bool(config.get("_input_files")))
            private_result = (PRIVATE_READ_RESULT if event.status == 'success' else
                              '私有输入工具操作已拒绝。' if event.status == 'denied' else '私有输入工具操作失败。')
            if event.name == "ReadRunOutput" and event.status == "success":
                result = "已读取本次调用的日志片段；完整保留内容请查看任务的运行输出。"
            elif private:
                result = private_result
            elif not event.result:
                result = ""
            elif len(event.result) > 2_000:
                result = event.result[:2_000] + f"\n[... 已截断，仅保留前 2,000 / {len(event.result):,} 字符]"
            else:
                result = event.result
            if call is not None:
                call_id = call["tool_call_id"]
                call["status"] = 'error' if event.status == 'error' else ('denied' if event.status == 'denied' else 'done')
                call["result"] = result
            self._broadcast(ChatEvent("tool_end", {"name": event.name,
                "result": result, "permitted": event.permitted,
                "status": event.status, "error_code": event.error_code,
                "tool_call_id": call_id}))

    # ── Sub-agent progress ──

    _SUBAGENT_MAX_STEPS = 40
    _SUBAGENT_TEXT_CHARS = 600
    _SUBAGENT_TEXT_INTERVAL = 0.4

    @staticmethod
    def _subagent_step_summary(inputs) -> str:
        from jjkingcode.web.workspace import public_text
        if not isinstance(inputs, dict):
            return ""
        for key in ("command", "pattern", "file_path", "path", "url", "query",
                    "description", "name", "prompt"):
            value = inputs.get(key)
            if isinstance(value, str) and value.strip():
                return public_text(value, 160)
        value = next((item for item in inputs.values() if isinstance(item, str) and item.strip()), "")
        return public_text(value, 160)

    @_serialized_view
    def _relay_subagent_event(self, call_id: str, task, event, agent_type: str = "") -> None:
        """Fold one child-agent event into its Agent tool card and publish the snapshot."""
        from jjkingcode.core.agent import TextChunk, ToolEnd, ToolStart, TurnDone
        from jjkingcode.multi_agent.subagent import SubAgentStatus
        from jjkingcode.web.tool_views import public_tool_inputs
        from jjkingcode.web.workspace import public_text

        calls = getattr(self, "_turn_tool_calls", None) or []
        call = next((item for item in reversed(calls) if item.get("tool_call_id") == call_id), None)
        if call is None:
            return
        view = call.get("subagent")
        if not isinstance(view, dict):
            view = call["subagent"] = {
                "task_id": str(task.id), "name": public_text(task.name, 80),
                "agent_type": public_text(agent_type or "general-purpose", 80), "status": "pending",
                "steps": [], "hidden_steps": 0, "text": "",
                "input_tokens": 0, "output_tokens": 0, "turns": 0,
            }
        throttles = self.__dict__.setdefault("_subagent_text_emits", {})
        if isinstance(event, SubAgentStatus):
            if event.status not in ("pending", "running", "completed", "failed", "cancelled"):
                return
            view["status"] = event.status
            if event.status not in ("pending", "running"):
                view["input_tokens"] = max(view["input_tokens"], int(task.total_input_tokens or 0))
                view["output_tokens"] = max(view["output_tokens"], int(task.total_output_tokens or 0))
                view["turns"] = max(view["turns"], int(task.turn_count or 0))
                for step in view["steps"]:
                    if step["status"] == "running":
                        step["status"] = "stopped"
                throttles.pop(call_id, None)
        elif isinstance(event, ToolStart):
            config = getattr(self, "_run_config", None) or self.config
            inputs = public_tool_inputs(event.name, event.inputs, config)
            view["steps"].append({
                "id": event.tool_call_id or uuid.uuid4().hex, "name": public_text(event.name, 80),
                "summary": self._subagent_step_summary(inputs), "status": "running",
            })
            overflow = len(view["steps"]) - self._SUBAGENT_MAX_STEPS
            if overflow > 0:
                del view["steps"][:overflow]
                view["hidden_steps"] += overflow
            view["text"] = ""
        elif isinstance(event, ToolEnd):
            step = next((item for item in reversed(view["steps"]) if item["status"] == "running" and (
                item["id"] == event.tool_call_id if event.tool_call_id else item["name"] == event.name)), None)
            if step is None:
                return
            step["status"] = ("error" if event.status == "error" else "denied"
                              if event.status == "denied" or not event.permitted else "done")
        elif isinstance(event, TextChunk):
            if not event.text:
                return
            view["text"] = (view["text"] + event.text)[-self._SUBAGENT_TEXT_CHARS:]
            now = time.monotonic()
            if now - throttles.get(call_id, 0.0) < self._SUBAGENT_TEXT_INTERVAL:
                return
            throttles[call_id] = now
        elif isinstance(event, TurnDone):
            view["input_tokens"] += int(event.input_tokens or 0)
            view["output_tokens"] += int(event.output_tokens or 0)
            view["turns"] += 1
        else:
            return
        self._broadcast(ChatEvent("subagent_event", {
            "tool_call_id": call["tool_call_id"], "subagent": copy.deepcopy(view),
        }))

    # ── Prompt submission ──────────────────────────────────────────────

    def submit_prompt(self, prompt: str, attachment_ids: list[str] | None = None,
                      skill_name: str | None = None, request_key: str | None = None, *,
                      parent_run_id: str | None = None, file_refs: list | None = None,
                      map_context=None, expected_attachments: list[dict] | None = None) -> bool:
        """Start one observed native run with server-owned inputs and workspace."""
        from jjkingcode.web.attachment_routes import get_attachments
        from jjkingcode.web.platform_routes import selected_skill
        from jjkingcode.web.run_requests import agent_request, attachment_versions, request_key as validate_key
        from jjkingcode.web.message_content import (
            ATTACHMENT_CONTEXT, ATTACHMENT_PROMPT, COMBINED_PROMPT, FILE_PROMPT,
            MAP_PROMPT, INPUT_PROMPT, user_message_text,
        )
        original_prompt = prompt
        request_key = validate_key(request_key)
        if not isinstance(prompt, str):
            raise MediaError("prompt 必须是文本", code="invalid_prompt", status=400)
        selected = selected_skill(skill_name, self.config) if skill_name is not None else None
        from jjkingcode.web.protocol import MAX_ATTACHMENT_IDS
        identifiers = attachment_ids if attachment_ids is not None else []
        if not isinstance(identifiers, list) or len(identifiers) > MAX_ATTACHMENT_IDS or any(
                not isinstance(value, str) or not value for value in identifiers):
            raise MediaError(f"attachment_ids 须为最多{MAX_ATTACHMENT_IDS}个附件编号", code="invalid_attachments", status=400)
        if file_refs is not None and not isinstance(file_refs, list):
            raise MediaError("file_refs 必须是资料引用数组", code="invalid_file_reference", status=400)
        if prompt.startswith("/") and (identifiers or file_refs or map_context is not None) and selected is None:
            raise MediaError("附件、资料和地图请随普通聊天消息发送，不与斜杠命令混用", code="invalid_attachments", status=400)
        sources, raw_attachments = [], []
        if identifiers:
            from jjkingcode.voice.streaming_asr import MAX_TRANSCRIPT_CHARS
            from jjkingcode.web.attachments import is_audio_attachment
            store = get_attachments()
            sources, texts = store.sources(self.session_id, identifiers)
            if sum(len(value) for value in texts) > MAX_TRANSCRIPT_CHARS:
                raise MediaError("引用附件文字合计超过128K字符，请拆分", code="input_too_large", status=413)
            blocks = [f"[附件 {identifier}]\n{value}" for identifier, value in zip(dict.fromkeys(identifiers), texts) if value]
            default = INPUT_PROMPT if map_context is not None else COMBINED_PROMPT if file_refs else ATTACHMENT_PROMPT
            context_suffix = (ATTACHMENT_CONTEXT + "\n\n".join(blocks)) if blocks else ""
            prompt = (prompt if prompt.strip() else default) + context_suffix
            raw_attachments = [store.read(aid) for aid in dict.fromkeys(identifiers)]
            if expected_attachments is not None and attachment_versions(raw_attachments) != expected_attachments:
                raise MediaError("附件或校对版本已变化，请重新选择并发起任务", code="input_version_conflict", status=409)
            untranscribed_audio = any(
                is_audio_attachment(item["attachment"]["filename"], item["attachment"]["content_type"])
                and not item["attachment"].get("text")
                for item in raw_attachments
            )
            if untranscribed_audio:
                from jjkingcode.voice.audio_routing import resolve_file_audio_plan
                check_cfg = dict(self.config)
                try:
                    check_cfg["_speech_credentials"] = refresh_speech_credentials()
                except Exception:
                    pass
                audio_plan = resolve_file_audio_plan(check_cfg, with_tools=not check_cfg.get("no_tools"))
                if audio_plan["mode"] == "unavailable":
                    raise MediaError(audio_plan["reason"], code="audio_routing_unavailable", status=409)
        elif selected is not None and not prompt.strip():
            prompt = f"请使用 {selected.name}。"
        map_reference = map_info = map_summary = None
        if map_context is not None:
            from pydantic import ValidationError
            from jjkingcode.web.protocol import MapContextRef
            from jjkingcode.web.map_packets import MapPackets
            try:
                map_reference = map_context if isinstance(map_context, MapContextRef) else MapContextRef.model_validate(map_context)
            except ValidationError as exc:
                raise MediaError("地图引用格式无效", code="invalid_map_context", status=400) from exc
            map_info = MapPackets(self._workspace).read(self.session_id, map_reference).packet
            summary = f"{map_info.feature_count}个要素，WGS84" if map_info.feature_count else "仅视口，WGS84"
            map_summary = f"{map_info.label}（{summary}）"
            if not prompt.strip():
                prompt = MAP_PROMPT
        selected_files, references = [], []
        if file_refs:
            from jjkingcode.web.session_files import MAX_INPUT_BYTES, SessionFiles
            selected_files = SessionFiles(self._workspace).references(file_refs,
                max_bytes=MAX_INPUT_BYTES - sum(len(item["data"]) for item in raw_attachments) - (map_info.size_bytes if map_info else 0))
            references = [reference.model_dump() for reference, _ in selected_files]
            if not original_prompt.strip() and not raw_attachments:
                prompt = INPUT_PROMPT if map_info else FILE_PROMPT
        if prompt.startswith("/") and selected is None:
            with self._turn_lock:
                if self._closing:
                    raise MediaError("会话正在关闭，无法启动任务", status=409)
                if not self.is_idle():
                    return False
                return self._handle_slash(prompt, request_key=request_key)
        if not prompt.strip() and selected is None:
            raise MediaError("请输入任务或选择 Skill", code="invalid_prompt", status=400)
        return self._start_run(prompt, request=agent_request(original_prompt,
            selected.name if selected else None, raw_attachments, references,
            map_reference.model_dump() if map_reference is not None else None), selected=selected,
            identifiers=identifiers, sources=sources, raw_attachments=raw_attachments,
            request_key=request_key, parent_run_id=parent_run_id,
            display_prompt=user_message_text(original_prompt,
                [item["attachment"]["filename"] for item in raw_attachments], selected.name if selected else None,
                [metadata["filename"] for _, metadata in selected_files], map_summary=map_summary))

    def respond_interaction(self, interaction_id: str, response) -> dict:
        from jjkingcode.web.interactions import UserInteractions
        from jjkingcode.web import db
        prepared = UserInteractions.prepare_response(self.session_id, interaction_id, response)
        if 'receipt' not in prepared:
            raw_attachments = []
            attachments_meta = prepared['request'].get('attachments') or []
            if attachments_meta:
                from jjkingcode.web.attachment_routes import get_attachments
                store = get_attachments()
                identifiers = [item['id'] for item in attachments_meta if isinstance(item, dict) and item.get('id')]
                for aid in dict.fromkeys(identifiers):
                    try:
                        raw_attachments.append(store.read(aid))
                    except MediaError:
                        pass
            if not self._start_run(prepared['prompt'], request=prepared['request'], selected=prepared['selected'],
                    raw_attachments=raw_attachments,
                    request_key=prepared['consume']['request_key'], parent_run_id=prepared['origin_run_id'],
                    display_prompt=prepared['display'], interaction_reply=prepared['consume']):
                raise MediaError('会话正忙，回复未提交，填写内容已保留', code='interaction_busy', status=409)
            prepared['receipt'] = UserInteractions.receipt(db.repo.get_interaction(interaction_id))
        current = UserInteractions.read(interaction_id)
        current['values'] = None
        current['form'] = None
        self._broadcast(ChatEvent('user_interaction', {'interaction': current}))
        return prepared['receipt']

    def accepted_run_id(self, request_key: str | None = None) -> str | None:
        if request_key:
            from jjkingcode.web import db
            row = db.repo.find_run_request(self.session_id, request_key)
            return row["id"] if row else None
        return self._last_run_id

    def _touch_runtime(self):
        self.last_active = time.monotonic()


    def _start_run(self, prompt: str, *, request: dict, selected=None, identifiers=(),
                   sources=(), raw_attachments=(), request_key=None, parent_run_id=None,
                   replay=None, display_prompt: str | None = None, interaction_reply: dict | None = None,
                   revise_workbook: bool = False) -> bool:
        from jjkingcode.web import db
        from jjkingcode.web.run_requests import digest, request_key as validate_key
        from jjkingcode.web.run_logs import RunLog
        key = validate_key(request_key)
        display = prompt if display_prompt is None else display_prompt
        input_prompt = prompt
        fingerprint = digest({"request": request, "parent_run_id": parent_run_id})
        with self._turn_lock:
            if self._closing:
                raise MediaError("会话正在关闭，无法启动任务", status=409)
            if key:
                existing = db.repo.find_run_request(self.session_id, key)
                if existing:
                    if existing["request_digest"] != fingerprint:
                        raise MediaError("此请求编号已用于不同输入", code="run_request_conflict", status=409)
                    return True
            if self._busy.is_set():
                self._touch_runtime()
                return False
            self._cancel_event.clear()
            self._busy.set()

        private_keys = ("_web_run_id", "_run_request_counter", "_worktree_cwd", "allowed_root", "_readonly_roots",
                        "_workspace_layout", "_input_files", "_cancel_check", "_on_stop_unconfirmed", "_attachment_ids", "_attachment_sources",
                        "_on_process_output", "_on_process_exit", "_redact_process_output", "_resolve_run_output",
                        "_on_subagent_event",
                        "_prepare_bash_checkpoint", "_prepare_native_file_checkpoint")
        previous = {name: self.config[name] for name in private_keys if name in self.config}

        def restore_context():
            active = self._active_run
            if active is not None:
                try:
                    db.repo.finish_pending_approval(self.session_id, active["id"],
                        status="cancelled" if self._cancel_event.is_set() else "interrupted")
                except Exception:
                    from jjkingcode.web.logging_setup import get_logger
                    get_logger("api").warning("pending approval audit cleanup unavailable")
            for name in private_keys:
                self.config.pop(name, None)
            self.config.update(previous)
            self._run_config = self._execution_spec = self._selected_skill = self._active_run = self._run_log = None
            self._pending_permission = self._pending_approval = None

        try:
            stored_request = request if len(json.dumps(request, ensure_ascii=False)) <= 512 * 1024 else None
            run = self._workspace.begin(self.session_id, display,
                selected.name if selected else None, kind=request["kind"], parent_run_id=parent_run_id,
                request=stored_request, request_key=key, request_digest=fingerprint,
                **({'workspace_layout': 'session'} if request.get('review_file') else {}),
                **({'interaction_reply': interaction_reply} if interaction_reply is not None else {}))
            if run.get("_existing"):
                with self._turn_lock:
                    self._busy.clear()
                return True
            self._active_run = run
            if run.get('_superseded_interactions'):
                from jjkingcode.web.interactions import UserInteractions
                for interaction in run['_superseded_interactions']:
                    self._broadcast(ChatEvent('user_interaction', {'interaction': UserInteractions.view(interaction)}))
            self._last_run_id = run["id"]
            self._workspace.configure(self.config, run)
            self.config["_cancel_check"] = self._cancel_event.is_set
            self._termination_unconfirmed = False
            self._execution_outcome = None
            self._run_failed = self._run_rejected = False
            self._run_log_error = False
            log = self._run_log = RunLog(self._workspace, run["id"], self.config)

            def unconfirmed():
                if self._active_run and self._active_run["id"] == run["id"]:
                    self._termination_unconfirmed = True
                    self._cancel_event.set()

            def output(call_id, stream, text):
                try:
                    log.write(call_id, stream, text)
                except (MediaError, OSError):
                    if not self._run_log_error and self._active_run and self._active_run["id"] == run["id"]:
                        self._run_log_error = True
                        self._broadcast(ChatEvent("run_warning", {"message": "进程输出日志不可用；请检查存储，勿将缺失日志视为没有输出。"}))

            def exited(call_id, outcome):
                try:
                    log.flush(call_id)
                except (MediaError, OSError):
                    output(call_id, "stderr", "[部分输出未能保存]\n")
                if not self._active_run or self._active_run["id"] != run["id"]:
                    return
                self._execution_outcome = dict(outcome)
                if not outcome.get("termination_confirmed", False):
                    unconfirmed()
                self._broadcast(ChatEvent("process_exit", {"tool_call_id": call_id, **outcome}))
                return log.has_call_output(call_id)

            def resolve_run_output(config):
                # Background workers can inherit configuration but not this
                # foreground run's authority to return log text to its model.
                if (threading.current_thread() is not self._agent_thread or self._active_run is not run
                        or self._cancel_event.is_set() or config.get("_command_surface") != "web"
                        or (config.get("_session_id"), config.get("_web_run_id"))
                        != (self.session_id, run["id"])):
                    return None
                return log

            def subagent_event(call_id, task, event, agent_type):
                # Children run on worker threads and may outlive this run.
                if self._active_run is run:
                    self._relay_subagent_event(call_id, task, event, agent_type)

            self.config.update(_on_stop_unconfirmed=unconfirmed, _on_process_output=output,
                               _on_process_exit=exited, _redact_process_output=log.redact,
                               _resolve_run_output=resolve_run_output,
                               _on_subagent_event=subagent_event)
            self.config["_attachment_ids"] = list(dict.fromkeys(identifiers))
            self.config["_attachment_sources"] = list(sources)
            if request["kind"] == "agent":
                self._workspace.ensure_project_outputs_dir(self.config)
            self.config["_input_files"] = self._workspace.stage_inputs(self.config, list(raw_attachments)) if raw_attachments else []
            input_snapshot = request.get('interaction_context', {}).get('input_snapshot')
            if input_snapshot:
                self._workspace.restore_inputs(run, input_snapshot['manifest'],
                                               snapshot_run_id=input_snapshot['source_run_id'])
                self.config['_input_files'].extend(copy.deepcopy(input_snapshot['files']))
            if request["kind"] == "agent" and request.get("file_refs"):
                from jjkingcode.web.message_content import FILE_CONTEXT
                from jjkingcode.web.session_files import SessionFiles
                pinned = SessionFiles(self._workspace).pin_all(self.session_id,
                    request["file_refs"], cancelled=self._cancel_event.is_set)
                self._workspace.mirror_pinned_inputs(self.config, pinned)
                descriptors = [{key: asset[key] for key in ("id", "filename", "path", "sha256", "size_bytes", "content_type")}
                               for asset in pinned]
                self.config["_input_files"].extend(descriptors)
                prompt += FILE_CONTEXT + json.dumps(descriptors, ensure_ascii=False, allow_nan=False)
            if request["kind"] == "agent" and request.get("map_context"):
                from jjkingcode.web.map_packets import MapPackets
                from jjkingcode.web.message_content import MAP_CONTEXT
                from jjkingcode.web.protocol import MapContextRef
                reference = MapContextRef.model_validate(request["map_context"])
                inputs = MapPackets(self._workspace).inputs(self.session_id, reference,
                    cancelled=self._cancel_event.is_set)
                paths = {item["path"]: item for item in self.config["_input_files"]}
                for item in inputs:
                    if item["path"] in paths:
                        paths[item["path"]]["role"] = item["role"]
                    else:
                        self.config["_input_files"].append(item)
                prompt += MAP_CONTEXT + json.dumps({"reference": reference.model_dump(), "files": inputs,
                    "crs": "EPSG:4326"}, ensure_ascii=False, allow_nan=False)
            if request["kind"] == "command":
                request = copy.deepcopy(request)
                if revise_workbook:
                    from jjkingcode.web.workbook_review import WorkbookReview
                    revision = request['review_revision']

                    def correct(data):
                        corrected, revision['old_value'] = WorkbookReview.replace_value(data, revision)
                        return corrected

                    request['manifest'] = self._workspace.fork_inputs(run,
                        request['manifest'], request['snapshot_run_id'], revision['source']['path'], correct)
                    request['snapshot_run_id'] = run['id']
                elif replay is not None:
                    self._workspace.restore_inputs(run, request["manifest"],
                        snapshot_run_id=request["snapshot_run_id"])
                else:
                    request["manifest"] = self._workspace.snapshot_inputs(parent_run_id, run,
                        request["include_paths"], request["path"], request["sha256"])
                    request["snapshot_run_id"] = run["id"]
                    if request.get('review_file'):
                        from jjkingcode.web.workbook_review import WorkbookReview
                        request['review_recipe'] = WorkbookReview(self._workspace).prepare(request)
                db.repo.set_run_request(run["id"], request)
                self._execution_spec = request
                self.config["_input_files"] = [{key: item[key] for key in ("path", "kind", "sha256", "size_bytes")}
                                                for item in request["manifest"]]
            self._run_config = dict(self.config)
            try:
                self._run_config["_speech_credentials"] = refresh_speech_credentials()
            except Exception:
                pass
            if raw_attachments:
                from jjkingcode.core.image_capabilities import image_input_support
                if image_input_support(self._run_config, with_tools=not self._run_config.get('no_tools')) is True:
                    import base64
                    from jjkingcode.tools.file import normalize_image
                    pictures = [item['data'] for item in raw_attachments
                                if item['attachment']['content_type'] in {'image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/bmp', 'image/x-ms-bmp'}]
                    images = [base64.b64encode(normalize_image(data, allowed_formats={'PNG', 'JPEG', 'WEBP', 'GIF', 'BMP'})).decode('ascii')
                              for data in pictures]
                    if sum(map(len, images)) > 12 * 1024 * 1024:
                        raise MediaError('图片合计过大，请缩小后重试', code='image_too_large', status=413)
                    if images:
                        self._run_config['_input_images'] = images
            self._run_config['_interaction_task_prompt'] = request.get('interaction_context', {}).get('task_prompt', input_prompt)
            self._run_config['_interaction_input_snapshot'] = input_snapshot
            if request.get('interaction_context'):
                if interaction_reply:
                    self._run_config['_interaction_origin_run'] = request['interaction_context']['origin_run_id']
                cap = set(request['interaction_context']['allowed_tools'])
                inherited = self._run_config.get('_allowed_tools')
                if inherited is not None:
                    cap.intersection_update(inherited)
                self._run_config['_allowed_tools'] = sorted(cap)
            self._selected_skill = selected
            self._turn_tool_calls = []
            self._touch_runtime()
            with self._sub_lock:
                self._event_buffer.clear()
                self._run_first_cursor = self._event_cursor + 1
            committed_message = run.get('_interaction_message')
            if committed_message is not None:
                db.repo.set_interaction_message_context(self.session_id, committed_message['id'], prompt)
            user_msg_id = self._append_msg({'role': 'user', 'content': display,
                                            **({'created_at': committed_message['created_at']} if committed_message else {})},
                                           model_content=prompt if prompt != display else None, request_key=key,
                                           persisted=committed_message is not None,
                                           db_id=committed_message['id'] if committed_message else None)
            raw_prompt_for_restore = (
                request["prompt"]
                if request.get("kind") == "agent" and isinstance(request.get("prompt"), str)
                else display
            )
            turn_capture = None
            if isinstance(user_msg_id, int):
                try:
                    from jjkingcode.web.rollback import begin_turn_capture
                    turn_capture = begin_turn_capture(
                        self.session_id,
                        user_message_id=user_msg_id,
                        run_id=run["id"],
                        prompt_text=raw_prompt_for_restore,
                        workspace_root=run.get("workspace", self.project_path),
                        workspace_layout=run.get("workspace_layout", "project"),
                        started_at=min(time.time(), float(run.get("created_at") or time.time())),
                    )
                except Exception:
                    turn_capture = None
            if turn_capture is not None:
                checkpoint_hooks = {
                    "_prepare_bash_checkpoint": turn_capture.ensure_pre_bash_blobs,
                    "_prepare_native_file_checkpoint": turn_capture.prepare_native_edit,
                }
                self.config.update(checkpoint_hooks)
                if self._run_config is not None:
                    self._run_config.update(checkpoint_hooks)
            initial_state = "stopping" if self._cancel_event.is_set() else "running"
            self._set_run_status(initial_state)
            self._broadcast(ChatEvent("status", {"state": initial_state}))
        except Exception:
            try:
                if self._active_run:
                    db.repo.set_run_outcome(self._active_run["id"], termination_confirmed=True)
                self._set_run_status("cancelled" if self._cancel_event.is_set() else "failed",
                                     "任务已停止，未启动执行" if self._cancel_event.is_set() else "任务初始化失败，未启动执行")
            finally:
                with self._turn_lock:
                    restore_context()
                    self._busy.clear()
            raise

        def execute():
            turn_done = None
            self._run_failure_reason = ''
            try:
                if turn_capture is not None:
                    try:
                        turn_capture.scan_pre_turn()
                    except Exception:
                        pass
                task_prompt = prompt
                if raw_attachments and not self._run_config.get('_input_images'):
                    from jjkingcode.tools.file import ocr_image_bytes
                    for item in raw_attachments:
                        image = item['attachment']
                        if self._cancel_event.is_set():
                            break
                        if not image['content_type'].startswith('image/'):
                            continue
                        if image.get('text'):
                            task_prompt += f"\n[附件 {image['id']}：当前仅提供已保存的文字，没有向模型发送图片。]"
                            continue
                        text = ocr_image_bytes(item['data'], 'chi_sim+eng')
                        if text:
                            snippet = text[:2000]
                            suffix = '（超限，已截断）' if len(text) > len(snippet) else ''
                            task_prompt += f"\n[附件 {image['id']}：本地 OCR，仅文字，非画面理解{suffix}]\n{snippet}"
                        else:
                            task_prompt += f"\n[附件 {image['id']}：当前未发送图片，且本地 OCR 无可用文字；不要声称已看过图片。]"
                if raw_attachments:
                    from jjkingcode.web.attachments import is_audio_attachment
                    audio_items = [
                        item for item in raw_attachments
                        if is_audio_attachment(item['attachment']['filename'], item['attachment']['content_type'])
                    ]
                    if audio_items:
                        import base64
                        from pathlib import Path
                        from jjkingcode.voice.asr_backends import BACKENDS
                        from jjkingcode.voice.audio_routing import resolve_file_audio_plan
                        from jjkingcode.voice.stt import _audio_file_to_compact_audio
                        from jjkingcode.web.attachment_routes import get_attachments
                        plan = resolve_file_audio_plan(self._run_config, with_tools=not self._run_config.get('no_tools'))
                        if plan['mode'] == 'unavailable' and any(not item['attachment'].get('text') for item in audio_items):
                            raise MediaError(plan['reason'], code='audio_routing_unavailable', status=409)
                        input_audios: list[dict] = []
                        store = get_attachments()
                        transcribed_any = False
                        for item in audio_items:
                            if self._cancel_event.is_set():
                                break
                            att = item['attachment']
                            aid = att['id']
                            attached_raw = False
                            if plan['attach_audio']:
                                try:
                                    compact_bytes, fmt = _audio_file_to_compact_audio(item['data'], Path(att['filename']).suffix)
                                    b64 = base64.b64encode(compact_bytes).decode('ascii')
                                    if sum(len(a['data']) for a in input_audios) + len(b64) <= 24 * 1024 * 1024:
                                        input_audios.append({'data': b64, 'format': fmt})
                                        attached_raw = True
                                except MediaError as exc:
                                    if not plan['asr_backend'] and not att.get('text'):
                                        raise
                                    task_prompt += f"\n[附件 {aid}：原生音频未能附带（{exc.message}），将使用转写文字。]"
                            if not att.get('text') and plan['asr_backend']:
                                backend = BACKENDS[plan['asr_backend']]
                                try:
                                    asr_res = backend.transcribe(att['filename'], item['data'], dict(self._run_config))
                                    try:
                                        store.store_auto_transcript(aid, asr_res)
                                        transcribed_any = True
                                    except Exception:
                                        pass
                                    engine_label = f"{backend.label} ({plan['local_engine']})" if plan.get('local_engine') else backend.label
                                    task_prompt += f"\n[附件 {aid} 语音转写（{engine_label}）]\n{asr_res['text']}"
                                except MediaError as exc:
                                    if attached_raw:
                                        task_prompt += f"\n[附件 {aid}：辅助转写未完成（{exc.message}），已直接将原始音频送入多模态模型。]"
                                    else:
                                        raise
                            elif attached_raw and not att.get('text'):
                                task_prompt += f"\n[附件 {aid}：原始音频已随本轮直接送入多模态模型，请结合原声回答。]"
                        if transcribed_any:
                            attachment_ids = list(self._run_config.get('_attachment_ids') or ())
                            if attachment_ids:
                                refreshed_sources, _ = store.sources(self.session_id, attachment_ids)
                                self._run_config['_attachment_sources'] = list(refreshed_sources)
                                with self._turn_lock:
                                    self.config['_attachment_sources'] = list(refreshed_sources)
                        if input_audios:
                            self._run_config['_input_audios'] = input_audios
                if not self._execution_spec and not str(self._run_config.get("model") or "").strip():
                    raise ValueError("尚未配置对话模型，请先在设置中添加并启用模型提供商。")
                turn_done = self._run_command(task_prompt) if self._execution_spec else self._run_agent(task_prompt)
            except Exception as exc:
                from jjkingcode.web.workspace import public_text
                self._run_failed = True
                self._broadcast(ChatEvent("error", {"message": public_text(str(exc), 1000)}))
            finally:
                if turn_capture is not None:
                    try:
                        turn_capture.finalize()
                    except Exception:
                        pass
                try:
                    log.flush()
                except (MediaError, OSError):
                    self._broadcast(ChatEvent("run_warning", {"message": "部分输出日志未能保存。"}))
                with self._turn_lock:
                    unconfirmed_stop = self._termination_unconfirmed
                    cancelled = self._cancel_event.is_set() or self._run_rejected
                    status = "failed" if unconfirmed_stop else "cancelled" if cancelled else "failed" if self._run_failed else "completed"
                    try:
                        outcome = self._execution_outcome or {}
                        db.repo.set_run_outcome(run["id"], termination_confirmed=not unconfirmed_stop,
                            exit_code=outcome.get("exit_code") if self._execution_spec else None)
                        reason = ('子进程停止未确认，请检查本机执行环境。' if unconfirmed_stop else
                                  (self._run_failure_reason or '任务执行失败，请检查运行输出。') if status == 'failed' else '')
                        self._set_run_status(status, reason)
                        if status in {'failed', 'cancelled', 'interrupted'}:
                            from jjkingcode.web.interactions import UserInteractions
                            for interaction in db.repo.invalidate_run_interactions(run['id']):
                                self._broadcast(ChatEvent('user_interaction', {'interaction': UserInteractions.view(interaction)}))
                        if turn_done is not None:
                            self._broadcast(ChatEvent("turn_done", turn_done))
                    finally:
                        restore_context()
                        self._touch_runtime()
                        self._busy.clear()
                        self._broadcast(ChatEvent("status", {"state": "idle"}))
                if status == "completed" and not getattr(self, "_closing", False):
                    self._maybe_continue_goal(
                        last_text=getattr(self, "_last_turn_text", ""),
                        had_interaction=bool(getattr(self, "_last_turn_had_interaction", False)),
                    )

        self._agent_thread = threading.Thread(target=execute, daemon=True)
        self._agent_thread.start()
        return True

    def submit_file_run(self, source_run_id: str, body: dict) -> dict:
        from jjkingcode.web.run_requests import command_request, execution_command, request_key
        from jjkingcode.web.platform_routes import _active_tools
        source = self._workspace.get_run(source_run_id)
        if source["session_id"] != self.session_id:
            raise MediaError("输入任务不属于当前会话", status=404)
        spec = command_request(body)
        key = request_key(body.get("request_key"))
        if key is None:
            raise MediaError("运行请求必须包含 request_key", status=400)
        if "Bash" not in _active_tools(self.config) or self.config.get("shell_policy") == "deny" or self.config.get("permission_mode") == "plan":
            raise MediaError("当前配置不允许执行脚本", code="execution_disabled", status=409)
        execution_command(spec)
        accepted = self._start_run(f"运行文件：{spec['path']}", request=spec,
            request_key=key, parent_run_id=source_run_id)
        if not accepted:
            raise MediaError("此会话有活动任务，请先等待结束或停止", status=409)
        return {"accepted": True, "run_id": self.accepted_run_id(key), "session_id": self.session_id}

    def submit_workbook_revision(self, artifact_id: str, body: dict) -> dict:
        from jjkingcode.web.platform_routes import _active_tools
        from jjkingcode.web.run_requests import execution_command
        from jjkingcode.web.workbook_review import WorkbookReview

        source, key, spec = WorkbookReview(self._workspace).revision(self.session_id, artifact_id, body)
        if ('Bash' not in _active_tools(self.config) or self.config.get('shell_policy') == 'deny'
                or self.config.get('permission_mode') == 'plan'):
            raise MediaError('当前配置不允许执行脚本', code='execution_disabled', status=409)
        execution_command(spec)
        locator = spec['review_revision']['source']
        title = f"纠错并重算：{locator['sheet']}!{locator['cell']} · {spec['path']}"
        if not self._start_run(title, request=spec, request_key=key, parent_run_id=source, revise_workbook=True):
            raise MediaError('会话正忙，未启动重算', code='review_busy', status=409)
        return {'accepted': True, 'run_id': self.accepted_run_id(key), 'session_id': self.session_id}

    def retry_run(self, source_run_id: str, body: dict) -> dict:
        from jjkingcode.web import db
        from jjkingcode.web.run_requests import attachment_versions, execution_command, request_key
        if not isinstance(body, dict) or set(body) != {"request_key"}:
            raise MediaError("重新执行只接受 request_key，输入由原任务恢复", status=400)
        key = request_key(body["request_key"])
        if not key:
            raise MediaError("重新执行必须包含 request_key", status=400)
        source = self._workspace.get_run(source_run_id)
        if source["session_id"] != self.session_id or source["status"] not in {"completed", "failed", "cancelled", "interrupted"}:
            raise MediaError("只能重新执行当前会话已结束或中断的任务", status=409)
        spec = db.repo.get_run_request(source_run_id)
        if not isinstance(spec, dict) or spec.get("version") not in {1, 2, 3, 4}:
            raise MediaError("旧任务缺少完整输入描述，请手动发起新任务", code="run_not_retryable", status=409)
        if spec.get('kind') == 'agent' and spec['version'] == 4:
            from jjkingcode.web.interactions import UserInteractions
            continuation = UserInteractions.restore_request(spec)
            accepted = self._start_run(continuation['prompt'], request=spec, selected=continuation['selected'],
                request_key=key, parent_run_id=source_run_id, replay=True, display_prompt=continuation['display'])
        elif spec.get("kind") == "agent":
            if spec["version"] == 3 and not isinstance(spec.get("map_context"), dict):
                raise MediaError("地图任务缺少原始地图引用，请手动发起新任务", code="run_not_retryable", status=409)
            from jjkingcode.web.attachment_routes import get_attachments
            references = spec.get("attachments", [])
            identifiers = [item["id"] for item in references]
            if identifiers:
                store = get_attachments()
                store.sources(self.session_id, identifiers)
                current = attachment_versions([store.read(aid) for aid in identifiers])
                if current != references:
                    raise MediaError("附件或校对版本已变化，请重新选择并发起任务", code="input_version_conflict", status=409)
            accepted = self.submit_prompt(spec["prompt"], identifiers, spec.get("skill_name"), key,
                                          parent_run_id=source_run_id,
                                          expected_attachments=references if references else None,
                                          **({"file_refs": spec.get("file_refs", [])} if spec["version"] in {2, 3} else {}),
                                          **({"map_context": spec["map_context"]} if spec["version"] == 3 else {}))
        elif spec.get("kind") == "command" and spec["version"] == 1 and spec.get("manifest") and spec.get("snapshot_run_id"):
            from jjkingcode.web.platform_routes import _active_tools
            if "Bash" not in _active_tools(self.config) or self.config.get("shell_policy") == "deny" or self.config.get("permission_mode") == "plan":
                raise MediaError("当前配置不允许执行脚本", code="execution_disabled", status=409)
            execution_command(spec)
            accepted = self._start_run(f"重新执行文件：{spec['path']}", request=spec,
                request_key=key, parent_run_id=source_run_id, replay=True)
        else:
            raise MediaError("该任务没有完整可复用的输入快照", code="run_not_retryable", status=409)
        if not accepted:
            raise MediaError("此会话有活动任务，请先等待结束或停止", status=409)
        return {"accepted": True, "run_id": self.accepted_run_id(key), "session_id": self.session_id}

    def _run_command(self, prompt: str):
        from jjkingcode.core.agent import run_tool_call, PermissionRequest, ToolStart, ToolEnd
        from jjkingcode.web.run_requests import execution_command
        from jjkingcode.core import runtime
        self._agent_state.messages.append({"role": "user", "content": prompt})
        spec = self._execution_spec
        generator = run_tool_call("Bash", {"command": execution_command(spec), "timeout": spec["timeout"]},
                                  self._run_config, cancel_check=self._cancel_event.is_set)
        ctx = runtime.get_session_ctx(self.session_id)
        ctx.in_web_turn = True
        try:
            for event in generator:
                if self._cancel_event.is_set():
                    break
                if isinstance(event, PermissionRequest):
                    self._await_permission(event)
                elif isinstance(event, (ToolStart, ToolEnd)):
                    self._emit_tool_event(event)
                    if isinstance(event, ToolEnd) and not event.permitted:
                        self._run_rejected = True
        finally:
            generator.close()
            ctx.in_web_turn = False
        outcome = self._execution_outcome
        if self._cancel_event.is_set():
            self._stop_tool_cards()
            message = "已请求停止文件执行。" if not self._termination_unconfirmed else "子进程停止未确认。"
        elif self._run_rejected:
            message = "已拒绝执行，没有启动脚本。"
        elif not outcome or outcome.get("reason") != "exited" or outcome.get("exit_code") != 0:
            self._run_failed = True
            message = f"文件执行失败，退出码：{outcome.get('exit_code') if outcome else '未启动'}。请查看运行输出。"
        elif spec.get('review_recipe'):
            from jjkingcode.web.workbook_review import WorkbookReview
            review = WorkbookReview(self._workspace)
            on_artifact = ctx.on_artifact
            ctx.on_artifact = lambda artifact: self._broadcast(ChatEvent('artifact_ready', {
                **artifact, 'artifact_id': artifact['id'],
            }))
            try:
                self._workspace.publish(self._run_config, spec['review_recipe']['output'],
                    review_metadata=lambda data: review.output_metadata(spec, data))
            finally:
                ctx.on_artifact = on_artifact
            message = '脚本执行完成，已发布可审阅工作簿。可从结果单元格追溯并修改声明的来源。'
        else:
            message = "文件执行完成，退出码：0。工作目录中的结果尚未自动发布，请选择文件发布。"
        self._agent_state.messages.append({"role": "assistant", "content": message})
        self._append_msg({"role": "assistant", "content": message, "tool_calls": self._turn_tool_calls})
        self._broadcast(ChatEvent("text_chunk", {"text": message}))
        return None if self._cancel_event.is_set() else {"input_tokens": 0, "output_tokens": 0}

    @_serialized_view
    def _stop_tool_cards(self):
        for call in self._turn_tool_calls:
            if call["status"] == "running":
                call["status"] = "stopped"
                call["result"] = (
                    "对话循环已停止，但子进程停止未确认。" if getattr(self, "_termination_unconfirmed", False)
                    else "已请求停止；当前工具可能已完成，但结果未返回。")
                self._broadcast(ChatEvent("tool_stopped", {"name": call["name"],
                    "tool_call_id": call["tool_call_id"], "result": call["result"]}))

    def active_run_state(self) -> dict:
        from jjkingcode.web import db
        with self._sub_lock:
            run = getattr(self, "_active_run", None)
            pending = getattr(self, "_pending_permission", None)
            busy = not self.is_idle()
            rid = run["id"] if run else None if busy else self._last_run_id
            first = next((item.data["event_cursor"] for item in self._event_buffer
                          if item.data.get("run_id") == rid and "event_cursor" in item.data), None)
            replay_after = first - 1 if first is not None else self._event_cursor
            result = {"run_id": rid, "busy": busy,
                      "pending_permission": dict(pending) if pending and not self._cancel_event.is_set() else None,
                      "event_stream": self._event_stream, "event_cursor": self._event_cursor,
                      "replay_after": replay_after,
                      "replay_truncated": bool(run and first is not None and first > self._run_first_cursor)}
        metadata = None if getattr(_transport_local, "inside_view", False) else (
            db.repo.get_run_info(rid) if rid else None
        )
        if getattr(_transport_local, "inside_view", False):
            return result
        result.update(run_status=metadata["status"] if metadata else None,
                      run_sequence=metadata["sequence"] if metadata else 0,
                      request_key=metadata.get("request_key") if metadata else None,
                      project_other_active_sessions=active_project_runs(self.project_id, exclude_session_id=self.session_id))
        return result

    def request_stop(self, run_id: str | None = None, *, match_run_id: bool = False) -> bool:
        """Cancel the current run; optionally match an ID, including explicit null."""
        with self._turn_lock:
            active = getattr(self, "_active_run", None)
            current_id = active['id'] if active else None
            if not self._busy.is_set() or ((match_run_id or run_id is not None) and current_id != run_id):
                return False
            if self._cancel_event.is_set():
                return True
            self._cancel_event.set()
            from jjkingcode.core import runtime
            ctx = runtime.get_session_ctx(self.session_id)
            pending = ctx.web_input_event
            if pending is not None:
                pending.set()
            self._set_run_status("stopping")
            self._broadcast(ChatEvent("status", {"state": "stopping"}))
            return True

    def _handle_slash(self, line: str, *, request_key: str | None = None) -> bool:
        """Dispatch Web operations without redirecting process-global streams."""
        self._touch_runtime()
        compaction_seq_before = int(getattr(self._agent_state, "_compaction_seq", 0))
        try:
            result = _web_handle_slash(line, self._agent_state, self.config, session=self)
        except ValueError as exc:
            from jjkingcode.web.commands import CommandResult
            result = CommandResult(f"命令执行失败：{exc}")
        except Exception as exc:
            payload = {"message": str(exc)}
            if request_key:
                payload["request_key"] = request_key
            self._broadcast(ChatEvent("error", payload))
            return True
        if result.skill is not None:
            # Slash-invoked Skills use the same owned run, workspace, request
            # idempotency and native Skill executor as the workbench selector.
            return self.submit_prompt(result.skill_args, skill_name=result.skill.name,
                                      request_key=request_key)
        if result.prompt_to_run:
            return self.submit_prompt(result.prompt_to_run, request_key=request_key)
        display = result.display_command or line
        if result.clear_history:
            self.clear_messages()
        else:
            user_msg_id = self._append_msg({"role": "user", "content": display}, request_key=request_key)
            assistant_msg_id = (
                self._append_msg({"role": "assistant", "content": result.output})
                if result.output
                else None
            )
            compaction_seq_after = int(getattr(self._agent_state, "_compaction_seq", 0))
            if compaction_seq_after > compaction_seq_before:
                parts = line.strip().split(None, 1)
                focus = parts[1].strip() if len(parts) > 1 else ""
                anchor_id = assistant_msg_id if isinstance(assistant_msg_id, int) else user_msg_id
                self._persist_compaction_checkpoint(
                    anchor_message_id=anchor_id,
                    kind="manual",
                    focus=focus,
                )
            if isinstance(user_msg_id, int):
                try:
                    from jjkingcode.web.rollback import begin_turn_capture
                    cap = begin_turn_capture(
                        self.session_id,
                        user_message_id=user_msg_id,
                        run_id=None,
                        prompt_text=display,
                        workspace_root=self.project_path,
                        workspace_layout="none",
                        started_at=time.time(),
                    )
                    cap.finalize()
                except Exception:
                    pass
        self._broadcast(ChatEvent("command_result", {
            "command": display, "output": result.output or "(done)",
        }))
        return True

    def _await_permission(self, event):
        """Wait on the current native generator; the DB is an audit/index only."""
        from jjkingcode.core import runtime
        from jjkingcode.core.agent import _trace_emit
        from jjkingcode.web import db
        from jjkingcode.web.protocol import PendingPermission
        from jjkingcode.web.workspace import public_multiline_text
        ctx = runtime.get_session_ctx(self.session_id)
        evt = threading.Event()
        request_id = uuid.uuid4().hex
        timeout = getattr(self, "_permission_timeout", 300)
        if type(timeout) not in (int, float) or not 0 <= timeout <= 300:
            timeout = 300
        description = event.description
        log = getattr(self, "_run_log", None)
        if log is not None:
            description = log.redact(description)
        description = public_multiline_text(description, 8000)
        approval = None
        event.granted = False
        event.denial_reason = "cancelled"
        try:
            with self._turn_lock:
                run = self._active_run
                if self._cancel_event.is_set():
                    return
                if run is None or not self._busy.is_set():
                    raise MediaError("审批需要绑定当前原生任务", code="approval_not_live", status=409)
                approval = {
                    "id": "appr_" + uuid.uuid4().hex,
                    "token": "ct_" + uuid.uuid4().hex,
                    "request_id": request_id, "run_id": run["id"],
                    "call_id": event.call_id or request_id,
                    "arguments": copy.deepcopy(event.arguments),
                    "deadline": time.monotonic() + timeout,
                    "expires_at": time.time() + timeout, "outcome": None,
                }
                # No executable arguments or private bodies are duplicated in
                # audit storage. The original generator keeps the bound call.
                db.repo.create_pending_approval(
                    approval_id=approval["id"], continuation_token=approval["token"],
                    session_id=self.session_id, run_id=run["id"],
                    turn=event.turn, step=event.step, call_id=approval["call_id"],
                    tool_name=event.tool_name or "operation", arguments={"payload_omitted": True},
                    reason=description, risk_level="requires_confirmation", expires_in_seconds=timeout)
                ctx.web_input_event, ctx.web_input_id = evt, request_id
                self._pending_approval = approval
                self._pending_permission = PendingPermission(
                    description=description, request_id=request_id, run_id=run["id"],
                    session_id=self.session_id).model_dump()
            _trace_emit(self._trace_writer, "approval_asked", id=approval["id"],
                call_id=approval["call_id"], tool_name=event.tool_name or "operation",
                reason=description, continuation_token="", expires_at=approval["expires_at"],
                turn=event.turn, step=event.step)
            self._broadcast(ChatEvent("permission_request", dict(self._pending_permission)))
            evt.wait(timeout=timeout)
            with self._turn_lock:
                cancelled = self._cancel_event.is_set()
                # Only the owned, atomic decision method can fill this field.
                # Raw text/event wakeups are not execution permits.
                outcome = approval["outcome"]
                event.granted = not cancelled and outcome == "allowed-once"
                event.denial_reason = ("cancelled" if cancelled else "" if event.granted
                                       else "rejected" if outcome == "rejected" else "timeout")
                if outcome is None:
                    db.repo.finish_pending_approval(self.session_id, run["id"],
                        approval["id"], status="cancelled" if cancelled else "expired")
                trace_outcome = outcome or ("cancelled" if cancelled else "expired")
            _trace_emit(self._trace_writer, "approval_decided", id=approval["id"],
                call_id=approval["call_id"], outcome=trace_outcome)
            if event.denial_reason == "timeout":
                self._broadcast(ChatEvent("error", {"message": "Permission request timed out"}))
        finally:
            with self._turn_lock:
                if ctx.web_input_event is evt:
                    ctx.web_input_event, ctx.web_input_id = None, ""
                if self._pending_approval is approval:
                    self._pending_approval = None
                    self._pending_permission = None
            if approval is not None:
                self._broadcast(ChatEvent("permission_response", {"granted": event.granted, "request_id": request_id}))

    def _relay_nested_event(self, event):
        from jjkingcode.core.agent import PermissionRequest, ToolStart, ToolEnd
        if isinstance(event, PermissionRequest):
            self._await_permission(event)
        elif isinstance(event, (ToolStart, ToolEnd)):
            self._emit_tool_event(event)

    def _create_user_input(self, spec, origin):
        from jjkingcode.web.interactions import UserInteractions
        run = getattr(self, "_active_run", None)
        try:
            thread = getattr(self, '_agent_thread', None)
            if thread is None or thread.ident != threading.get_ident():
                raise MediaError('后台任务没有前台用户输入适配器', code='interaction_adapter_unavailable', status=409)
            if not run or self._cancel_event.is_set() or origin.get("run_id") != run["id"]:
                raise MediaError("来源任务已停止", code="interaction_source_unavailable", status=409)
            config = self._run_config or {}
            origin = {**origin, 'task_prompt': config.get('_interaction_task_prompt', ''),
                      'input_files': config.get('_input_files', []),
                      'input_snapshot': config.get('_interaction_input_snapshot')}
            return UserInteractions.create(self.session_id, run["id"], spec, origin, self._workspace)
        except MediaError as exc:
            return {"status": "error", "error": exc.message, "code": exc.code}

    def _run_agent(self, prompt: str):
        """Iterate agent.run() cooperatively, persisting any partial reply."""
        from jjkingcode.core.agent import (run, TextChunk, ThinkingChunk, ToolStart,
                           ToolEnd, TurnDone, PermissionRequest, UserInputRequested, QuotaPause, RunFailure)
        from jjkingcode.core import runtime

        config = getattr(self, "_run_config", None) or getattr(self, "config", {})
        selected = getattr(self, "_selected_skill", None)
        ctx = runtime.get_session_ctx(self.session_id)
        ctx.in_web_turn = True

        self._last_turn_had_interaction = False
        self._last_turn_text = ""
        step_text_chunks: list[str] = []
        step_thinking_chunks: list[str] = []
        self._current_text_chunks = step_text_chunks
        flushed_text_parts: list[str] = []
        flushed_tool_count = 0
        saved_any_assistant = False
        tool_calls: list[dict] = []
        self._turn_tool_calls = tool_calls
        pending_ends = {}
        self._agent_state.pending_tool_ends = pending_ends
        state_start = len(self._agent_state.messages)
        compaction_seq_before = int(getattr(self._agent_state, "_compaction_seq", 0))
        input_tokens = 0
        output_tokens = 0
        cache_read_tokens = 0
        cache_write_tokens = 0
        model_responses = 0
        media_tokens: dict[str, int] = {}
        error = None
        event_stream = None

        def _flush_step_text():
            nonlocal saved_any_assistant
            if not step_text_chunks:
                return
            step_text = "".join(step_text_chunks)
            step_text_chunks.clear()
            step_thinking = "".join(step_thinking_chunks)
            step_thinking_chunks.clear()
            if not step_text.strip():
                with self._transport_lock:
                    if not self._view_output.value().strip():
                        self._view_output.clear()
                    if not self._view_thinking.value().strip():
                        self._view_thinking.clear()
                return
            flushed_text_parts.append(step_text)
            self._append_msg({"role": "assistant", "content": step_text,
                              **({"thinking": step_thinking} if step_thinking else {})})
            saved_any_assistant = True

        def _flush_step_tools(*, include_running: bool = False):
            nonlocal flushed_tool_count, saved_any_assistant
            pending_tools = tool_calls[flushed_tool_count:]
            if not pending_tools:
                return
            if not include_running and any(call.get("status") == "running" for call in pending_tools):
                return
            flushed_tool_count = len(tool_calls)
            step_thinking = ""
            if not step_text_chunks and step_thinking_chunks:
                step_thinking = "".join(step_thinking_chunks)
                step_thinking_chunks.clear()
            self._append_msg({"role": "assistant", "content": "", "tool_calls": copy.deepcopy(pending_tools),
                              **({"thinking": step_thinking} if step_thinking else {})})
            saved_any_assistant = True

        ctx.on_nested_event = self._relay_nested_event
        ctx.on_user_input = self._create_user_input
        ctx.on_artifact = lambda artifact: self._broadcast(ChatEvent("artifact_ready", {
            **artifact, "artifact_id": artifact["id"],
        }))

        try:
            system_prompt = _build_web_system_prompt(self.project_path, config, selected=selected)
            if selected is not None:
                from jjkingcode.skill.executor import execute_skill
                if selected.context == "fork":
                    self._agent_state.messages.append({"role": "user", "content": prompt})
                event_stream = execute_skill(selected, prompt, self._agent_state, config, system_prompt)
            else:
                event_stream = run(
                    prompt, self._agent_state, config, system_prompt,
                    cancel_check=self._cancel_event.is_set,
                )
            for event in event_stream:
                # A blocking provider/tool call is allowed to finish. Discard
                # its next event and close the generator once control returns.
                if self._cancel_event.is_set():
                    break

                if isinstance(event, (TextChunk, ThinkingChunk)):
                    if flushed_tool_count < len(tool_calls):
                        _flush_step_tools()
                    if isinstance(event, TextChunk):
                        step_text_chunks.append(event.text)
                        self._broadcast(ChatEvent("text_chunk", {"text": event.text}))
                    elif config.get("show_thinking", True) is not False and config.get("thinking") is not False and event.text:
                        step_thinking_chunks.append(event.text)
                        self._broadcast(ChatEvent("thinking_chunk", {"text": event.text}))

                elif isinstance(event, ToolStart):
                    if step_text_chunks:
                        _flush_step_text()
                    self._emit_tool_event(event)

                elif isinstance(event, ToolEnd):
                    self._emit_tool_event(event)

                elif isinstance(event, PermissionRequest):
                    if step_text_chunks:
                        _flush_step_text()
                    self._await_permission(event)

                elif isinstance(event, UserInputRequested):
                    self._last_turn_had_interaction = True
                    self._broadcast(ChatEvent("user_interaction", {"interaction": event.interaction}))

                elif isinstance(event, (QuotaPause, RunFailure)):
                    error = RuntimeError(event.reason)
                    self._run_failure_reason = event.reason
                    self._run_failed = True
                    break

                elif isinstance(event, TurnDone):
                    # run() may yield TurnDone between tool cycles. Publish one
                    # completion only after the entire generator has finished.
                    model_responses += 1
                    for key in ("image_tokens", "audio_tokens"):
                        count = getattr(event, key, None)
                        if type(count) is int and count > 0:
                            media_tokens[key] = media_tokens.get(key, 0) + count
                    input_tokens += event.input_tokens
                    output_tokens += event.output_tokens
                    cache_read_tokens += getattr(event, "cache_read_tokens", 0) or 0
                    cache_write_tokens += getattr(event, "cache_write_tokens", 0) or 0

        except Exception as exc:
            error = exc
            self._run_failed = True
        finally:
            if event_stream is not None:
                close = getattr(event_stream, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass
            ctx.on_nested_event = None
            ctx.on_artifact = None
            ctx.on_user_input = None
            ctx.web_input_event = None
            ctx.web_input_id = ""
            ctx.in_web_turn = False
            self._agent_state.pending_tool_ends = None

        # A stopped generator can have completed tools whose ToolEnd was never consumed.
        for call in tool_calls:
            end = pending_ends.get(call.get('tool_call_id'))
            if call.get('status') == 'running' and end is not None:
                self._emit_tool_event(end)
        trailing_text = "".join(step_text_chunks)
        cancelled = self._cancel_event.is_set()
        if not trailing_text and not flushed_text_parts and error is None and not cancelled and selected is None:
            from jjkingcode.skill.executor import final_answer
            fallback = final_answer(self._agent_state.messages[state_start:])
            if fallback:
                _flush_step_tools()
                trailing_text = fallback
                step_text_chunks.append(fallback)
                self._broadcast(ChatEvent("text_chunk", {"text": fallback}))
        if cancelled:
            self._stop_tool_cards()

            # Keep partial assistant text in the agent state so a later turn
            # can continue with the visible conversation.
            state_messages = getattr(self._agent_state, "messages", None)
            if trailing_text and isinstance(state_messages, list):
                last = state_messages[-1] if state_messages else None
                if not (isinstance(last, dict)
                        and last.get("role") == "assistant"
                        and last.get("content", "") == trailing_text):
                    state_messages.append({"role": "assistant", "content": trailing_text})
        elif error is not None:
            from jjkingcode.web.workspace import public_text
            err_text = public_text(str(error), 1000)
            streamed_text = "\n".join([*flushed_text_parts, trailing_text])
            raw_error = str(error).strip()
            already_in_reply = bool(
                (err_text and err_text in streamed_text)
                or (raw_error and raw_error in streamed_text)
            )
            if not already_in_reply:
                self._broadcast(ChatEvent("error", {"message": err_text}))

        if selected is not None and selected.context == "fork" and not cancelled:
            all_parts = [*flushed_text_parts, *([trailing_text] if trailing_text.strip() else [])]
            if all_parts:
                self._agent_state.messages.append({"role": "assistant", "content": "\n\n".join(all_parts)})

        _flush_step_tools(include_running=True)
        trailing_thinking = "".join(step_thinking_chunks)
        step_thinking_chunks.clear()
        turn_usage = (
            {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_tokens": cache_read_tokens,
                "cache_write_tokens": cache_write_tokens,
                "model_responses": model_responses,
                **media_tokens,
            }
            if (error is None and model_responses and not cancelled) else None
        )
        usage_msg_id: str | None = None
        if trailing_text.strip() or (not saved_any_assistant and error is None and not cancelled):
            self._append_msg({
                "role": "assistant",
                "content": trailing_text,
                **({"thinking": trailing_thinking} if trailing_thinking else {}),
                **({"usage": turn_usage} if turn_usage else {}),
            })
            saved_any_assistant = True
            usage_msg_id = self._view_message_id
        elif turn_usage and saved_any_assistant:
            target_db_id: int | None = None
            with self._msg_lock:
                for entry in reversed(self.messages):
                    if entry.get("role") == "assistant":
                        entry["usage"] = turn_usage
                        usage_msg_id = entry.get("_view_id")
                        raw_db_id = entry.get("db_id")
                        target_db_id = raw_db_id if isinstance(raw_db_id, int) else None
                        break
            if isinstance(target_db_id, int):
                try:
                    from jjkingcode.web import db as _db
                    _db.repo.set_message_usage(target_db_id, turn_usage)
                except Exception as exc:
                    from jjkingcode.web.logging_setup import get_logger
                    get_logger("api").warning("set_message_usage failed: %s", exc)
        compaction_seq_after = int(getattr(self._agent_state, "_compaction_seq", 0))
        if (compaction_seq_after > compaction_seq_before
                and error is None and not cancelled and self._agent_state is not None):
            self._persist_compaction_checkpoint(anchor_message_id=None, kind="auto")
        self._last_turn_text = "\n\n".join(
            part for part in [*flushed_text_parts, trailing_text] if part
        )
        self._current_text_chunks = []

        if cancelled:
            if getattr(self, "_termination_unconfirmed", False):
                self._broadcast(ChatEvent("error", {"message": "子进程停止未确认，请检查本机执行环境。"}))
            else:
                self._broadcast(ChatEvent("status", {"state": "stopped"}))
            return None
        if turn_usage is not None:
            return {
                **turn_usage,
                **({"message_id": usage_msg_id} if usage_msg_id else {}),
            }
        return None

    def _snapshot_in_memory_locked(self) -> dict:
        """Capture consistent in-memory view state without acquiring _chat_lock or DB."""
        with self._msg_lock:
            messages = []
            for index, message in enumerate(self.messages):
                item = {key: copy.deepcopy(message[key]) for key in
                        ("role", "content", "thinking", "created_at", "tool_calls", "usage") if key in message}
                item["id"] = message.get("_view_id") or (
                    self._view_message_id if self._view_answer_saved and index == self._view_answer_index
                    else (f"msg:{message['db_id']}" if isinstance(message.get("db_id"), int) else f"history:{index}")
                )
                messages.append(item)
        prev_inside = getattr(_transport_local, "inside_view", False)
        _transport_local.inside_view = True
        try:
            state_mem = self.active_run_state()
        finally:
            _transport_local.inside_view = prev_inside
        return {
            "messages": messages,
            "state_mem": state_mem,
            "tool_calls": copy.deepcopy(self._turn_tool_calls),
            "current_output": "" if self._view_answer_saved else self._view_output.value(),
            "current_thinking": "" if self._view_answer_saved else self._view_thinking.value(),
            "current_message_id": self._view_message_id,
            "truncated": self._view_output.truncated and not self._view_answer_saved,
        }

    def _enrich_snapshot(self, core: dict, *, other_active: list[dict] | None = None) -> dict:
        from jjkingcode.web import db
        from jjkingcode.web.interactions import UserInteractions
        state_mem = core["state_mem"]
        rid = state_mem["run_id"]
        metadata = db.repo.get_run_info(rid) if rid else None
        state = {
            **state_mem,
            "run_status": metadata["status"] if metadata else None,
            "run_sequence": metadata["sequence"] if metadata else 0,
            "request_key": metadata.get("request_key") if metadata else None,
            "project_other_active_sessions": (
                other_active
                if other_active is not None
                else active_project_runs(self.project_id, exclude_session_id=self.session_id)
            ),
        }
        user_interactions = UserInteractions.snapshot(self.session_id)
        active_run = ({"id": state["run_id"], "status": state["run_status"],
                       "busy": state["busy"]} if state["run_id"] else None)
        return {
            "session_id": self.session_id,
            "event_stream": state["event_stream"],
            "event_cursor": state["event_cursor"],
            "messages": core["messages"],
            "state": {"session_id": self.session_id, **state},
            "active_run": active_run,
            "pending_permission": copy.deepcopy(state["pending_permission"]),
            "tool_calls": core["tool_calls"],
            "user_interactions": user_interactions,
            "current_output": core["current_output"],
            "current_thinking": core["current_thinking"],
            "current_message_id": core["current_message_id"],
            "truncated": core["truncated"],
        }

    def get_ui_snapshot(self) -> dict:
        """Sample public UI history and live output at a single event watermark.

        Writers use the same transport lock. The lock never covers a provider,
        tool, thread join, queue wait, _chat_lock or external DB enrichment.
        """
        with self._transport_lock:
            core = self._snapshot_in_memory_locked()
        return self._enrich_snapshot(core)

    def subscribe_snapshot(self, *, after_cursor: int | None = None, event_stream: str | None = None,
                           wakeup: tuple[object, object] | None = None) -> tuple[queue.Queue, dict]:
        """No event may be published between the snapshot and registration."""
        with self._transport_lock:
            core = self._snapshot_in_memory_locked()
            head = core["state_mem"]["event_cursor"]
            cur_stream = core["state_mem"]["event_stream"]
            target_cursor = head
            if (event_stream == cur_stream and isinstance(after_cursor, int)
                    and not isinstance(after_cursor, bool) and 0 <= after_cursor <= head):
                with self._sub_lock:
                    if after_cursor == self._event_cursor:
                        target_cursor = after_cursor
                    elif self._event_buffer and self._event_buffer[0].data.get("event_cursor", self._event_cursor + 1) <= after_cursor + 1:
                        target_cursor = after_cursor
            subscription = self.subscribe(after_cursor=target_cursor, event_stream=cur_stream, wakeup=wakeup)
        try:
            return subscription, self._enrich_snapshot(core)
        except BaseException:
            self.unsubscribe(subscription)
            raise

    # ── Permission approval ────────────────────────────────────────────

    def _decide_live_permission(self, granted: bool, request_id: str | None, *,
                                run_id: str | None = None, match_run_id: bool = False,
                                continuation_token: str | None = None,
                                modified_arguments: dict | None = None,
                                decided_by: str | None = None, comment: str | None = None) -> dict | None:
        """Consume one owned live request and wake its original Agent thread."""
        from jjkingcode.core import runtime
        from jjkingcode.web import db
        with self._turn_lock:
            pending, approval, active = self._pending_permission, self._pending_approval, self._active_run
            ctx = runtime.get_session_ctx(self.session_id)
            evt = ctx.web_input_event
            if (type(granted) is not bool or not pending or not approval or not active
                    or not self._busy.is_set() or self._cancel_event.is_set()
                    or approval["outcome"] is not None or evt is None or evt.is_set()
                    or pending["request_id"] != ctx.web_input_id
                    or active["id"] != approval["run_id"] or pending["run_id"] != active["id"]
                    or time.monotonic() >= approval["deadline"]):
                return None
            if (match_run_id or run_id is not None) and active["id"] != run_id:
                return None
            if continuation_token is not None:
                if (not isinstance(continuation_token, str)
                        or not secrets.compare_digest(continuation_token.encode("utf-8"), approval["token"].encode("utf-8"))
                        or request_id is not None and request_id != pending["request_id"]):
                    return None
            elif not isinstance(request_id, str) or request_id != pending["request_id"]:
                return None
            if modified_arguments is not None and json.dumps(modified_arguments, sort_keys=True, allow_nan=False) != json.dumps(approval["arguments"], sort_keys=True, allow_nan=False):
                raise MediaError("审批不修改已绑定的工具参数；请重新发起任务以审阅新参数。",
                                 code="approval_arguments_changed", status=409)
            outcome = "allowed-once" if granted else "rejected"
            if not db.repo.update_approval_decision(approval["id"], outcome=outcome,
                    decided_by=decided_by or "local", comment=comment,
                    session_id=self.session_id, run_id=active["id"],
                    continuation_token=approval["token"]):
                return None
            approval["outcome"] = outcome
            evt.set()
            return {"id": approval["id"], "status": "decided", "outcome": outcome,
                    "session_id": self.session_id, "run_id": active["id"],
                    "request_id": pending["request_id"]}

    def approve_permission(self, granted: bool, request_id: str | None = None, *,
                           run_id: str | None = None, match_run_id: bool = False,
                           continuation_token: str | None = None) -> bool:
        return self._decide_live_permission(granted, request_id, run_id=run_id,
            match_run_id=match_run_id, continuation_token=continuation_token) is not None

    def resume_continuation(self, continuation_token: str, outcome: str = "allowed-once",
                            modified_arguments: dict | None = None,
                            decided_by: str | None = None, comment: str | None = None) -> dict | None:
        """Compatibility alias for a live decision, never an independent executor.

        An expired, cancelled, consumed or restarted request cannot be resumed.
        Execution and tool results remain inside the original native generator.
        """
        if outcome not in {"allowed-once", "rejected"}:
            raise MediaError("审批结果无效", code="invalid_approval_outcome", status=400)
        return self._decide_live_permission(outcome == "allowed-once", None,
            continuation_token=continuation_token, modified_arguments=modified_arguments,
            decided_by=decided_by, comment=comment)

    # ── Introspection ──────────────────────────────────────────────────

    @_serialized_view
    def _append_msg(self, msg: dict, *, model_content: str | None = None,
                    request_key: str | None = None, persisted: bool = False,
                    db_id: int | None = None) -> int | None:
        if "tool_calls" in msg:
            from jjkingcode.web.tool_views import public_tool_calls
            msg = {**msg, "tool_calls": public_tool_calls(msg["tool_calls"])}
        persisted_id: int | None = db_id
        # Persist to DB (best-effort; don't break streaming on DB failure)
        try:
            from jjkingcode.web import db as _db
            if not persisted:
                persisted_id = _db.repo.append_message(
                    self.session_id,
                    msg.get("role", "system"),
                    msg.get("content", "") or "",
                    msg.get("tool_calls"),
                    model_content=model_content,
                    thinking=msg.get("thinking"),
                    usage=msg.get("usage"),
                )
            # Keep in-memory title in sync with auto-titling in repo
            sess = _db.repo.get_session(self.session_id)
            if sess and sess["title"] != self.title:
                self.title = sess["title"]
        except Exception as exc:  # noqa: BLE001
            from jjkingcode.web.logging_setup import get_logger
            get_logger("api").exception("message persist failed",
                                         extra={"session_id": self.session_id,
                                                "err": str(exc)})
        with self._msg_lock:
            index = len(self.messages)
            if msg.get("role") == "user":
                self._view_user_index = len(self.messages)
                run = getattr(self, "_active_run", None)
                key = run["id"] if run else "command-" + uuid.uuid4().hex
                self._view_message_id = f"{key}:assistant"
                self._view_output.clear()
                self._view_thinking.clear()
                self._view_answer_saved = False
                self._view_answer_index = None
                public_id = f"msg:{persisted_id}" if isinstance(persisted_id, int) else f"history:{index}"
            elif msg.get("role") == "assistant" and self._view_user_index is not None:
                public_id = (f"{self.session_id}:answer:{index}" if self._view_answer_saved
                             else (self._view_message_id or f"history:{index}"))
                self._view_message_id = public_id
                self._view_output.clear()
                self._view_thinking.clear()
                self._view_answer_saved = True
                self._view_answer_index = len(self.messages)
            else:
                public_id = f"history:{index}"
            entry = {**msg, "_view_id": public_id}
            if isinstance(persisted_id, int):
                entry["db_id"] = persisted_id
            self.messages.append(entry)

        public = {key: copy.deepcopy(msg[key]) for key in
                  ("role", "content", "thinking", "created_at", "tool_calls", "usage") if key in msg}
        public["id"] = public_id
        self._broadcast(ChatEvent("message", {"message": public, "request_key": request_key}))
        return persisted_id

    def get_messages(self) -> list[dict]:
        with self._msg_lock:
            return list(self.messages)

    @_serialized_view
    def clear_messages(self) -> None:
        """Clear in-memory and persisted message history for this session."""
        with self._msg_lock:
            self.messages.clear()
        self._view_output.clear()
        self._view_thinking.clear()
        self._view_message_id = None
        self._view_user_index = None
        self._view_answer_saved = False
        self._view_answer_index = None
        self._last_turn_text = ""
        self._current_text_chunks = []
        self._turn_tool_calls = []
        with self._sub_lock:
            self._event_buffer.clear()
            self._run_first_cursor = self._event_cursor + 1
        if self._agent_state is not None:
            self._agent_state.messages.clear()
            self._agent_state.turn_count = 0
        try:
            from jjkingcode.web import db as _db
            _db.repo.clear_messages(self.session_id)
        except Exception as exc:  # noqa: BLE001
            from jjkingcode.web.logging_setup import get_logger
            get_logger("api").exception("message clear failed",
                                         extra={"session_id": self.session_id,
                                                "err": str(exc)})
        try:
            from jjkingcode.web.rollback import cleanup_session_checkpoints
            cleanup_session_checkpoints(self.session_id)
        except Exception:
            pass
        self._broadcast(ChatEvent("history_reset", {}))

    # ── Session Goal (/goal) ───────────────────────────────────────────

    @staticmethod
    def _normalize_goal(raw: object) -> dict | None:
        if not isinstance(raw, dict):
            return None
        text = str(raw.get("text") or "").strip()
        if not text:
            return None
        status = str(raw.get("status") or "active")
        if status not in {"active", "paused", "completed"}:
            status = "active"
        try:
            max_turns = max(1, min(100, int(raw.get("max_auto_turns", 5))))
        except (TypeError, ValueError):
            max_turns = 5
        try:
            used_turns = max(0, int(raw.get("auto_turns_used", 0)))
        except (TypeError, ValueError):
            used_turns = 0
        out = {
            "text": text[:2000],
            "status": status,
            "max_auto_turns": max_turns,
            "auto_turns_used": used_turns,
            "updated_at": float(raw.get("updated_at") or time.time()),
        }
        if raw.get("pause_reason"):
            out["pause_reason"] = str(raw["pause_reason"])[:120]
        return out

    def _persist_goal(self, goal: dict | None) -> dict | None:
        from jjkingcode.web import db as _db
        normalized = self._normalize_goal(goal) if goal is not None else None
        with self._turn_lock:
            if normalized is None:
                self.config.pop("session_goal", None)
            else:
                self.config["session_goal"] = normalized
            try:
                _db.repo.save_settings(self.session_id, safe_session_config(self.config), {})
            except Exception as exc:  # noqa: BLE001
                from jjkingcode.web.logging_setup import get_logger
                get_logger("api").warning("save session_goal failed: %s", exc)
        return normalized

    def get_goal(self) -> dict | None:
        return self._normalize_goal(self.config.get("session_goal"))

    def set_goal(self, text: str, *, max_auto_turns: int = 5) -> dict:
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("目标内容不能为空")
        if not isinstance(max_auto_turns, int) or isinstance(max_auto_turns, bool) or not 1 <= max_auto_turns <= 20:
            raise ValueError("自动推进轮次上限须在 1 到 20 之间")
        goal = self._persist_goal({
            "text": cleaned[:2000],
            "status": "active",
            "max_auto_turns": max_auto_turns,
            "auto_turns_used": 0,
            "updated_at": time.time(),
        })
        assert goal is not None
        return goal

    def update_goal_status(self, action: str, *, extra_turns: int = 5) -> dict | None:
        current = self.get_goal()
        if current is None:
            return None
        updated = dict(current)
        updated["updated_at"] = time.time()
        if action == "pause":
            updated["status"] = "paused"
            updated["pause_reason"] = "user_paused"
        elif action == "resume":
            updated["status"] = "active"
            updated.pop("pause_reason", None)
        elif action == "complete":
            updated["status"] = "completed"
            updated.pop("pause_reason", None)
        elif action == "continue":
            bonus = max(1, min(20, int(extra_turns)))
            updated["status"] = "active"
            updated["max_auto_turns"] = min(100, updated["auto_turns_used"] + bonus)
            updated.pop("pause_reason", None)
        else:
            raise ValueError("不支持的目标状态操作")
        return self._persist_goal(updated)

    def clear_goal(self) -> None:
        self._persist_goal(None)

    def _maybe_continue_goal(self, *, last_text: str, had_interaction: bool) -> None:
        goal = self.get_goal()
        if not goal or goal.get("status") != "active":
            return
        if self.config.get("permission_mode") == "plan":
            return
        if "[GOAL_COMPLETED]" in (last_text or ""):
            self._persist_goal({**goal, "status": "completed", "updated_at": time.time()})
            return
        if had_interaction:
            return
        used = int(goal.get("auto_turns_used") or 0)
        limit = int(goal.get("max_auto_turns") or 5)
        if used >= limit:
            self._persist_goal({
                **goal,
                "status": "paused",
                "pause_reason": "budget_reached",
                "updated_at": time.time(),
            })
            return
        next_used = used + 1
        self._persist_goal({**goal, "auto_turns_used": next_used, "updated_at": time.time()})
        self.submit_prompt(
            f"[目标自动推进 {next_used}/{limit}] 继续推进当前会话目标，核查剩余未完成项并验证结果；"
            "全部完成且验证通过后在回复末尾输出 `[GOAL_COMPLETED]`。"
        )

    # ── Ephemeral Side Question (/btw) ─────────────────────────────────

    def ask_btw(self, question: str) -> dict:
        """Answer a side question using a read-only snapshot of recent messages without mutating history."""
        from jjkingcode.core import providers
        q = (question or "").strip()
        if not q:
            raise ValueError("侧问内容不能为空")
        if len(q) > 8000:
            raise ValueError("侧问内容过长（最多 8000 字符）")
        with self._msg_lock:
            recent = copy.deepcopy(self.messages[-12:])
        cfg = {
            **{k: v for k, v in self.config.items() if not str(k).startswith("_")},
            "_command_surface": "web",
            "thinking": False,
            "reasoning_effort": "off",
            "max_tokens": min(int(self.config.get("max_tokens") or 4096), 4096),
            "max_model_requests_per_run": 2,
        }
        model = str(cfg.get("model") or "").strip()
        if not model:
            raise ValueError("当前会话尚未配置对话模型")
        transcript_lines: list[str] = []
        for entry in recent:
            role = entry.get("role")
            content = str(entry.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                transcript_lines.append(f"{role}: {content[:1500]}")
        context_snippet = "\n\n".join(transcript_lines[-10:])
        system = (
            "You are answering a brief side question (/btw) in the JjKingCode Web workbench.\n"
            "Answer directly, concisely, and accurately using the provided read-only conversation context.\n"
            "You have NO tools in /btw mode; do not claim to have edited files or executed commands.\n"
            + (f"\n## Recent conversation snapshot\n{context_snippet}\n" if context_snippet else "")
        )
        chunks: list[str] = []
        input_tokens = 0
        output_tokens = 0
        for event in providers.stream(
            model=model,
            system=system,
            messages=[{"role": "user", "content": q}],
            tool_schemas=[],
            config=cfg,
        ):
            if isinstance(event, providers.TextChunk):
                chunks.append(event.text)
            elif isinstance(event, providers.AssistantTurn):
                input_tokens = int(getattr(event, "in_tokens", getattr(event, "input_tokens", 0)) or 0)
                output_tokens = int(getattr(event, "out_tokens", getattr(event, "output_tokens", 0)) or 0)
                if not chunks and getattr(event, "text", ""):
                    chunks.append(event.text)
        return {
            "question": q,
            "answer": "".join(chunks).strip(),
            "model": model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }

    def compact_context(self, focus: str = "") -> dict:
        """Manually compact conversation context and persist the checkpoint."""
        from jjkingcode.core.compaction import manual_compact
        from jjkingcode.web.command_handlers import build_context_summary
        if not self.is_idle():
            raise MediaError("任务运行中，请等待结束后再压缩上下文", status=409)
        before = build_context_summary(self._agent_state, self.config)
        compaction_seq_before = int(getattr(self._agent_state, "_compaction_seq", 0))
        success, message = manual_compact(self._agent_state, self.config, focus=(focus or "").strip())
        if message == "Not enough messages to compact.":
            message = "当前对话消息较少，暂无需压缩。"
        compaction_seq_after = int(getattr(self._agent_state, "_compaction_seq", 0))
        if compaction_seq_after > compaction_seq_before:
            self._persist_compaction_checkpoint(anchor_message_id=None, kind="manual", focus=(focus or "").strip())
        after = build_context_summary(self._agent_state, self.config)
        return {
            "ok": bool(success),
            "message": message,
            "before_tokens": before["prompt_tokens"],
            "after_tokens": after["prompt_tokens"],
            "context": after,
        }

    @_serialized_view
    def _reload_after_rollback(self) -> None:
        from jjkingcode.web import db as _db
        self._view_output.clear()
        self._view_thinking.clear()
        self._view_message_id = None
        self._view_user_index = None
        self._view_answer_saved = False
        self._view_answer_index = None
        self._last_turn_text = ""
        self._current_text_chunks = []
        self._turn_tool_calls = []
        recent = _db.repo.list_runs(self.session_id, limit=1)
        self._last_run_id = recent[0]["id"] if recent else None
        self._hydrate_runtime_from_db()

    @_serialized_view
    def _broadcast_rollback_snapshot(self, *, other_active: list[dict] | None = None) -> None:
        core = self._snapshot_in_memory_locked()
        enriched = self._enrich_snapshot(core, other_active=other_active)
        enriched["acknowledged_keys"] = []
        with self._sub_lock:
            next_cursor = getattr(self, "_event_cursor", 0) + 1
            self._event_cursor = next_cursor
            enriched["event_cursor"] = next_cursor
            enriched["event_stream"] = self._event_stream
            enriched["session_id"] = self.session_id
            enriched["state"]["event_cursor"] = next_cursor
            enriched["state"]["event_stream"] = self._event_stream
            enriched["state"]["session_id"] = self.session_id
            payload = {
                **enriched,
                "run_id": enriched["state"].get("run_id"),
                "run_sequence": enriched["state"].get("run_sequence"),
            }
            evt = ChatEvent("ui_snapshot", payload)
            self._event_buffer.clear()
            self._event_buffer.append(evt)
            self._run_first_cursor = next_cursor + 1
            self._notify_subscribers_locked(evt)

    def preview_rollback(self, message_id: int) -> dict:
        from jjkingcode.web.rollback import preview_rollback
        return preview_rollback(self, message_id)

    def rollback_to_message(
        self,
        message_id: int,
        *,
        revert_files: bool = True,
        revert_agri: bool = True,
        force_file_conflicts: bool = False,
    ) -> dict:
        from jjkingcode.web.rollback import execute_rollback
        return execute_rollback(
            self,
            message_id=message_id,
            revert_files=revert_files,
            revert_agri=revert_agri,
            force_file_conflicts=force_file_conflicts,
        )

    def get_safe_config(self) -> dict:
        result = safe_session_config(self.config)
        # Show which providers have API keys configured in Web storage (without revealing them)
        user_creds = {}
        try:
            from jjkingcode.web import db as _db
            user_creds = _db.repo.get_credentials()
        except Exception:
            pass
        result["api_keys_configured"] = {
            provider: bool(self.config.get(cfg_key) or user_creds.get(provider, ""))
            for provider, cfg_key in _API_KEY_CONFIG_MAP.items()
        }
        from jjkingcode.core.providers import DEFAULT_OLLAMA_BASE_URL
        result.setdefault("custom_base_url", "")
        result.setdefault("ollama_base_url", DEFAULT_OLLAMA_BASE_URL)
        result.setdefault("max_model_requests_per_run", 50)
        try:
            from jjkingcode.core.providers import PROVIDERS, bare_model, detect_provider, provider_endpoint
            from jjkingcode.tools.file import vision_readiness
            vr = vision_readiness(self.config)
            decl = self.config.get("custom_vision_declaration")
            m = self.config.get("model") or ""
            prov = detect_provider(m) if isinstance(m, str) and m else ""
            bare = bare_model(m) if isinstance(m, str) and m else ""
            ep = provider_endpoint(prov, self.config).rstrip("/") if prov in PROVIDERS else ""
            decl_active = bool(
                isinstance(decl, dict)
                and prov in {"custom", "lmstudio"}
                and decl.get("provider") == prov
                and isinstance(decl.get("endpoint"), str)
                and decl["endpoint"].rstrip("/") == ep
                and decl.get("model") == bare
            )
            result["vision_status"] = {
                "native": vr["native"],
                "fallback_model": vr["fallback_model"],
                "available": vr["available"],
                "ocr_available": vr["ocr_available"],
                "custom_image_input": bool(decl_active and decl.get("image_input") is True),
                "custom_with_tools": bool(decl_active and decl.get("with_tools") is True),
                "custom_declaration_active": decl_active,
            }
            from jjkingcode.core.audio_capabilities import audio_capability
            ac = audio_capability(self.config)
            result["audio_status"] = {
                "supported": ac.supported,
                "source": ac.source,
                "detail": ac.detail,
            }
        except Exception:
            pass
        result.setdefault("show_thinking", True)
        try:
            from jjkingcode.core.thinking_capabilities import thinking_capability_payload
            result["thinking_capability"] = thinking_capability_payload(
                self.config,
                allow_local_probe=True,
            )
        except Exception:
            pass
        return result

    def update_config(self, updates: dict) -> dict:
        if not isinstance(updates, dict):
            raise ValueError("Config update must be an object.")
        updates = dict(updates)
        if 'image_vision_model' in updates:
            from jjkingcode.core.image_capabilities import image_input_support, is_explicit_image_model
            from jjkingcode.core.providers import detect_provider, get_api_key
            value = updates['image_vision_model']
            if value != '':
                if not is_explicit_image_model(value):
                    raise ValueError('识图模型须使用供应商/完整模型 ID，留空可清除。')
                prov = detect_provider(value)
                candidate_cfg = {**self.config, **updates}
                if prov == 'custom' and not str(candidate_cfg.get('custom_base_url') or '').strip():
                    raise ValueError('请先配置自定义模型接口地址，再设为备用识图模型。')
                if prov not in {'ollama', 'lmstudio', 'custom'}:
                    has_key = bool(get_api_key(prov, candidate_cfg))
                    if not has_key:
                        try:
                            from jjkingcode.web import db as _db
                            has_key = bool(_db.repo.get_credentials().get(prov))
                        except Exception:
                            pass
                    if not has_key:
                        raise ValueError(f'请先配置 {prov} 的 API Key，再设为备用识图模型。')
                if image_input_support({**candidate_cfg, 'model': value}) is False:
                    raise ValueError('该模型不支持图片输入，请选择支持识图的模型。')
        if 'model' in updates:
            from jjkingcode.core.providers import PROVIDERS, detect_provider, bare_model
            value = updates['model']
            if not isinstance(value, str) or len(value) > 512 or any(ord(c) < 32 for c in value):
                raise ValueError('请输入有效的完整模型 ID；网关模型须带正确供应商前缀。')
            if value != "":
                if not value.strip() or detect_provider(value) not in PROVIDERS or not bare_model(value):
                    raise ValueError('请输入有效的完整模型 ID；网关模型须带正确供应商前缀。')
        from jjkingcode.voice.asr_backends import SPEECH_SETTING, validate_updates as validate_speech_updates
        validate_speech_updates(updates)
        if "dashscope_api_key" in updates and not isinstance(updates["dashscope_api_key"], str):
            raise ValueError("DashScope API Key must be text.")
        for url_key in ("custom_base_url", "ollama_base_url"):
            if url_key in updates:
                raw_url = updates[url_key]
                if not isinstance(raw_url, str):
                    raise ValueError("接口地址必须为文本。")
                cleaned_url = raw_url.strip()
                if cleaned_url:
                    if (
                        not cleaned_url.startswith(("http://", "https://"))
                        or len(cleaned_url) > 2048
                        or any(ch.isspace() or ord(ch) < 32 for ch in cleaned_url)
                    ):
                        raise ValueError("接口地址必须以 http:// 或 https:// 开头，且长度不超过 2048 字符，不能包含空白或控制字符。")
                updates[url_key] = cleaned_url
        for bkey in ("custom_image_input", "speech_send_custom_keyterms_to_cloud", "thinking", "show_thinking"):
            if bkey in updates and not isinstance(updates[bkey], bool):
                raise ValueError(f"{bkey} 必须为布尔值（true/false）。")
        if "speech_keyterm_packs" in updates:
            from jjkingcode.voice.keyterms import KEYTERM_PACKS
            raw_packs = updates["speech_keyterm_packs"]
            if not isinstance(raw_packs, list) or any(not isinstance(p, str) or p not in KEYTERM_PACKS for p in raw_packs):
                raise ValueError("speech_keyterm_packs must be a list of valid pack IDs")
            updates["speech_keyterm_packs"] = list(dict.fromkeys(raw_packs))
        if "speech_custom_keyterms" in updates:
            from jjkingcode.voice.keyterms import sanitize_keyterms
            raw_terms = updates["speech_custom_keyterms"]
            if not isinstance(raw_terms, (list, str)):
                raise ValueError("speech_custom_keyterms must be a list of terms")
            updates["speech_custom_keyterms"] = sanitize_keyterms(raw_terms, max_terms=200)
        if "speech_reuse_llm_keys" in updates:
            from jjkingcode.voice.asr_backends import BACKENDS
            raw_reuse = updates["speech_reuse_llm_keys"]
            if not isinstance(raw_reuse, list) or any(
                not isinstance(bid, str) or bid not in BACKENDS or BACKENDS[bid].reuse_llm_provider is None
                for bid in raw_reuse
            ):
                raise ValueError("speech_reuse_llm_keys must list speech engines supporting LLM key reuse")
            updates["speech_reuse_llm_keys"] = list(dict.fromkeys(raw_reuse))
        if "speech_cloud_consent_target" in updates:
            target_val = updates["speech_cloud_consent_target"]
            if (
                not isinstance(target_val, str)
                or len(target_val) > 256
                or any(c in target_val for c in ("\n", "\r", "\x00"))
            ):
                raise ValueError("speech_cloud_consent_target must be a bounded single-line string")
        if "custom_vision_declaration" in updates:
            from jjkingcode.core.image_capabilities import normalize_custom_vision_declaration
            norm_decl = normalize_custom_vision_declaration(updates["custom_vision_declaration"])
            updates["custom_vision_declaration"] = norm_decl
        if "custom_audio_declaration" in updates:
            from jjkingcode.core.audio_capabilities import normalize_custom_audio_declaration
            raw_audio_decl = updates["custom_audio_declaration"]
            if raw_audio_decl is not None:
                norm_audio_decl = normalize_custom_audio_declaration(raw_audio_decl)
                if norm_audio_decl is None:
                    raise ValueError("custom_audio_declaration must be unknown, supported, or unsupported")
                updates["custom_audio_declaration"] = norm_audio_decl
        if "permission_mode" in updates:
            from jjkingcode.tools.permissions import normalize_permission_mode
            normalize_permission_mode(updates["permission_mode"])
        if "reasoning_effort" in updates:
            from jjkingcode.core.thinking_capabilities import VALID_EFFORT_INPUTS
            eff_raw = updates["reasoning_effort"]
            if eff_raw is not None and (not isinstance(eff_raw, str) or eff_raw not in VALID_EFFORT_INPUTS):
                raise ValueError("reasoning_effort must be one of off, on, minimal, low, medium, high, xhigh, max")
        for key in ("max_tokens", "thinking_budget"):
            if key in updates:
                value = updates[key]
                minimum = 1 if key == "max_tokens" else 0
                if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= 1_000_000:
                    raise ValueError(f"{key} 必须为 {minimum}–1,000,000 之间的整数。")
        from jjkingcode.core.quota import validate_runtime_limits
        for key in _SECRET_KEYS & updates.keys():
            value = updates[key]
            if not isinstance(value, str) or len(value) > 8192 or any(c in value for c in ('\n', '\r', '\x00')):
                raise ValueError('API Key 必须是有界的单行文本')
        _effort_budgets = {"low": 4096, "medium": 10000, "high": 24576}
        with self._turn_lock:
            candidate = {**self.config}
            secret_updates = {}
            for k, v in updates.items():
                if k not in _WRITABLE_CONFIG_KEYS:
                    continue
                candidate[k] = v
                if k in _SECRET_KEYS:
                    secret_updates[_CONFIG_KEY_TO_PROVIDER[k]] = v
            validate_runtime_limits(candidate)
            if "reasoning_effort" in updates:
                eff = updates["reasoning_effort"]
                if eff == "off":
                    candidate["reasoning_effort"] = "off"
                    candidate["thinking"] = False
                elif eff:
                    candidate["reasoning_effort"] = eff
                    candidate["thinking"] = True
                    if "thinking_budget" not in updates and eff in _effort_budgets:
                        candidate["thinking_budget"] = _effort_budgets[eff]
                else:
                    candidate["reasoning_effort"] = ""
            elif "thinking" in updates:
                if updates["thinking"] is False:
                    candidate["reasoning_effort"] = "off"
                elif updates["thinking"] is True and candidate.get("reasoning_effort") == "off":
                    candidate["reasoning_effort"] = "medium"
            if SPEECH_SETTING in updates:
                candidate.pop("speech_live_backend", None)
                candidate.pop("speech_recording_backend", None)
            cleared_providers = {prov for prov, val in secret_updates.items() if not val}
            model_auto_changed = False
            if cleared_providers and "model" not in updates:
                cur_model = str(candidate.get("model") or "").strip()
                if cur_model:
                    from jjkingcode.core.providers import PROVIDERS, detect_provider, get_api_key
                    cur_prov = detect_provider(cur_model)
                    if cur_prov in cleared_providers and not get_api_key(cur_prov, candidate):
                        existing_user_creds: dict[str, str] = {}
                        try:
                            from jjkingcode.web import db as _db
                            existing_user_creds = _db.repo.get_credentials()
                        except Exception:
                            existing_user_creds = {}
                        fallback_model = ""
                        for p, cfg_k in _API_KEY_CONFIG_MAP.items():
                            if p in cleared_providers or p not in PROVIDERS:
                                continue
                            p_models = PROVIDERS[p].get("models") or []
                            if p_models and (candidate.get(cfg_k) or existing_user_creds.get(p)):
                                mid = p_models[0]
                                fallback_model = mid if mid.startswith(f"{p}/") else f"{p}/{mid}"
                                break
                        candidate["model"] = fallback_model
                        model_auto_changed = True
            try:
                from jjkingcode.web import db as _db
                _db.repo.save_settings(self.session_id,
                    safe_session_config(candidate), secret_updates)
            except Exception:
                raise ValueError('设置未能保存；本次变更未应用，请重试。') from None
            self.config = candidate
        if "model" in updates or model_auto_changed:
            try:
                from jjkingcode.web import db as _db
                set_pref = getattr(_db.repo, "set_preference", None)
                del_pref = getattr(_db.repo, "delete_preference", None)
                next_model = str(candidate.get("model") or "").strip()
                if next_model and callable(set_pref):
                    set_pref("default_model", next_model)
                elif not next_model and callable(del_pref):
                    del_pref("default_model")
            except Exception:
                pass
        if updates.keys() & _SPEECH_CONFIG_KEYS:
            _save_speech_defaults(updates, candidate)
        if secret_updates:
            if cleared_providers:
                try:
                    from jjkingcode.web import db as _db
                    from jjkingcode.core.providers import detect_provider
                    get_pref = getattr(_db.repo, "get_preference", None)
                    del_pref = getattr(_db.repo, "delete_preference", None)
                    saved_default = get_pref("default_model") if callable(get_pref) else None
                    if saved_default and detect_provider(saved_default) in cleared_providers and callable(del_pref):
                        del_pref("default_model")
                except Exception:
                    pass
                try:
                    from jjkingcode.voice.asr_backends import BACKENDS
                    saved_speech = _load_speech_defaults()
                    saved_bid = saved_speech.get("speech_backend")
                    if (
                        isinstance(saved_bid, str)
                        and saved_bid in BACKENDS
                        and BACKENDS[saved_bid].cloud
                        and not BACKENDS[saved_bid].public(candidate).get("configured")
                    ):
                        clear_speech_default_for_backend(saved_bid, candidate)
                except Exception:
                    pass
            from jjkingcode.core.gateway_models import invalidate
            invalidate()
            # Existing accepted runs keep their frozen config; future runs in
            # other loaded sessions use the new credential revision.
            with _chat_lock:
                siblings = [s for s in _chat_sessions.values() if s is not self]
            for sibling in siblings:
                with sibling._turn_lock:
                    for provider, value in secret_updates.items():
                        sibling.config[_API_KEY_CONFIG_MAP[provider]] = value
                    if cleared_providers:
                        from jjkingcode.core.providers import detect_provider
                        sib_model = str(sibling.config.get("model") or "").strip()
                        if sib_model and detect_provider(sib_model) in cleared_providers:
                            sibling.config["model"] = candidate.get("model", "")
                            try:
                                from jjkingcode.web import db as _db
                                _db.repo.save_settings(
                                    sibling.session_id,
                                    safe_session_config(sibling.config),
                                    {},
                                )
                            except Exception:
                                pass
        return self.get_safe_config()

    def is_idle(self) -> bool:
        return not self._busy.is_set()

    def is_stale(self) -> bool:
        return (time.monotonic() - self.last_active) > _IDLE_TIMEOUT

    # ── Cleanup ────────────────────────────────────────────────────────

    def cleanup(self):
        from jjkingcode.core import runtime
        ctx = runtime.get_session_ctx(self.session_id)
        pending = ctx.web_input_event
        if pending is not None:
            pending.set()
        runtime.release_session_ctx(self.session_id)


# ── Session registry ───────────────────────────────────────────────────────

_chat_sessions: dict[str, ChatSession] = {}
_chat_lock = threading.Lock()


def shutdown_runtime(timeout: float = 15.0) -> None:
    """Stop loaded conversations without exposing registry locks to the host."""
    from jjkingcode.web.logging_setup import get_logger
    with _chat_lock:
        chats = list(_chat_sessions.values())
    for session in chats:
        session.request_stop()
    deadline = time.monotonic() + timeout
    for session in chats:
        thread = getattr(session, '_agent_thread', None)
        if thread and thread.is_alive():
            thread.join(timeout=max(0, deadline - time.monotonic()))
        if session.is_idle():
            session.cleanup()
        else:
            # Recovery marks interrupted runs; it must never replay effects.
            get_logger('api').warning('runtime stop not confirmed', extra={'session_id': session.session_id})


def create_chat_session(base_config: dict, *, project_id: Optional[str] = None) -> ChatSession:
    session = ChatSession(base_config, project_id=project_id)
    with _chat_lock:
        _chat_sessions[session.session_id] = session
    return session


def active_project_runs(project_id: str, *, exclude_session_id: str | None = None) -> list[dict]:
    """Return active running sessions inside project_id (3B-2 concurrency visibility)."""
    with _chat_lock:
        active = []
        for sid, s in _chat_sessions.items():
            if s.project_id != project_id or sid == exclude_session_id or s._closing:
                continue
            if not s.is_idle():
                run = getattr(s, "_active_run", None)
                active.append({
                    "session_id": sid,
                    "title": s.title,
                    "run_id": run["id"] if run else s._last_run_id,
                })
        return active


def remove_project_sessions(project_id: str) -> None:
    """Clean up idle in-memory session instances when a project is removed from DB."""
    with _chat_lock:
        targets = [sid for sid, s in _chat_sessions.items() if s.project_id == project_id]
        for sid in targets:
            s = _chat_sessions[sid]
            with s._turn_lock:
                if s.is_idle():
                    s._closing = True
                    _chat_sessions.pop(sid, None)
                    s.cleanup()


def get_chat_session(sid: str,
                    base_config: Optional[dict] = None) -> Optional[ChatSession]:
    """Return a live ChatSession, hydrating from DB if necessary.

    If the session isn't in the in-memory cache but exists in the DB, it's
    lazily rehydrated so restarts don't lose state. Pass `base_config=None` to
    skip hydration and only look in memory.
    """
    with _chat_lock:
        sess = _chat_sessions.get(sid)
        if sess:
            if base_config:
                for key in _SECRET_KEYS:
                    if key in base_config and not sess.config.get(key):
                        sess.config[key] = base_config[key]
            return sess
        if base_config is None:
            return None
        try:
            from jjkingcode.web import db as _db
            row = _db.repo.get_session(sid)
        except Exception:
            return None
        if row is None:
            return None
        # Hydration and deletion share the registry lock: a stale DB read must
        # never recreate a conversation which another request just deleted.
        session = ChatSession(base_config, session_id=sid)
        _chat_sessions[sid] = session
        return session


def list_chat_sessions(*, project_id: Optional[str] = None) -> list[dict]:
    """List sessions for a project (or all projects if project_id is None)."""
    try:
        from jjkingcode.web import db as _db
        rows = _db.repo.list_sessions(project_id=project_id)
    except Exception as exc:  # noqa: BLE001
        from jjkingcode.web.logging_setup import get_logger
        get_logger("api").exception("list_sessions failed",
                                     extra={"err": str(exc)})
        rows = []
    busy_ids = set()
    with _chat_lock:
        for sid, s in _chat_sessions.items():
            if s._busy.is_set():
                busy_ids.add(sid)
    return [{**r, "busy": r["id"] in busy_ids} for r in rows]


def _remove_session_trace(sid: str) -> None:
    """Remove only the owned managed trace, never a legacy host-path fallback."""
    import stat
    from jjkingcode.web.workspace import Workspace
    try:
        _, directory = Workspace()._directory(("traces", sid))
    except FileNotFoundError:
        return
    try:
        try:
            descriptor = os.open("events.trace.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                raise OSError("unsafe trace file")
            header = json.loads(os.read(descriptor, 8192).split(b"\n", 1)[0])
            if not isinstance(header, dict) or header.get("type") != "session" or header.get("id") != sid:
                raise OSError("trace identity mismatch")
            os.unlink("events.trace.jsonl", dir_fd=directory)
        finally:
            os.close(descriptor)
    finally:
        os.close(directory)


def remove_chat_session(sid: str) -> bool:
    """Delete an idle conversation, never detach an active worker."""
    from contextlib import nullcontext
    from jjkingcode.web import db as _db
    with _chat_lock:
        session = _chat_sessions.get(sid)
        with (session._turn_lock if session else nullcontext()):
            if session is not None:
                if not session.is_idle():
                    raise MediaError("任务仍在运行或等待审批，请先停止并等待结束后再删除会话", code="session_busy", status=409)
                session._closing = True
            try:
                deleted = _db.repo.delete_session(sid)
            except Exception as exc:
                from jjkingcode.web.logging_setup import get_logger
                get_logger("api").exception("delete_session failed", extra={
                    "session_id": sid, "err": str(exc)})
                deleted = False
            if deleted:
                _chat_sessions.pop(sid, None)
                try:
                    _remove_session_trace(sid)
                except (OSError, ValueError, MediaError):
                    from jjkingcode.web.logging_setup import get_logger
                    get_logger("api").warning("owned session trace cleanup unavailable")
                try:
                    from jjkingcode.web.uploads import UploadService
                    UploadService().reclaim_session_assets([sid])
                except (OSError, ValueError, MediaError):
                    from jjkingcode.web.logging_setup import get_logger
                    get_logger("api").warning("owned session data-asset cleanup unavailable")
                try:
                    from jjkingcode.web.rollback import cleanup_session_checkpoints
                    cleanup_session_checkpoints(sid)
                except Exception:
                    pass
                if session:
                    session.cleanup()
            elif session:
                session._closing = False
            return deleted


def list_folders(*, project_id: Optional[str] = None) -> list[dict]:
    from jjkingcode.web import db as _db
    return _db.repo.list_folders(project_id=project_id)


def create_folder(name: str = "", *, project_id: Optional[str] = None) -> Optional[dict]:
    from jjkingcode.web import db as _db
    return _db.repo.create_folder(name, project_id=project_id)


def rename_folder(folder_id: int, name: str) -> bool:
    from jjkingcode.web import db as _db
    return _db.repo.rename_folder(folder_id, name)


def remove_folder(folder_id: int) -> bool:
    from jjkingcode.web import db as _db
    return _db.repo.delete_folder(folder_id)


def move_session_to_folder(sid: str, folder_id: Optional[int]) -> bool:
    from jjkingcode.web import db as _db
    return _db.repo.move_session_to_folder(sid, folder_id)


def batch_remove_chat_sessions(sids: list) -> dict:
    """Delete multiple sessions. Returns counts."""
    deleted = 0
    failed: list[str] = []
    for sid in sids:
        try:
            if remove_chat_session(sid):
                deleted += 1
            else:
                failed.append(sid)
        except Exception:  # noqa: BLE001
            failed.append(sid)
    return {"deleted": deleted, "failed": failed, "requested": len(sids)}


def batch_export_chat_sessions_markdown(sids: list) -> Optional[str]:
    """Combine multiple sessions into a single markdown document. Returns
    None when no requested session exists."""
    parts: list[str] = []
    rendered = 0
    for sid in sids:
        md = export_chat_session_markdown(sid)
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
        f"- Exported: {_dt.datetime.now():%Y-%m-%d %H:%M}\n\n---\n\n"
    )
    return header + "".join(parts)


def rename_chat_session(sid: str, title: str) -> bool:
    try:
        from jjkingcode.web import db as _db
        ok = _db.repo.rename_session(sid, title)
    except Exception:  # noqa: BLE001
        return False
    if ok:
        with _chat_lock:
            s = _chat_sessions.get(sid)
            if s:
                s.title = title.strip()[:200] or "Untitled"
    return ok


def export_chat_session_markdown(sid: str) -> Optional[str]:
    """Render a session's messages as Markdown. Returns None if not found."""
    try:
        from jjkingcode.web import db as _db
        meta = _db.repo.get_session(sid)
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
        if m.get("tool_calls"):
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
        content = m.get("content", "")
        if content:
            lines.append(content)
            lines.append("")
        elif not m.get("tool_calls"):
            lines.append("_(no content)_")
            lines.append("")
    return "\n".join(lines)


def export_chat_session_zip(sid: str) -> Optional[bytes]:
    """Pack session Markdown, sanitized metadata, runs summary, and plan into a ZIP archive."""
    import io
    import json as _json
    import zipfile
    markdown = export_chat_session_markdown(sid)
    if markdown is None:
        return None
    from jjkingcode.web import db as _db
    meta = _db.repo.get_session(sid)
    if not meta:
        return None
    msgs = _db.repo.get_messages(sid)
    runs = _db.repo.list_runs(sid, limit=100, offset=0)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("conversation.md", markdown.encode("utf-8"))
        zf.writestr(
            "session.json",
            _json.dumps(
                {
                    "id": meta["id"],
                    "title": meta["title"],
                    "project_id": meta.get("project_id"),
                    "created_at": meta.get("created_at"),
                    "config": safe_session_config(meta.get("config") or {}),
                    "message_count": len(msgs),
                    "messages": msgs,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"),
        )
        zf.writestr("runs.json", _json.dumps(runs, ensure_ascii=False, indent=2).encode("utf-8"))
        project_id = meta.get("project_id")
        project = _db.repo.get_project(project_id) if project_id else None
        if project and project.get("root_path"):
            from jjkingcode.common.plan import get_plan_path
            plan_path = get_plan_path({"_session_id": sid, "_worktree_cwd": project["root_path"]})
            try:
                if plan_path.is_file() and not plan_path.is_symlink():
                    zf.writestr("plan.md", plan_path.read_bytes()[:512 * 1024])
            except OSError:
                pass
    return buf.getvalue()


def get_available_models() -> list[dict]:
    """Return all providers and their models for the UI model picker."""
    try:
        from jjkingcode.core.providers import PROVIDERS
    except ImportError:
        return []
    user_creds = {}
    from jjkingcode.web import db as _db
    if _db._engine is not None:
        try:
            user_creds = _db.repo.get_credentials()
        except Exception:
            raise MediaError('无法读取供应商凭据配置状态', code='credential_store_unavailable', status=503) from None
    from jjkingcode.core.image_capabilities import image_input_support
    result = []
    for name, info in PROVIDERS.items():
        configured = bool(user_creds.get(name, ""))
        models_list = list(info.get("models", []))
        vision_models = [
            mid for mid in models_list
            if image_input_support({"model": mid if mid.startswith(f"{name}/") else f"{name}/{mid}"}) is True
        ]
        result.append({
            "provider": name,
            "models": models_list,
            "vision_models": vision_models,
            "context_limit": info.get("context_limit", 128000),
            "catalogue_source": "static_candidates",
            "capabilities_verified": False,
            "context_limit_source": "conservative_default" if name in ('requesty', 'runcrate') else "bundled_estimate",
            "needs_api_key": info.get("api_key_env") is not None,
            "has_api_key": configured,
            "configured_in_app": configured,
        })
    return result


def reap_stale_chat_sessions():
    """Expire idle runtime instances, never the user's persistent conversation.

    Registry ownership and the idle recheck share the same lock order as
    deletion. Release the old RuntimeContext before another request can hydrate
    the same session ID into a fresh instance.
    """
    with _chat_lock:
        for sid, session in list(_chat_sessions.items()):
            with session._turn_lock:
                if not session.is_stale() or not session.is_idle():
                    continue
                session._closing = True
                try:
                    session.cleanup()
                finally:
                    _chat_sessions.pop(sid, None)
