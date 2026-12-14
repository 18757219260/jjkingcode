"""Daemon tables share sessions.db with session history, but migrate independently."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


# ── Constants ──────────────────────────────────────────────────────────────

CURRENT_SCHEMA_VERSION = 1

DEFAULT_EVENT_RETENTION_HOURS = 24
DEFAULT_EVENT_RETENTION_ROWS  = 100_000

_TABLES_DDL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daemon_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT NOT NULL,
    kind          TEXT NOT NULL,
    payload_json  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_daemon_events_ts ON daemon_events(ts);

CREATE TABLE IF NOT EXISTS agent_runs (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    template        TEXT NOT NULL,
    args            TEXT,
    status          TEXT NOT NULL,
    auto_approve    INTEGER NOT NULL DEFAULT 1,
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    last_iteration  INTEGER DEFAULT 0,
    error           TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_runs_status ON agent_runs(status);

CREATE TABLE IF NOT EXISTS agent_iterations (
    run_id      TEXT NOT NULL,
    iteration   INTEGER NOT NULL,
    ts          TEXT NOT NULL,
    status      TEXT NOT NULL,
    duration_s  REAL,
    summary     TEXT,
    in_tokens   INTEGER DEFAULT 0,
    out_tokens  INTEGER DEFAULT 0,
    cost_usd    REAL DEFAULT 0,
    PRIMARY KEY (run_id, iteration)
);

CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    title           TEXT,
    prompt          TEXT,
    source          TEXT,
    status          TEXT NOT NULL,
    created_at      TEXT,
    started_at      TEXT,
    done_at         TEXT,
    duration_s      REAL DEFAULT 0,
    steps_json      TEXT,
    step_count      INTEGER DEFAULT 0,
    current_step    TEXT,
    result          TEXT,
    error           TEXT,
    retry_of        TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);

CREATE TABLE IF NOT EXISTS bridges (
    kind          TEXT PRIMARY KEY,
    enabled       INTEGER NOT NULL DEFAULT 0,
    config_json   TEXT,
    last_poll_at  TEXT,
    last_error    TEXT
);
"""


# ── Module-level state ────────────────────────────────────────────────────

_db_path: Optional[Path] = None
_local = threading.local()
_init_lock = threading.Lock()


def get_default_db_path() -> Path:
    """Return ``~/.jjkingcode/sessions.db`` (shared with session_store)."""
    from jjkingcode.common.config import CONFIG_DIR
    return CONFIG_DIR / "sessions.db"


def set_db_path(path: Optional[Path]) -> None:
    """Override the daemon DB location (used by tests; otherwise default)."""
    global _db_path
    _db_path = path
    # Drop any existing thread-local connection so subsequent get_conn()
    # picks up the new path.
    if hasattr(_local, "conn") and _local.conn is not None:
        try:
            _local.conn.close()
        except Exception:
            pass
        _local.conn = None


def _resolve_path() -> Path:
    return _db_path if _db_path is not None else get_default_db_path()


# ── Init ──────────────────────────────────────────────────────────────────

def init_schema(db_path: Optional[Path] = None) -> None:
    """Idempotently create the daemon's tables on *db_path*.

    Safe to call multiple times.  Holds an internal lock so concurrent
    callers don't trip on each other.
    """
    target = db_path if db_path is not None else _resolve_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    with _init_lock:
        conn = _open_database(target)
        try:
            with conn:
                # executescript commits pending transactions, so BEGIN belongs in the script.
                conn.executescript("BEGIN IMMEDIATE;\n" + _TABLES_DDL)
                row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
                version = int(row[0]) if row else 0
                if not 0 <= version <= CURRENT_SCHEMA_VERSION:
                    raise RuntimeError(f"Unsupported daemon schema version: {version}")
                if version < CURRENT_SCHEMA_VERSION:
                    _apply_migrations(conn)
                    _record_schema_version(conn, CURRENT_SCHEMA_VERSION)
        finally:
            conn.close()


def _open_database(target: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(target), timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.row_factory = sqlite3.Row
        return conn
    except BaseException:
        conn.close()
        raise


def _record_schema_version(conn: sqlite3.Connection, version: int) -> None:
    """Stamp the schema version + init timestamp.  Idempotent UPSERT."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO schema_meta (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
        "updated_at=excluded.updated_at",
        ("schema_version", str(version), now),
    )


def _apply_migrations(_conn: sqlite3.Connection) -> None:
    """Future-version migrations land here.

    Read ``schema_version`` from ``schema_meta``; for each version below
    ``CURRENT_SCHEMA_VERSION`` apply the corresponding ALTER/CREATE.  v1 is
    the initial layout, so this is a no-op today.
    """
    return


# ── Connection accessor ───────────────────────────────────────────────────

def get_conn() -> sqlite3.Connection:
    """Thread-local connection to the daemon DB.  Auto-inits schema."""
    target = _resolve_path().absolute()
    conn = getattr(_local, "conn", None)
    if conn is not None:
        if getattr(_local, "db_path", None) == target:
            return conn
        close_conn()
    init_schema(target)
    conn = _open_database(target)
    _local.db_path = target
    _local.conn = conn
    return conn


def close_conn() -> None:
    """Close and drop the current thread-local connection, if any."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
        _local.conn = None


def get_schema_version(db_path: Optional[Path] = None) -> Optional[int]:
    """Return the recorded schema version, or None on a virgin DB."""
    target = db_path if db_path is not None else _resolve_path()
    if not target.exists():
        return None
    conn = sqlite3.connect(str(target), timeout=10)
    try:
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    if row is None:
        return None
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return None
