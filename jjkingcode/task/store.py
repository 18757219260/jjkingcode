"""Thread-safe task store: in-memory dict persisted to .jjkingcode/tasks.json or per-session files."""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .types import Task, TaskStatus, VALID_STATUSES

_lock = threading.RLock()

# Tasks are stored in memory and persisted to disk.
# To support workspace switching (/cwd or _worktree_cwd) and multi-session isolation
# (web chat sessions, concurrent users), stores are keyed by resolved JSON file path.
_stores: dict[str, dict[str, Task]] = {}
_tasks: dict[str, Task] = {}  # Backward-compatible alias for default store


# ── Context and persistence helpers ───────────────────────────────────────────

def _resolve_context(
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[Path, str, str | None]:
    eff_cwd = cwd
    eff_sid = session_id
    eff_uid = user_id
    if config:
        if eff_cwd is None:
            eff_cwd = config.get("_worktree_cwd")
        if eff_sid is None:
            eff_sid = config.get("_session_id")
        if eff_uid is None:
            eff_uid = (
                config.get("_authenticated_user_id")
                or config.get("user_id")
                or config.get("openid")
            )

    base = Path(eff_cwd).resolve() if eff_cwd else Path.cwd().resolve()
    sid_str = str(eff_sid).strip() if eff_sid is not None else "default"
    uid_str = str(eff_uid).strip() if eff_uid is not None else None
    return base, sid_str, uid_str


def _tasks_file(
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> Path:
    base, sid, uid = _resolve_context(cwd=cwd, session_id=session_id, user_id=user_id, config=config)

    if sid and sid != "default":
        safe_sid = re.sub(r"[^a-zA-Z0-9_\-.]", "_", sid)
        if uid:
            safe_uid = re.sub(r"[^a-zA-Z0-9_\-.]", "_", uid)
            return base / ".jjkingcode" / "tasks" / safe_uid / f"{safe_sid}.json"
        return base / ".jjkingcode" / "tasks" / f"{safe_sid}.json"

    return base / ".jjkingcode" / "tasks.json"


def _get_store(file_path: Path) -> dict[str, Task]:
    key = str(file_path.resolve())
    if key in _stores:
        return _stores[key]

    tasks: dict[str, Task] = {}
    if file_path.exists():
        try:
            content = file_path.read_text(encoding="utf-8")
            data = json.loads(content)
            for item in data.get("tasks", []):
                t = Task.from_dict(item)
                tasks[t.id] = t
        except Exception:
            pass
    _stores[key] = tasks
    return tasks


def _save(file_path: Path, store: dict[str, Task]) -> None:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    data = {"tasks": [t.to_dict() for t in store.values()]}
    file_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _next_id(store: dict[str, Task]) -> str:
    """Generate a short sequential numeric ID."""
    if not store:
        return "1"
    max_id = max((int(k) for k in store if k.isdigit()), default=0)
    return str(max_id + 1)


# ── public API ────────────────────────────────────────────────────────────────

def create_task(
    subject: str,
    description: str,
    active_form: str = "",
    metadata: dict[str, Any] | None = None,
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> Task:
    with _lock:
        file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        store = _get_store(file_path)
        task = Task(
            id=_next_id(store),
            subject=subject,
            description=description,
            active_form=active_form,
            metadata=dict(metadata) if metadata else {},
        )
        store[task.id] = task
        _save(file_path, store)
        return task.copy()


def get_task(
    task_id: str,
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> Task | None:
    with _lock:
        file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        store = _get_store(file_path)
        task = store.get(str(task_id))
        return task.copy() if task else None


def list_tasks(
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> list[Task]:
    with _lock:
        file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        store = _get_store(file_path)
        return [t.copy() for t in store.values()]


def update_task(
    task_id: str,
    subject: str | None = None,
    description: str | None = None,
    status: str | None = None,
    active_form: str | None = None,
    owner: str | None = None,
    add_blocks: list[str | int] | None = None,
    add_blocked_by: list[str | int] | None = None,
    metadata: dict[str, Any] | None = None,
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[Task | None, list[str]]:
    """Update a task. Returns (updated_task, list_of_updated_fields)."""
    with _lock:
        file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        store = _get_store(file_path)
        str_id = str(task_id)

        if status == "deleted":
            ok = delete_task(
                str_id,
                cwd=cwd,
                session_id=session_id,
                user_id=user_id,
                config=config,
            )
            return None, ["status"] if ok else []

        task = store.get(str_id)
        if task is None:
            return None, []

        updated_fields: list[str] = []

        if subject is not None and subject != task.subject:
            task.subject = subject
            updated_fields.append("subject")

        if description is not None and description != task.description:
            task.description = description
            updated_fields.append("description")

        if active_form is not None and active_form != task.active_form:
            task.active_form = active_form
            updated_fields.append("active_form")

        if owner is not None and owner != task.owner:
            task.owner = owner
            updated_fields.append("owner")

        if status is not None and status in VALID_STATUSES:
            new_status = TaskStatus(status)
            if new_status != task.status:
                task.status = new_status
                updated_fields.append("status")

        if metadata is not None:
            for k, v in metadata.items():
                if v is None:
                    task.metadata.pop(k, None)
                else:
                    task.metadata[k] = v
            updated_fields.append("metadata")

        if add_blocks:
            clean_blocks = [str(b) for b in add_blocks]
            new_blocks = [b for b in clean_blocks if b not in task.blocks]
            if new_blocks:
                task.blocks.extend(new_blocks)
                # Register reverse edge on target tasks
                for b_id in new_blocks:
                    target = store.get(b_id)
                    if target and str_id not in target.blocked_by:
                        target.blocked_by.append(str_id)
                updated_fields.append("blocks")

        if add_blocked_by:
            clean_bb = [str(b) for b in add_blocked_by]
            new_bb = [b for b in clean_bb if b not in task.blocked_by]
            if new_bb:
                task.blocked_by.extend(new_bb)
                # Register reverse edge on blocker tasks
                for blocker_id in new_bb:
                    blocker = store.get(blocker_id)
                    if blocker and str_id not in blocker.blocks:
                        blocker.blocks.append(str_id)
                updated_fields.append("blocked_by")

        if updated_fields:
            task.updated_at = datetime.now().isoformat()
            _save(file_path, store)

        return task.copy(), updated_fields


def delete_task(
    task_id: str,
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> bool:
    with _lock:
        file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        store = _get_store(file_path)
        str_id = str(task_id)
        if str_id not in store:
            return False

        del store[str_id]

        # Clean up reverse edges on all remaining tasks to eliminate dangling blockers
        for other in store.values():
            if str_id in other.blocked_by:
                other.blocked_by = [b for b in other.blocked_by if b != str_id]
            if str_id in other.blocks:
                other.blocks = [b for b in other.blocks if b != str_id]

        _save(file_path, store)
        return True


def clear_all_tasks(
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
    all_sessions: bool = False,
) -> None:
    """Remove tasks for the active context (or all sessions if all_sessions=True)."""
    with _lock:
        if all_sessions:
            _stores.clear()
            _tasks.clear()
            return

        file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        key = str(file_path.resolve())
        _stores.pop(key, None)
        if file_path.exists():
            try:
                file_path.unlink()
            except OSError:
                pass


def reload_from_disk(
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> None:
    """Force reload from disk for the current context."""
    with _lock:
        file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        key = str(file_path.resolve())
        _stores.pop(key, None)
        _get_store(file_path)
