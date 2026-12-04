"""Checkpoint hooks: intercept Write/Edit/NotebookEdit to back up files before modification.

Import this module after tools are registered to install the hooks.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
import threading

from . import store

# ── Module state ────────────────────────────────────────────────────────────

_lock = threading.Lock()
_current_session_id: str | None = None
_tracked_edits: dict[str, str | None] = {}   # legacy single-session fallback
_session_tracked_edits: OrderedDict[str, dict[str, str | None]] = OrderedDict()
_MAX_TRACKED_SESSIONS = 64


def _session_bucket(sid: str) -> dict[str, str | None]:
    bucket = _session_tracked_edits.get(sid)
    if bucket is None:
        bucket = {}
        _session_tracked_edits[sid] = bucket
        while len(_session_tracked_edits) > _MAX_TRACKED_SESSIONS:
            _session_tracked_edits.popitem(last=False)
    else:
        _session_tracked_edits.move_to_end(sid)
    return bucket


def set_session(session_id: str) -> None:
    global _current_session_id
    with _lock:
        _current_session_id = session_id


def get_tracked_edits(session_id: str | None = None) -> dict[str, str | None]:
    """Return the current interval's tracked edits (for make_snapshot)."""
    with _lock:
        sid = session_id or _current_session_id
        if sid and sid in _session_tracked_edits:
            return dict(_session_tracked_edits[sid])
        return dict(_tracked_edits)


def reset_tracked(session_id: str | None = None) -> None:
    """Clear tracked edits after a snapshot is created."""
    with _lock:
        sid = session_id or _current_session_id
        if sid and sid in _session_tracked_edits:
            _session_tracked_edits[sid].clear()
        if session_id is None:
            _tracked_edits.clear()


# ── Backup logic ────────────────────────────────────────────────────────────

def _backup_before_write(file_path: str, session_id: str | None = None) -> None:
    """Back up a file before it is modified (first-write-wins per snapshot interval)."""
    try:
        Path(file_path).stat()
    except FileNotFoundError:
        exists = False
    except OSError:
        return
    else:
        exists = True
    committed = _prepare_native_backup(file_path, session_id, exists)
    if committed is not None:
        committed()


# ── Hook installation ───────────────────────────────────────────────────────

def _prepare_native_backup(file_path: str, session_id: str | None, exists: bool) -> Callable[[], None] | None:
    """Snapshot before publication, but track an edit only if it commits."""
    with _lock:
        sid = session_id or _current_session_id
        if sid is None:
            return None
        if file_path in _session_tracked_edits.get(sid, {}) or (sid == _current_session_id and file_path in _tracked_edits):
            return None
        backup_name = store.track_file_edit(sid, file_path) if exists else None
        if exists and backup_name is None:
            return None  # a failed backup must not mark an existing path as new

    def committed():
        with _lock:
            _session_bucket(sid).setdefault(file_path, backup_name)
            if sid == _current_session_id:
                _tracked_edits.setdefault(file_path, backup_name)

    return committed


_hooks_installed = False


def install_hooks() -> None:
    """Wrap Write/Edit/NotebookEdit tool functions to call backup before execution."""
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True

    from jjkingcode.tools.registry import get_tool

    # Back up only after a native text edit has prepared and verified its
    # replacement. Rejected, stale and no-op edits do not change checkpoints.
    def with_native_checkpoint(handler):
        def wrapped(params, config):
            cfg = config or {}
            if callable(cfg.get('_prepare_native_file_checkpoint')):
                return handler(params, cfg)
            sid = cfg.get('_session_id') or _current_session_id
            return handler(params, {**cfg, '_prepare_native_file_checkpoint':
                                     lambda path, exists: _prepare_native_backup(path, sid, exists)})
        return wrapped

    for name in ('Write', 'Edit', 'NotebookEdit'):
        tool = get_tool(name)
        if tool:
            tool.func = with_native_checkpoint(tool.func)
