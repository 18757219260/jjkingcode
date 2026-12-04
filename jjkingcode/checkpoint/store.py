"""Checkpoint store: file-level backup + snapshot persistence.

Directory layout:
    ~/.jjkingcode/checkpoints/<session_id>/
        snapshots.json       # list of Snapshot metadata
        backups/
            <hash>@v<N>      # actual file copies
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .types import FileBackup, Snapshot, MAX_SNAPSHOTS

# Max file size to back up (20 MB default)
_MAX_FILE_SIZE = 20 * 1024 * 1024


def _max_file_size() -> int:
    raw = os.environ.get("JJKINGCODE_CHECKPOINT_MAX_FILE_BYTES")
    if raw is not None:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return _MAX_FILE_SIZE

# Per-file version counters (reset per session)
_file_versions: dict[str, int] = {}


def _checkpoints_root() -> Path:
    return Path.home() / ".jjkingcode" / "checkpoints"


def _session_dir(session_id: str) -> Path:
    return _checkpoints_root() / session_id


def _backups_dir(session_id: str) -> Path:
    d = _session_dir(session_id) / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _snapshots_file(session_id: str) -> Path:
    d = _session_dir(session_id)
    d.mkdir(parents=True, exist_ok=True)
    return d / "snapshots.json"


def _path_hash(file_path: str) -> str:
    """Deterministic short hash from file path (not content)."""
    return hashlib.sha256(file_path.encode()).hexdigest()[:16]


def _next_version(session_id: str, file_path: str) -> int:
    key = f"{session_id}:{file_path}"
    v = _file_versions.get(key)
    if v is None:
        prefix = f"{_path_hash(file_path)}@v"
        max_existing = 0
        bdir = _backups_dir(session_id)
        try:
            for item in bdir.iterdir():
                if item.name.startswith(prefix):
                    try:
                        max_existing = max(max_existing, int(item.name[len(prefix):]))
                    except ValueError:
                        pass
        except OSError:
            pass
        v = max_existing
    v += 1
    _file_versions[key] = v
    return v


# ── Load / save snapshots JSON ──────────────────────────────────────────────

def _load_snapshots(session_id: str) -> list[Snapshot]:
    f = _snapshots_file(session_id)
    if not f.exists():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return [Snapshot.from_dict(s) for s in data]
    except Exception:
        return []


def _save_snapshots(session_id: str, snapshots: list[Snapshot]) -> None:
    f = _snapshots_file(session_id)
    f.parent.mkdir(parents=True, exist_ok=True)
    data = [s.to_dict() for s in snapshots]
    f.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# ── Public API ───────────────────────────────────────────────────────────────

def track_file_edit(session_id: str, file_path: str) -> str | None:
    """Back up a file before it is edited (first-write-wins per snapshot interval).

    Returns the backup filename, or None if the file doesn't exist yet.
    """
    p = Path(file_path)
    bdir = _backups_dir(session_id)

    if not p.exists():
        # File doesn't exist — record that so restore can delete it
        return None

    # Size guard
    try:
        size = p.stat().st_size
    except OSError:
        return None
    if size > _max_file_size():
        print(f"[checkpoint] skipping large file ({size} bytes): {file_path}")
        return None

    # Copy file to backups/
    version = _next_version(session_id, file_path)
    backup_name = f"{_path_hash(file_path)}@v{version}"
    backup_path = bdir / backup_name
    try:
        shutil.copy2(str(p), str(backup_path))
    except Exception as e:
        print(f"[checkpoint] backup failed for {file_path}: {e}")
        return None

    return backup_name


def make_snapshot(
    session_id: str,
    state: Any,
    config: dict,
    user_prompt: str,
    tracked_edits: dict[str, str | None] | None = None,
) -> Snapshot | None:
    """Create a snapshot after a user prompt has been processed.

    tracked_edits: dict mapping file_path → backup_filename (or None if new file).
                   Populated by hooks.py during the turn.
    """
    snapshots = _load_snapshots(session_id)

    # Build file_backups: merge previous snapshot's backups with new edits
    prev_backups: dict[str, FileBackup] = {}
    if snapshots:
        prev_backups = dict(snapshots[-1].file_backups)

    now = datetime.now().isoformat()
    new_backups: dict[str, FileBackup] = {}

    # Carry forward unchanged files from previous snapshot
    for path, fb in prev_backups.items():
        new_backups[path] = fb

    # Add/update files that were edited this turn — back up their CURRENT state
    if tracked_edits:
        for path, before_backup in tracked_edits.items():
            p = Path(path)
            previous = prev_backups.get(path)
            backup_name = None
            version = _file_versions.get(f"{session_id}:{path}", 0)
            post_unbacked = False
            try:
                size = p.stat().st_size
            except FileNotFoundError:
                pass  # The turn deleted this file.
            except OSError:
                post_unbacked = True
            else:
                post_unbacked = True
                if size <= _max_file_size():
                    version = _next_version(session_id, path)
                    name = f"{_path_hash(path)}@v{version}"
                    try:
                        shutil.copy2(p, _backups_dir(session_id) / name)
                    except OSError:
                        pass
                    else:
                        backup_name = name
                        post_unbacked = False
            new_backups[path] = FileBackup(
                backup_filename=backup_name,
                version=version,
                backup_time=now,
                first_before_backup=previous.first_before_backup if previous else before_backup,
                first_edit_created_file=previous.first_edit_created_file if previous else before_backup is None,
                post_unbacked=post_unbacked,
            )

    next_id = (snapshots[-1].id + 1) if snapshots else 1

    snapshot = Snapshot(
        id=next_id,
        session_id=session_id,
        created_at=now,
        turn_count=getattr(state, "turn_count", 0),
        message_index=len(getattr(state, "messages", [])),
        user_prompt_preview=user_prompt[:80] if user_prompt else "",
        token_snapshot={
            "input": getattr(state, "total_input_tokens", 0),
            "output": getattr(state, "total_output_tokens", 0),
            "cache_read": getattr(state, "total_cache_read_tokens", 0),
            "cache_write": getattr(state, "total_cache_write_tokens", 0),
        },
        file_backups=new_backups,
    )

    snapshots.append(snapshot)

    # Sliding window: keep only the last MAX_SNAPSHOTS
    if len(snapshots) > MAX_SNAPSHOTS:
        snapshots = snapshots[-MAX_SNAPSHOTS:]

    _save_snapshots(session_id, snapshots)
    return snapshot


def list_snapshots(session_id: str) -> list[dict]:
    """Return lightweight summaries of all snapshots."""
    snapshots = _load_snapshots(session_id)
    result = []
    for s in snapshots:
        result.append({
            "id": s.id,
            "turn_count": s.turn_count,
            "message_index": s.message_index,
            "created_at": s.created_at,
            "user_prompt_preview": s.user_prompt_preview,
            "file_count": len(s.file_backups),
        })
    return result


def get_snapshot(session_id: str, snapshot_id: int) -> Snapshot | None:
    snapshots = _load_snapshots(session_id)
    for s in snapshots:
        if s.id == snapshot_id:
            return s
    return None


def rewind_files(session_id: str, snapshot_id: int) -> list[str]:
    """Restore files to their state at the given snapshot.

    Returns list of restored/deleted file paths.
    """
    snapshots = _load_snapshots(session_id)
    snapshot = next((s for s in snapshots if s.id == snapshot_id), None)
    if snapshot is None:
        return []

    bdir = _backups_dir(session_id)
    restored: list[str] = []

    def restore(file_path: str, backup_filename: str | None) -> None:
        try:
            p = Path(file_path)
            if backup_filename is None:
                if p.is_symlink() or p.is_file():
                    p.unlink()
                    restored.append(f"deleted: {file_path}")
            else:
                backup_path = bdir / backup_filename
                if backup_path.is_file():
                    p.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup_path, p)
                    restored.append(f"restored: {file_path}")
                else:
                    restored.append(f"backup missing: {file_path}")
        except OSError as e:
            restored.append(f"error restoring {file_path}: {e}")

    for file_path, fb in snapshot.file_backups.items():
        if fb.post_unbacked:
            restored.append(f"backup missing: {file_path}")
        else:
            restore(file_path, fb.backup_filename)

    first_later_edits: dict[str, FileBackup] = {}
    for later in snapshots:
        if later.id > snapshot_id:
            for file_path, fb in later.file_backups.items():
                if file_path not in snapshot.file_backups:
                    first_later_edits.setdefault(file_path, fb)
    for file_path, fb in sorted(first_later_edits.items()):
        if fb.first_before_backup is not None or fb.first_edit_created_file:
            restore(file_path, fb.first_before_backup)
        # Legacy snapshots without first-edit evidence cannot justify deleting a file.

    return restored


def files_changed_since(session_id: str, snapshot_id: int) -> list[str]:
    """List files that have been changed in snapshots after the given one."""
    snapshots = _load_snapshots(session_id)
    target = None
    for s in snapshots:
        if s.id == snapshot_id:
            target = s
            break
    if target is None:
        return []

    changed: set[str] = set()
    for s in snapshots:
        if s.id <= snapshot_id:
            continue
        for path in s.file_backups:
            if path not in target.file_backups or \
               s.file_backups[path].version != target.file_backups[path].version:
                changed.add(path)
    return sorted(changed)


def delete_session_checkpoints(session_id: str) -> bool:
    """Delete all checkpoints for a session."""
    d = _session_dir(session_id)
    if d.exists():
        shutil.rmtree(str(d), ignore_errors=True)
        return True
    return False


def cleanup_old_sessions(max_age_days: int = 30) -> int:
    """Remove checkpoint sessions older than max_age_days. Returns count removed."""
    root = _checkpoints_root()
    if not root.exists():
        return 0
    cutoff = time.time() - (max_age_days * 86400)
    removed = 0
    try:
        for d in root.iterdir():
            if d.is_dir():
                try:
                    mtime = d.stat().st_mtime
                    if mtime < cutoff:
                        shutil.rmtree(str(d), ignore_errors=True)
                        removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed


def reset_file_versions() -> None:
    """Reset per-file version counters (for testing)."""
    _file_versions.clear()
