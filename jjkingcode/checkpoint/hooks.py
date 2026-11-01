"""Checkpoint hooks: intercept Write/Edit/NotebookEdit to back up files before modification.

Import this module after tools are registered to install the hooks.
"""
from __future__ import annotations

import threading
from pathlib import Path

from . import store

# ── Module state ────────────────────────────────────────────────────────────

_lock = threading.Lock()
_current_session_id: str | None = None
_tracked_edits: dict[str, str | None] = {}   # legacy single-session fallback
_session_tracked_edits: dict[str, dict[str, str | None]] = {}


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
    with _lock:
        sid = session_id or _current_session_id
        if sid is None:
            return

        edits = _session_tracked_edits.setdefault(sid, {})
        if file_path in edits or (sid == _current_session_id and file_path in _tracked_edits):
            return  # already backed up this interval

        backup_name = store.track_file_edit(sid, file_path)
        edits[file_path] = backup_name
        if sid == _current_session_id:
            _tracked_edits[file_path] = backup_name


# ── Hook installation ───────────────────────────────────────────────────────

_hooks_installed = False


def install_hooks() -> None:
    """Wrap Write/Edit/NotebookEdit tool functions to call backup before execution."""
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True

    from jjkingcode.tools.registry import get_tool

    # Hook Write
    write_tool = get_tool("Write")
    if write_tool:
        original_write = write_tool.func
        def hooked_write(params, config):
            fp = params.get("file_path", "")
            sid = (config or {}).get("_session_id") or _current_session_id
            if fp:
                _backup_before_write(fp, session_id=sid)
            return original_write(params, config)
        write_tool.func = hooked_write

    # Hook Edit
    edit_tool = get_tool("Edit")
    if edit_tool:
        original_edit = edit_tool.func
        def hooked_edit(params, config):
            fp = params.get("file_path", "")
            sid = (config or {}).get("_session_id") or _current_session_id
            if fp:
                _backup_before_write(fp, session_id=sid)
            return original_edit(params, config)
        edit_tool.func = hooked_edit

    # Hook NotebookEdit
    nb_tool = get_tool("NotebookEdit")
    if nb_tool:
        original_nb = nb_tool.func
        def hooked_nb(params, config):
            fp = params.get("notebook_path", "")
            sid = (config or {}).get("_session_id") or _current_session_id
            if fp:
                _backup_before_write(fp, session_id=sid)
            return original_nb(params, config)
        nb_tool.func = hooked_nb
