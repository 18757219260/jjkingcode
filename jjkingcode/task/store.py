"""Thread-safe task store: in-memory dict persisted to .jjkingcode/tasks.json or per-session files."""
from __future__ import annotations

import json
from copy import deepcopy
import os
from contextlib import contextmanager
from collections import OrderedDict
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from jjkingcode.common.atomic_text import atomic_write_text

from .types import Task, TaskStatus, VALID_STATUSES

_lock = threading.RLock()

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


def _load(file_path: Path) -> dict[str, Task]:
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    tasks = {}
    for item in data["tasks"]:
        task = Task.from_dict(item)
        if task.id in tasks:
            raise ValueError(f"Duplicate task ID: {task.id}")
        tasks[task.id] = task
    return tasks


_snapshots: OrderedDict[Path, tuple[tuple[int, ...], dict[str, Task]]] = OrderedDict()


def _version(file_path: Path) -> tuple[int, ...]:
    st = file_path.stat()
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


def _remember(file_path, version, tasks):
    _snapshots[file_path] = (version, tasks)
    _snapshots.move_to_end(file_path)
    if len(_snapshots) > 64:
        _snapshots.popitem(last=False)


def _get_store(file_path: Path) -> dict[str, Task]:
    try:
        version = _version(file_path)
    except FileNotFoundError:
        _snapshots.pop(file_path, None)
        return {}
    cached = _snapshots.get(file_path)
    if cached is None or cached[0] != version:
        _remember(file_path, version, _load(file_path))
    else:
        _snapshots.move_to_end(file_path)
    return _snapshots[file_path][1]


def _take_store(file_path: Path) -> dict[str, Task]:
    # Writers own the snapshot exclusively until atomic replacement succeeds.
    tasks = _get_store(file_path)
    _snapshots.pop(file_path, None)
    return tasks


@contextmanager
def _writer(file_path: Path):
    # Lock a stable sibling: atomic replacement changes the data file's inode.
    with _lock:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with file_path.with_suffix(".lock").open("a+b") as lock:
            if os.name == "posix":
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            elif os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            yield


def _save(file_path: Path, store: dict[str, Task]) -> None:
    def chunks():
        yield '{"tasks":['
        from itertools import islice
        tasks = iter(store.values())
        separator = ''
        while batch := [task.to_dict() for task in islice(tasks, 128)]:
            yield separator
            yield json.dumps(batch, ensure_ascii=False, separators=(',', ':'))[1:-1]
            separator = ',\n'
        yield ']}'

    atomic_write_text(file_path, chunks())
    _remember(file_path, _version(file_path), store)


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
    file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
    with _writer(file_path):
        store = _take_store(file_path)
        task = Task(
            id=_next_id(store),
            subject=subject,
            description=description,
            active_form=active_form,
            metadata=deepcopy(metadata) if metadata else {},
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
    if status == "deleted":
        ok = delete_task(task_id, cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        return None, ["status"] if ok else []
    file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
    with _writer(file_path):
        store = _take_store(file_path)
        str_id = str(task_id)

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
            changed = False
            for k, v in metadata.items():
                if v is None:
                    if k in task.metadata:
                        del task.metadata[k]
                        changed = True
                elif k not in task.metadata or task.metadata[k] != v or type(task.metadata[k]) is not type(v):
                    task.metadata[k] = deepcopy(v)
                    changed = True
            if changed:
                updated_fields.append("metadata")

        for field, reverse, requested in (
            ("blocks", "blocked_by", add_blocks),
            ("blocked_by", "blocks", add_blocked_by),
        ):
            if not requested:
                continue
            edges = getattr(task, field)
            existing = set(edges)
            added = [key for key in dict.fromkeys(map(str, requested))
                     if key != str_id and key not in existing]
            if added:
                edges.extend(added)
                for key in added:
                    target = store.get(key)
                    if target is not None:
                        back = getattr(target, reverse)
                        if str_id not in back:
                            back.append(str_id)
                updated_fields.append(field)

        if updated_fields:
            task.updated_at = datetime.now().isoformat()
            _save(file_path, store)
        else:
            _remember(file_path, _version(file_path), store)

        return task.copy(), updated_fields


def delete_task(
    task_id: str,
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> bool:
    file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
    with _writer(file_path):
        store = _take_store(file_path)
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
    """Clear the current task file, or only flush cached snapshots for all sessions."""
    if all_sessions:
        with _lock:
            _snapshots.clear()
        return
    file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
    with _writer(file_path):
        file_path.unlink(missing_ok=True)
        _snapshots.pop(file_path, None)


def reload_from_disk(
    cwd: Path | str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> None:
    """Force reload from disk for the current context."""
    with _lock:
        file_path = _tasks_file(cwd=cwd, session_id=session_id, user_id=user_id, config=config)
        _snapshots.pop(file_path, None)
        _get_store(file_path)
