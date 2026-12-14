"""SQLite-backed persistence for the JjKingCode local single-user Web UI (v2).

Single source of truth for the SQLAlchemy engine + session factory + a tiny
repository layer. Keeping CRUD here means the rest of the web package only
imports `db.repo`, never SQLAlchemy directly.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
import os
import sqlite3
import threading
import time
import uuid
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator, Optional

try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "cryptography is required for the web UI. "
        "Install it with: pip install 'jjkingcode[agent-web]'"
    ) from exc

try:
    from sqlalchemy import create_engine, desc, select, func, delete, event, text, update
    from sqlalchemy.orm import Session, sessionmaker
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "SQLAlchemy is required for the web UI. "
        "Install it with: pip install 'jjkingcode[web]'"
    ) from exc

from jjkingcode.common import logging_utils

from jjkingcode.web.models import (
    ApiCredential, Artifact, ArtifactResource, Base, ChatSessionRow, Folder, Message,
    Project, RunEvent, UserInteraction, WebCompactionCheckpoint,
    WebPreference, WebRun, PendingApproval, WebTurnCheckpoint,
)
from jjkingcode.web.upload_repository import UploadRepository
from jjkingcode.web.map_repository import MapRepository
from jjkingcode.web.interaction_repository import InteractionRepository


# ── Engine / session factory ─────────────────────────────────────────────

DEFAULT_DB_PATH = Path.home() / ".jjkingcode" / "web.db"
SCHEMA_VERSION = "2"

_engine = None
_SessionLocal: Optional[sessionmaker] = None
_init_lock = threading.Lock()


def _ensure_db_path(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _is_v2_schema(path: Path) -> bool:
    """Recognize the current schema without writing to the existing file."""
    conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "users" in tables or "schema_meta" not in tables or "projects" not in tables:
            return False
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key='schema_version'"
        ).fetchone()
        return bool(row and row[0] == SCHEMA_VERSION)
    except sqlite3.DatabaseError as exc:
        msg = str(exc).lower()
        if any(token in msg for token in ("not a database", "malformed", "corrupt", "no such table")):
            return False
        raise
    finally:
        conn.close()


def _configure_sqlite_connection(dbapi_conn, _connection_record) -> None:
    cursor = dbapi_conn.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=10000")
    finally:
        cursor.close()


def _ensure_v2_columns(engine) -> None:
    with engine.begin() as conn:
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(messages)").fetchall()}
        if "thinking" not in cols:
            conn.exec_driver_sql("ALTER TABLE messages ADD COLUMN thinking TEXT")
        if "usage_json" not in cols:
            conn.exec_driver_sql("ALTER TABLE messages ADD COLUMN usage_json TEXT")
        artifact_cols = {row[1] for row in conn.exec_driver_sql('PRAGMA table_info(web_artifacts)')}
        if 'scope_key' not in artifact_cols:
            conn.exec_driver_sql('ALTER TABLE web_artifacts ADD COLUMN scope_key VARCHAR(160)')
        conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_web_artifacts_scope_key ON web_artifacts(scope_key)')
        conn.exec_driver_sql('CREATE INDEX IF NOT EXISTS ix_web_data_assets_session_scope ON web_data_assets(session_id, scope)')
        indexes = conn.exec_driver_sql("PRAGMA index_list(web_upload_intents)").fetchall()
        has_unique_asset_id = False
        for idx in indexes:
            if idx[2]:  # unique
                idx_cols = [
                    info[2]
                    for info in conn.exec_driver_sql(f'PRAGMA index_info("{idx[1]}")').fetchall()
                ]
                if idx_cols == ["asset_id"]:
                    has_unique_asset_id = True
                    break
    if has_unique_asset_id:
        raw = engine.raw_connection()
        try:
            raw.execute("PRAGMA foreign_keys=OFF")
            raw.execute("BEGIN")
            raw.execute("""CREATE TABLE _web_upload_intents_rebuild (
                id VARCHAR(32) NOT NULL PRIMARY KEY,
                session_id VARCHAR(160) NOT NULL,
                request_key VARCHAR(128) NOT NULL,
                request_digest VARCHAR(64) NOT NULL,
                kind VARCHAR(16) NOT NULL,
                filename VARCHAR(240) NOT NULL,
                content_type VARCHAR(160) NOT NULL,
                size_bytes INTEGER NOT NULL,
                expected_sha256 VARCHAR(64),
                chunk_hashes_json TEXT DEFAULT '[]' NOT NULL,
                sha256 VARCHAR(64),
                chunk_size INTEGER NOT NULL,
                chunk_count INTEGER NOT NULL,
                asset_id VARCHAR(36) NOT NULL,
                status VARCHAR(16) NOT NULL,
                error VARCHAR(300) NOT NULL,
                created_at FLOAT NOT NULL,
                updated_at FLOAT NOT NULL,
                CONSTRAINT uq_upload_request UNIQUE (request_key)
            )""")
            raw.execute("""INSERT INTO _web_upload_intents_rebuild (
                id, session_id, request_key, request_digest, kind, filename, content_type,
                size_bytes, expected_sha256, chunk_hashes_json, sha256, chunk_size,
                chunk_count, asset_id, status, error, created_at, updated_at
            ) SELECT
                id, session_id, request_key, request_digest, kind, filename, content_type,
                size_bytes, expected_sha256, chunk_hashes_json, sha256, chunk_size,
                chunk_count, asset_id, status, error, created_at, updated_at
            FROM web_upload_intents""")
            raw.execute("DROP TABLE web_upload_intents")
            raw.execute("ALTER TABLE _web_upload_intents_rebuild RENAME TO web_upload_intents")
            raw.execute("CREATE INDEX IF NOT EXISTS ix_web_upload_intents_session_id ON web_upload_intents (session_id)")
            raw.execute("CREATE INDEX IF NOT EXISTS ix_web_upload_intents_asset_id ON web_upload_intents (asset_id)")
            raw.execute("CREATE INDEX IF NOT EXISTS ix_web_upload_intents_status ON web_upload_intents (status)")
            raw.execute("CREATE INDEX IF NOT EXISTS ix_web_upload_intents_updated_at ON web_upload_intents (updated_at)")
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        finally:
            try:
                raw.execute("PRAGMA foreign_keys=ON")
            except Exception:
                pass
            raw.close()


def init_db(db_path: Optional[Path] = None) -> None:
    """Open the current v2 schema, dropping legacy non-v2 databases without backup."""
    global _engine, _SessionLocal
    with _init_lock:
        if _engine is not None:
            return
        path = _ensure_db_path(Path(db_path or
                                    os.environ.get("JJKINGCODE_WEB_DB",
                                                   str(DEFAULT_DB_PATH))))
        if path.exists() and path.stat().st_size and not _is_v2_schema(path):
            for suffix in ("", "-wal", "-shm"):
                candidate = Path(f"{path}{suffix}")
                try:
                    candidate.unlink()
                except FileNotFoundError:
                    pass

        _engine = create_engine(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False, "timeout": 10},
            future=True,
        )
        event.listen(_engine, "connect", _configure_sqlite_connection)
        Base.metadata.create_all(_engine)
        _ensure_v2_columns(_engine)
        with _engine.begin() as conn:
            conn.exec_driver_sql(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('schema_version', ?)",
                (SCHEMA_VERSION,),
            )
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False,
                                     expire_on_commit=False, future=True)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


@contextmanager
def web_host():
    """Own this local DB for the whole Web lifespan; ordinary readers never recover runs."""
    path = Path(_engine.url.database if _engine is not None else
                os.environ.get('JJKINGCODE_WEB_DB', DEFAULT_DB_PATH)).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Never unlink a live lock file: a new inode would allow a second owner.
    with path.with_name(path.name + '.host.lock').open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise RuntimeError('此数据库已有 Web 实例运行，不能重复启动。') from exc
        init_db(path)
        with session_scope() as session:
            session.execute(text('BEGIN IMMEDIATE'))
            now = time.time()
            active = session.scalars(select(WebRun).where(WebRun.status.in_(
                ('queued', 'running', 'waiting_approval', 'stopping')))).all()
            for run in active:
                run.status, run.termination_confirmed = 'interrupted', False
                run.updated_at = run.finished_at = now
                run.sequence += 1
                session.add(RunEvent(run_id=run.id, sequence=run.sequence, type='run_status',
                    data_json='{"state":"interrupted","message":"服务重启，任务未自动重试。"}', created_at=now))
            session.flush()
            session.execute(text("UPDATE web_pending_approvals SET status='interrupted' WHERE status='pending'"))
            session.execute(text("UPDATE web_user_interactions SET status='superseded' WHERE status='pending' "
                                 "AND origin_run_id IN (SELECT id FROM web_runs WHERE status IN ('failed','cancelled','interrupted'))"))
        yield


@contextmanager
def session_scope() -> Iterator[Session]:
    if _SessionLocal is None:
        init_db()
    assert _SessionLocal is not None
    db: Session = _SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


_BLOCKED_SYSTEM_PREFIXES = (
    "/etc", "/proc", "/sys", "/dev", "/bin", "/sbin", "/usr", "/var",
    "/boot", "/lib", "/lib64", "/run",
)


def is_blocked_project_path(path: Path) -> bool:
    """Reject filesystem root, home root, .jjkingcode store, and OS system directories."""
    resolved = path.resolve()
    if resolved.parent == resolved:
        return True
    home = Path.home().resolve()
    jj_store = (home / ".jjkingcode").resolve()
    if resolved == home or resolved == jj_store or jj_store in resolved.parents:
        return True
    s = str(resolved)
    s_lower = s.lower()
    if s_lower == "/mnt/c/windows" or s_lower.startswith("/mnt/c/windows/"):
        return True
    return any(s == prefix or s.startswith(prefix + "/") for prefix in _BLOCKED_SYSTEM_PREFIXES)


def _canonical_project_path(root_path: str | Path) -> Path:
    return Path(root_path).expanduser().resolve()


_COMPACTION_MESSAGE_OPTIONAL_KEYS = ("tool_calls", "tool_call_id", "name", "thinking")


def _serialize_compaction_messages(messages: list) -> list[dict]:
    """Keep JSON-safe model context messages and enforce tool pairing."""
    import copy
    from jjkingcode.core.compaction import sanitize_history

    cleaned: list[dict] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role not in ("user", "assistant", "tool"):
            continue
        item: dict = {"role": role, "content": copy.deepcopy(msg.get("content", ""))}
        for key in _COMPACTION_MESSAGE_OPTIONAL_KEYS:
            if key in msg and msg[key] is not None:
                item[key] = copy.deepcopy(msg[key])
        cleaned.append(item)
    return sanitize_history(cleaned)


def _project_dict(row: Project, session_count: int = 0) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "root_path": row.root_path,
        "created_at": row.created_at,
        "last_opened_at": row.last_opened_at,
        "session_count": int(session_count),
    }


# ── Repository ───────────────────────────────────────────────────────────

class repo(UploadRepository, MapRepository, InteractionRepository):
    """Namespace for single-user v2 CRUD helpers."""

    # ── Projects ───────────────────────────────────────────────────────

    @staticmethod
    def list_projects() -> list[dict]:
        with session_scope() as db:
            rows = db.execute(
                select(Project, func.count(ChatSessionRow.id).label("sess_count"))
                .outerjoin(ChatSessionRow, ChatSessionRow.project_id == Project.id)
                .group_by(Project.id)
                .order_by(desc(Project.last_opened_at))
            ).all()
            return [_project_dict(r.Project, int(r.sess_count or 0)) for r in rows]

    @staticmethod
    def get_project(project_id: str) -> Optional[dict]:
        with session_scope() as db:
            row = db.get(Project, project_id)
            if row is None:
                return None
            count = db.scalar(
                select(func.count(ChatSessionRow.id)).where(ChatSessionRow.project_id == project_id)
            ) or 0
            return _project_dict(row, int(count))

    @staticmethod
    def get_project_by_path(root_path: str | Path) -> Optional[dict]:
        canonical = str(_canonical_project_path(root_path))
        with session_scope() as db:
            row = db.scalar(select(Project).where(Project.root_path == canonical))
            if row is None:
                return None
            count = db.scalar(
                select(func.count(ChatSessionRow.id)).where(ChatSessionRow.project_id == row.id)
            ) or 0
            return _project_dict(row, int(count))

    @staticmethod
    def create_or_open_project(root_path: str | Path, name: Optional[str] = None) -> dict:
        canonical = _canonical_project_path(root_path)
        canonical_str = str(canonical)
        display_name = (name or canonical.name or canonical_str).strip()[:120] or "Workspace"
        now = time.time()
        with session_scope() as db:
            row = db.scalar(select(Project).where(Project.root_path == canonical_str))
            if row is not None:
                row.last_opened_at = now
                if name and name.strip():
                    row.name = name.strip()[:120]
                count = db.scalar(
                    select(func.count(ChatSessionRow.id)).where(ChatSessionRow.project_id == row.id)
                ) or 0
                return _project_dict(row, int(count))
            row = Project(
                id=uuid.uuid4().hex[:16],
                name=display_name,
                root_path=canonical_str,
                created_at=now,
                last_opened_at=now,
            )
            db.add(row)
            db.flush()
            return _project_dict(row, 0)

    @staticmethod
    def rename_project(project_id: str, name: str) -> bool:
        clean = (name or "").strip()[:120]
        if not clean:
            return False
        with session_scope() as db:
            row = db.get(Project, project_id)
            if row is None:
                return False
            row.name = clean
            return True

    @staticmethod
    def touch_project(project_id: str) -> None:
        with session_scope() as db:
            row = db.get(Project, project_id)
            if row is not None:
                row.last_opened_at = time.time()

    @staticmethod
    def list_project_session_ids(project_id: str) -> list[str]:
        with session_scope() as db:
            return list(db.scalars(select(ChatSessionRow.id).where(ChatSessionRow.project_id == project_id)))

    @staticmethod
    def delete_project(project_id: str) -> bool:
        """Delete project registration and its chat metadata from DB only. Never deletes disk files."""
        with session_scope() as db:
            row = db.get(Project, project_id)
            if row is None:
                return False
            db.delete(row)
            return True

    @staticmethod
    def ensure_default_project(default_path: str | Path | None = None) -> dict:
        """Return an active project, creating one for configured dir or cwd if needed."""
        env_dir = os.environ.get("JJKINGCODE_PROJECT_DIR")
        candidate_raw = default_path or env_dir
        if candidate_raw:
            candidate = _canonical_project_path(candidate_raw)
            if not is_blocked_project_path(candidate):
                candidate.mkdir(parents=True, exist_ok=True)
                return repo.create_or_open_project(candidate)

        existing = repo.list_projects()
        if existing:
            return existing[0]

        cwd = _canonical_project_path(Path.cwd())
        if is_blocked_project_path(cwd):
            cwd = _canonical_project_path(Path.home() / "jjkingcode-workspace")
            cwd.mkdir(parents=True, exist_ok=True)
        return repo.create_or_open_project(cwd)

    # ── Chat sessions ──────────────────────────────────────────────────

    @staticmethod
    def upsert_session(session_id: str, user_id: int = 1, *,
                       title: Optional[str] = None,
                       config: Optional[dict] = None,
                       project_id: Optional[str] = None) -> None:
        """Create or update a chat session row. Updates last_active."""
        resolved_project_id = project_id
        if resolved_project_id is None:
            resolved_project_id = repo.ensure_default_project()["id"]
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if row is None:
                row = ChatSessionRow(
                    id=session_id,
                    project_id=resolved_project_id,
                    title=title or "New chat",
                    config_json=json.dumps(config or {}),
                )
                db.add(row)
            else:
                if title is not None:
                    row.title = title
                if config is not None:
                    row.config_json = json.dumps(config)
                row.last_active = time.time()

    @staticmethod
    def list_sessions(user_id: int = 1, *, project_id: Optional[str] = None) -> list[dict]:
        with session_scope() as db:
            count = (select(func.count()).select_from(Message)
                     .where(Message.session_id == ChatSessionRow.id).scalar_subquery())
            query = select(
                ChatSessionRow.id, ChatSessionRow.project_id, Project.root_path.label("project_path"),
                ChatSessionRow.title, ChatSessionRow.created_at, ChatSessionRow.last_active,
                count.label("message_count"), ChatSessionRow.folder_id,
            ).join(Project, Project.id == ChatSessionRow.project_id)
            if project_id is not None:
                query = query.where(ChatSessionRow.project_id == project_id)
            return [dict(row) for row in db.execute(query.order_by(desc(ChatSessionRow.last_active))).mappings()]

    @staticmethod
    def get_session(session_id: str, user_id: int = 1) -> Optional[dict]:
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row:
                return None
            proj = db.get(Project, row.project_id)
            try:
                cfg = json.loads(row.config_json or "{}")
            except json.JSONDecodeError:
                cfg = {}
            return {
                "id": row.id,
                "title": row.title,
                "user_id": 1,
                "project_id": row.project_id,
                "project_path": proj.root_path if proj else str(Path.cwd()),
                "created_at": row.created_at,
                "last_active": row.last_active,
                "config": cfg,
            }

    @staticmethod
    def existing_session_ids(session_ids: Iterable[str], user_id: int = 1) -> set[str]:
        ids = [sid for sid in dict.fromkeys(session_ids) if isinstance(sid, str) and sid]
        if not ids:
            return set()
        found: set[str] = set()
        with session_scope() as db:
            for offset in range(0, len(ids), 500):
                chunk = ids[offset:offset + 500]
                rows = db.scalars(select(ChatSessionRow.id).where(ChatSessionRow.id.in_(chunk))).all()
                found.update(rows)
        return found

    @staticmethod
    def rename_session(session_id: str, user_id: int = 1, title: str = "") -> bool:
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row:
                return False
            row.title = title.strip()[:200] or "Untitled"
            return True

    @staticmethod
    def delete_session(session_id: str, user_id: int = 1) -> bool:
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row:
                return False
            db.delete(row)
            return True

    @staticmethod
    def touch_session(session_id: str) -> None:
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if row:
                row.last_active = time.time()

    @staticmethod
    def move_session_to_folder(session_id: str, user_id: int = 1,
                               folder_id: Optional[int] = None) -> bool:
        """Set or clear a session's folder (must belong to the same project)."""
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row:
                return False
            if folder_id is not None:
                fld = db.get(Folder, folder_id)
                if not fld or fld.project_id != row.project_id:
                    return False
            row.folder_id = folder_id
            return True

    # ── Folders ────────────────────────────────────────────────────────

    @staticmethod
    def list_folders(user_id: int = 1, *, project_id: Optional[str] = None) -> list[dict]:
        with session_scope() as db:
            query = (
                select(
                    Folder,
                    func.count(ChatSessionRow.id).label("sess_count"),
                )
                .outerjoin(ChatSessionRow, ChatSessionRow.folder_id == Folder.id)
            )
            if project_id is not None:
                query = query.where(Folder.project_id == project_id)
            rows = db.execute(
                query.group_by(Folder.id).order_by(Folder.created_at)
            ).all()
            return [
                {
                    "id": r.Folder.id,
                    "project_id": r.Folder.project_id,
                    "name": r.Folder.name,
                    "created_at": r.Folder.created_at,
                    "session_count": int(r.sess_count or 0),
                }
                for r in rows
            ]

    @staticmethod
    def create_folder(user_id: int = 1, name: str = "", *, project_id: Optional[str] = None) -> Optional[dict]:
        from sqlalchemy.exc import IntegrityError
        name = (name or "").strip()[:120]
        if not name:
            return None
        pid = project_id or repo.ensure_default_project()["id"]
        with session_scope() as db:
            f = Folder(project_id=pid, name=name)
            db.add(f)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                return None
            return {"id": f.id, "project_id": f.project_id, "name": f.name,
                    "created_at": f.created_at, "session_count": 0}

    @staticmethod
    def rename_folder(folder_id: int, user_id: int = 1, name: str = "") -> bool:
        from sqlalchemy.exc import IntegrityError
        name = (name or "").strip()[:120]
        if not name:
            return False
        with session_scope() as db:
            f = db.get(Folder, folder_id)
            if not f:
                return False
            f.name = name
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                return False
            return True

    @staticmethod
    def delete_folder(folder_id: int, user_id: int = 1) -> bool:
        with session_scope() as db:
            f = db.get(Folder, folder_id)
            if not f:
                return False
            db.execute(
                update(ChatSessionRow)
                .where(ChatSessionRow.folder_id == folder_id)
                .values(folder_id=None)
            )
            db.delete(f)
            return True

    # ── Messages ───────────────────────────────────────────────────────

    @staticmethod
    def append_message(session_id: str, role: str, content: str,
                       tool_calls: Optional[list] = None, *, model_content: str | None = None,
                       thinking: str | None = None, usage: dict | None = None) -> int:
        with session_scope() as db:
            m = Message(
                session_id=session_id,
                role=role,
                content=content,
                thinking=thinking or None,
                model_content=model_content,
                tool_calls_json=json.dumps(tool_calls) if tool_calls else None,
                usage_json=json.dumps(usage, ensure_ascii=False, allow_nan=False) if isinstance(usage, dict) else None,
            )
            db.add(m)
            row = db.get(ChatSessionRow, session_id)
            if row:
                row.last_active = time.time()
                if (role == "user" and row.title in ("New chat", "Untitled")
                        and content and content.strip() and not content.startswith("/")):
                    row.title = content.strip().splitlines()[0][:60]
            db.flush()
            return m.id

    @staticmethod
    def set_message_usage(message_id: int, usage: dict) -> None:
        if not isinstance(usage, dict):
            return
        payload = json.dumps(usage, ensure_ascii=False, allow_nan=False)
        with session_scope() as db:
            row = db.get(Message, message_id)
            if row is not None:
                row.usage_json = payload

    @staticmethod
    def _legacy_displays(db: Session, session_id: str, rows) -> dict[int, str]:
        from .message_content import ATTACHMENT_CONTEXT, legacy_attachment_text
        candidates = sorted((row.created_at, row.id, row.content) for row in rows
                            if row.role == 'user' and row.model_content is None
                            and ATTACHMENT_CONTEXT in row.content)
        if not candidates:
            return {}
        timestamps = [entry[0] for entry in candidates]
        displays = {}
        origins = db.execute(select(WebRun.created_at, RunEvent.created_at, WebRun.request_json)
            .join(RunEvent, RunEvent.run_id == WebRun.id).where(WebRun.session_id == session_id,
                RunEvent.sequence == 1, WebRun.request_json.is_not(None),
                WebRun.created_at <= timestamps[-1], RunEvent.created_at >= timestamps[0]))
        for started, observed, payload in origins:
            first = bisect_left(timestamps, started)
            stop = bisect_right(timestamps, observed)
            if first >= stop:
                continue
            try:
                request = json.loads(payload)
            except (ValueError, TypeError):
                continue
            if not isinstance(request, dict):
                continue
            for index in range(first, stop):
                _, mid, content = candidates[index]
                if mid not in displays:
                    display = legacy_attachment_text(content, request)
                    if display is not None:
                        displays[mid] = display
        return displays

    @staticmethod
    def _message_views(db: Session, session_id: str, *, ui: bool, model: bool,
                       after_message_id: int | None = None) -> tuple[list[dict], list[dict]]:
        from .tool_views import public_tool_calls
        query = select(Message).where(Message.session_id == session_id)
        if not ui and after_message_id is not None:
            query = query.where(Message.id > after_message_id)
        rows = db.scalars(query.order_by(Message.id)).all()
        displays = repo._legacy_displays(db, session_id, rows) if ui else {}
        public, private = [], []
        for row in rows:
            calls = None
            if row.tool_calls_json:
                try:
                    calls = json.loads(row.tool_calls_json)
                except json.JSONDecodeError:
                    pass
            if model and (after_message_id is None or row.id > after_message_id):
                content = row.model_content if row.model_content is not None else row.content
                item = {"role": row.role, "content": content, "created_at": row.created_at}
                if calls is not None:
                    item["tool_calls"] = calls
                private.append(item)
            if ui:
                item = {"role": row.role, "content": displays.get(row.id, row.content),
                        "created_at": row.created_at, "db_id": row.id}
                if calls is not None:
                    item["tool_calls"] = public_tool_calls(calls)
                if row.thinking:
                    item["thinking"] = row.thinking
                if row.usage_json:
                    try:
                        parsed_usage = json.loads(row.usage_json)
                        if isinstance(parsed_usage, dict):
                            item["usage"] = parsed_usage
                    except (ValueError, TypeError):
                        pass
                public.append(item)
        return public, private

    @staticmethod
    def get_messages(session_id: str) -> list[dict]:
        """UI/export history; never expose private model-only input."""
        with session_scope() as db:
            public, _ = repo._message_views(db, session_id, ui=True, model=False)
            return public

    @staticmethod
    def get_model_messages(session_id: str, user_id: int = 1, *,
                           after_message_id: int | None = None) -> list[dict]:
        with session_scope() as db:
            _, private = repo._message_views(db, session_id, ui=False, model=True,
                                             after_message_id=after_message_id)
            return private

    @staticmethod
    def restore_message_views(session_id: str, *, after_message_id: int | None = None):
        """Return full public history and only the model tail after the checkpoint."""
        with session_scope() as db:
            return repo._message_views(db, session_id, ui=True, model=True,
                                       after_message_id=after_message_id)

    @staticmethod
    def save_compaction_checkpoint(
        session_id: str,
        *,
        anchor_message_id: int,
        messages: list[dict],
        kind: str = "auto",
        focus: str = "",
    ) -> int | None:
        if not isinstance(anchor_message_id, int) or anchor_message_id <= 0:
            return None
        cleaned = _serialize_compaction_messages(messages)
        if not cleaned:
            return None
        payload = json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
        with session_scope() as db:
            row = WebCompactionCheckpoint(
                session_id=session_id,
                anchor_message_id=anchor_message_id,
                messages_json=payload,
                kind=(kind or "auto")[:24],
                focus=(focus or "")[:1000],
            )
            db.add(row)
            db.flush()
            return row.id

    @staticmethod
    def get_latest_compaction_checkpoint(session_id: str) -> Optional[dict]:
        with session_scope() as db:
            row = db.scalar(
                select(WebCompactionCheckpoint)
                .where(WebCompactionCheckpoint.session_id == session_id)
                .order_by(desc(WebCompactionCheckpoint.anchor_message_id), desc(WebCompactionCheckpoint.id))
                .limit(1)
            )
            if row is None:
                return None
            try:
                parsed = json.loads(row.messages_json)
            except (ValueError, TypeError):
                return None
            if not isinstance(parsed, list) or not parsed or not all(isinstance(m, dict) for m in parsed):
                return None
            return {
                "id": row.id,
                "anchor_message_id": row.anchor_message_id,
                "messages": parsed,
                "kind": row.kind,
                "focus": row.focus,
                "created_at": row.created_at,
            }

    @staticmethod
    def clear_messages(session_id: str, user_id: int = 1) -> bool:
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row:
                return False
            db.execute(delete(Message).where(Message.session_id == session_id))
            db.execute(delete(WebTurnCheckpoint).where(WebTurnCheckpoint.session_id == session_id))
            db.execute(delete(WebCompactionCheckpoint).where(WebCompactionCheckpoint.session_id == session_id))
            return True

    @staticmethod
    def get_session_message(session_id: str, message_id: int) -> Optional[dict]:
        with session_scope() as db:
            row = db.scalar(
                select(Message).where(Message.session_id == session_id, Message.id == message_id)
            )
            if row is None:
                return None
            return {
                "id": row.id,
                "role": row.role,
                "content": row.content,
                "created_at": row.created_at,
            }

    @staticmethod
    def count_messages_from(session_id: str, message_id: int) -> tuple[int, int]:
        with session_scope() as db:
            total = db.scalar(
                select(func.count(Message.id)).where(
                    Message.session_id == session_id, Message.id >= message_id,
                )
            ) or 0
            user_count = db.scalar(
                select(func.count(Message.id)).where(
                    Message.session_id == session_id, Message.id >= message_id, Message.role == "user",
                )
            ) or 0
            return int(total), int(user_count)

    @staticmethod
    def create_turn_checkpoint(
        session_id: str,
        *,
        user_message_id: int,
        run_id: str | None,
        prompt_text: str,
        workspace_root: str,
        workspace_layout: str,
        started_at: float,
        pre_draft_json: str | None,
    ) -> int:
        with session_scope() as db:
            row = WebTurnCheckpoint(
                session_id=session_id,
                user_message_id=user_message_id,
                run_id=run_id,
                prompt_text=prompt_text,
                workspace_root=workspace_root,
                workspace_layout=workspace_layout,
                started_at=started_at,
                pre_draft_json=pre_draft_json,
            )
            db.add(row)
            db.flush()
            return row.id

    @staticmethod
    def finalize_turn_checkpoint(
        checkpoint_id: int,
        *,
        finished_at: float,
        file_changes: list[dict],
        agri_record_ids: list[str],
        scan_truncated: bool,
    ) -> None:
        with session_scope() as db:
            row = db.get(WebTurnCheckpoint, checkpoint_id)
            if row is None:
                return
            row.finished_at = finished_at
            row.file_changes_json = json.dumps(file_changes, ensure_ascii=False, allow_nan=False)
            row.agri_record_ids_json = json.dumps(agri_record_ids, ensure_ascii=False, allow_nan=False)
            row.scan_truncated = bool(scan_truncated)

    @staticmethod
    def _checkpoint_dict(row: WebTurnCheckpoint) -> dict:
        try:
            file_changes = json.loads(row.file_changes_json or "[]")
        except (ValueError, TypeError):
            file_changes = []
        try:
            agri_record_ids = json.loads(row.agri_record_ids_json or "[]")
        except (ValueError, TypeError):
            agri_record_ids = []
        try:
            pre_draft = json.loads(row.pre_draft_json) if row.pre_draft_json is not None else None
        except (ValueError, TypeError):
            pre_draft = None
        return {
            "id": row.id,
            "session_id": row.session_id,
            "user_message_id": row.user_message_id,
            "run_id": row.run_id,
            "prompt_text": row.prompt_text,
            "workspace_root": row.workspace_root,
            "workspace_layout": row.workspace_layout,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "file_changes": file_changes,
            "pre_draft": pre_draft,
            "agri_record_ids": agri_record_ids,
            "scan_truncated": bool(row.scan_truncated),
        }

    @staticmethod
    def list_turn_checkpoints(session_id: str, *, from_message_id: int | None = None) -> list[dict]:
        with session_scope() as db:
            query = select(WebTurnCheckpoint).where(WebTurnCheckpoint.session_id == session_id)
            if from_message_id is not None:
                query = query.where(WebTurnCheckpoint.user_message_id >= from_message_id)
            rows = db.scalars(query.order_by(WebTurnCheckpoint.id)).all()
            return [repo._checkpoint_dict(row) for row in rows]

    @staticmethod
    def get_turn_checkpoint_by_run(session_id: str, run_id: str) -> dict | None:
        with session_scope() as db:
            row = db.scalar(
                select(WebTurnCheckpoint)
                .where(WebTurnCheckpoint.session_id == session_id, WebTurnCheckpoint.run_id == run_id)
                .order_by(WebTurnCheckpoint.id.desc())
            )
            return repo._checkpoint_dict(row) if row is not None else None

    @staticmethod
    def list_turn_checkpoints_by_runs(session_id: str, run_ids: list[str]) -> dict[str, dict]:
        if not run_ids:
            return {}
        with session_scope() as db:
            rows = db.scalars(
                select(WebTurnCheckpoint)
                .where(WebTurnCheckpoint.session_id == session_id, WebTurnCheckpoint.run_id.in_(run_ids))
                .order_by(WebTurnCheckpoint.id.asc())
            ).all()
            result: dict[str, dict] = {}
            for row in rows:
                if row.run_id:
                    result[row.run_id] = repo._checkpoint_dict(row)
            return result

    @staticmethod
    def list_runs_and_artifacts_from(
        session_id: str,
        *,
        cutoff_ts: float,
        explicit_run_ids: set[str],
        earlier_run_ids: set[str],
    ) -> tuple[list[dict], list[dict]]:
        with session_scope() as db:
            rows = db.scalars(
                select(WebRun)
                .where(WebRun.session_id == session_id)
                .order_by(WebRun.created_at)
            ).all()
            selected_runs: list[dict] = []
            selected_run_ids: list[str] = []
            for r in rows:
                if r.id in explicit_run_ids or (r.created_at >= cutoff_ts - 0.001 and r.id not in earlier_run_ids):
                    selected_runs.append({
                        "id": r.id,
                        "session_id": r.session_id,
                        "workspace_layout": r.workspace_layout,
                        "title": r.title,
                        "created_at": r.created_at,
                    })
                    selected_run_ids.append(r.id)
            artifacts: list[dict] = []
            if selected_run_ids:
                art_rows = db.scalars(
                    select(Artifact)
                    .where(Artifact.run_id.in_(selected_run_ids))
                    .order_by(Artifact.created_at)
                ).all()
                res_rows = db.scalars(
                    select(ArtifactResource).where(
                        ArtifactResource.artifact_id.in_([a.id for a in art_rows])
                    )
                ).all() if art_rows else []
                res_by_art: dict[str, list[str]] = {}
                for res in res_rows:
                    res_by_art.setdefault(res.artifact_id, []).append(res.storage_name)
                for a in art_rows:
                    try:
                        meta = json.loads(a.metadata_json or "{}")
                    except (ValueError, TypeError):
                        meta = {}
                    artifacts.append({
                        "id": a.id,
                        "run_id": a.run_id,
                        "filename": a.filename,
                        "kind": a.kind,
                        "size_bytes": a.size_bytes,
                        "storage_name": a.storage_name,
                        "storage_layout": meta.get("_storage_layout", "session"),
                        "resource_storage_names": res_by_art.get(a.id, []),
                    })
            return selected_runs, artifacts

    @staticmethod
    def truncate_session_from_message(
        session_id: str,
        *,
        message_id: int,
        run_ids_to_delete: list[str],
    ) -> dict:
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            msg_res = db.execute(
                delete(Message).where(Message.session_id == session_id, Message.id >= message_id)
            )
            removed_runs = 0
            if run_ids_to_delete:
                now = time.time()
                replied = db.scalars(
                    select(UserInteraction).where(
                        UserInteraction.session_id == session_id,
                        UserInteraction.response_run_id.in_(run_ids_to_delete),
                        UserInteraction.origin_run_id.notin_(run_ids_to_delete),
                    )
                ).all()
                for interaction in replied:
                    interaction.status = "pending" if interaction.expires_at > now else "expired"
                    interaction.values_json = None
                    interaction.response_request_key = None
                    interaction.response_digest = None
                    interaction.response_run_id = None
                db.execute(
                    delete(PendingApproval).where(
                        PendingApproval.session_id == session_id,
                        PendingApproval.run_id.in_(run_ids_to_delete),
                    )
                )
                run_res = db.execute(
                    delete(WebRun).where(
                        WebRun.session_id == session_id,
                        WebRun.id.in_(run_ids_to_delete),
                    )
                )
                removed_runs = int(run_res.rowcount or 0)
            db.execute(
                delete(WebTurnCheckpoint).where(
                    WebTurnCheckpoint.session_id == session_id,
                    WebTurnCheckpoint.user_message_id >= message_id,
                )
            )
            db.execute(
                delete(WebCompactionCheckpoint).where(
                    WebCompactionCheckpoint.session_id == session_id,
                    WebCompactionCheckpoint.anchor_message_id >= message_id,
                )
            )
            return {
                "removed_messages": int(msg_res.rowcount or 0),
                "removed_runs": removed_runs,
            }

    # ── API credentials ────────────────────────────────────────────────

    _CRED_ENC_PREFIX = "enc:v1:"
    _CRED_HKDF_SALT = b"jjkingcode-web-v1"
    _CRED_HKDF_INFO = b"api-credentials-aes256gcm"

    @staticmethod
    def _credential_key() -> bytes:
        from jjkingcode.web import auth
        secret = auth._secret().encode("utf-8")
        return HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=repo._CRED_HKDF_SALT,
            info=repo._CRED_HKDF_INFO,
        ).derive(secret)

    @staticmethod
    def _credential_aad(provider: str) -> bytes:
        return f"local:{provider}".encode("utf-8")

    @staticmethod
    def _encrypt_api_key(provider: str, plaintext: str) -> str:
        nonce = os.urandom(12)
        ct = AESGCM(repo._credential_key()).encrypt(
            nonce,
            plaintext.encode("utf-8"),
            repo._credential_aad(provider),
        )
        return repo._CRED_ENC_PREFIX + base64.urlsafe_b64encode(nonce + ct).decode("ascii")

    @staticmethod
    def _decrypt_api_key(provider: str, stored: str) -> Optional[str]:
        if not stored.startswith(repo._CRED_ENC_PREFIX):
            return stored
        encoded = stored[len(repo._CRED_ENC_PREFIX):]
        try:
            raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
            if len(raw) < 28:
                raise ValueError("credential ciphertext truncated")
            plaintext = AESGCM(repo._credential_key()).decrypt(
                raw[:12],
                raw[12:],
                repo._credential_aad(provider),
            )
            return plaintext.decode("utf-8")
        except (ValueError, binascii.Error, InvalidTag, UnicodeDecodeError):
            logging_utils.warn("credential_decrypt_failed", provider=provider)
            return None

    @staticmethod
    def set_credential(user_id: int, provider: str, api_key: str) -> None:
        encrypted = repo._encrypt_api_key(provider, api_key)
        with session_scope() as db:
            existing = db.scalar(select(ApiCredential).where(ApiCredential.provider == provider))
            if existing:
                existing.api_key = encrypted
            else:
                db.add(ApiCredential(provider=provider, api_key=encrypted))

    @staticmethod
    def save_settings(user_id: int, session_id: str, config: dict, credentials: dict[str, str]) -> None:
        """Persist safe session settings and credential changes atomically."""
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if row is None:
                raise ValueError('会话不可用')
            row.config_json = json.dumps(config, allow_nan=False)
            for provider, api_key in credentials.items():
                existing = db.scalar(select(ApiCredential).where(ApiCredential.provider == provider))
                if not api_key:
                    if existing is not None:
                        db.delete(existing)
                else:
                    encrypted = repo._encrypt_api_key(provider, api_key)
                    if existing is not None:
                        existing.api_key = encrypted
                    else:
                        db.add(ApiCredential(provider=provider, api_key=encrypted))

    @staticmethod
    def get_credentials(user_id: int = 1) -> dict[str, str]:
        with session_scope() as db:
            rows = db.scalars(select(ApiCredential)).all()
            result: dict[str, str] = {}
            for row in rows:
                plaintext = repo._decrypt_api_key(row.provider, row.api_key)
                if plaintext is not None:
                    result[row.provider] = plaintext
            return result

    @staticmethod
    def delete_credential(user_id: int, provider: str) -> bool:
        with session_scope() as db:
            existing = db.scalar(select(ApiCredential).where(ApiCredential.provider == provider))
            if existing is None:
                return False
            db.delete(existing)
            return True

    # ── Platform runs and immutable output artifacts ────────────────────

    @staticmethod
    def data_directory() -> Path:
        if _engine is None:
            init_db()
        return Path(_engine.url.database).resolve().parent

    @staticmethod
    def _owned_run(db: Session, user_id: int, run_id: str):
        return db.get(WebRun, run_id)

    @staticmethod
    def _run_dict(row: WebRun) -> dict:
        result = {key: getattr(row, key) for key in (
            "id", "session_id", "skill_name", "title", "status", "sequence",
            "created_at", "updated_at", "finished_at", "kind", "parent_run_id",
            "termination_confirmed", "exit_code", "request_key",
        )}
        request = None
        if row.request_json and row.status in {"completed", "failed", "cancelled", "interrupted"}:
            try:
                request = json.loads(row.request_json)
            except (ValueError, TypeError):
                pass
        result["retryable"] = isinstance(request, dict) and (
            request.get("kind") == "agent" and request.get("version") in {1, 2, 3, 4} and isinstance(request.get("prompt"), str)
            and (request.get('version') != 4 or isinstance(request.get('interaction_context'), dict))
            and (request.get("version") != 3 or isinstance(request.get("map_context"), dict) and bool(request["map_context"].get("packet_id")) and bool(request["map_context"].get("sha256"))) or
            request.get("kind") == "command" and request.get("version") == 1 and bool(request.get("manifest")) and bool(request.get("snapshot_run_id")))
        result["editable"] = row.status == "completed" and row.termination_confirmed is not False or (
            row.status in {"failed", "cancelled"} and row.termination_confirmed is True)
        return result

    @staticmethod
    def create_run(user_id: int, session_id: str, run_id: str, title: str,
                   skill_name: str | None = None, *, kind="agent", parent_run_id=None,
                   request: dict | None = None, request_key: str | None = None,
                   request_digest: str | None = None, workspace_layout="project",
                   interaction_reply: dict | None = None) -> dict:
        if kind not in {"agent", "command"} or workspace_layout not in {"project", "session", "legacy"}:
            raise ValueError("invalid run kind or workspace layout")
        payload = json.dumps(request, ensure_ascii=False, allow_nan=False) if request is not None else None
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            session = db.get(ChatSessionRow, session_id)
            if session is None:
                raise ValueError("session not found")
            if parent_run_id:
                parent = repo._owned_run(db, user_id, parent_run_id)
                if parent is None or parent.session_id != session_id:
                    raise ValueError("parent run not found")
            if request_key:
                existing = db.scalar(select(WebRun).where(
                    WebRun.session_id == session_id, WebRun.request_key == request_key))
                if existing is not None:
                    if existing.request_digest != request_digest:
                        raise ValueError("request key was used for different inputs")
                    return {**repo._run_dict(existing), "_existing": True}
            row = WebRun(id=run_id, session_id=session_id,
                         skill_name=skill_name, title=title[:200], status="queued", kind=kind,
                         workspace_layout=workspace_layout, parent_run_id=parent_run_id, request_key=request_key,
                         request_digest=request_digest, request_json=payload)
            db.add(row)
            db.flush()
            message = (repo.accept_interaction_reply(db, user_id, session_id, run_id, parent_run_id, interaction_reply)
                       if interaction_reply is not None else None)
            result = repo._run_dict(row)
            if message is not None:
                result['_interaction_message'] = message
            else:
                result['_superseded_interactions'] = repo.supersede_pending_interactions(db, user_id, session_id)
            return result

    @staticmethod
    def find_run_request(user_id: int, session_id: str, request_key: str) -> dict | None:
        with session_scope() as db:
            row = db.scalar(select(WebRun).where(
                WebRun.session_id == session_id, WebRun.request_key == request_key))
            return {**repo._run_dict(row), "request_digest": row.request_digest} if row else None

    @staticmethod
    def get_run_request(user_id: int, run_id: str) -> dict | None:
        with session_scope() as db:
            row = repo._owned_run(db, user_id, run_id)
            return json.loads(row.request_json) if row and row.request_json else None

    @staticmethod
    def set_run_request(user_id: int, run_id: str, request: dict) -> None:
        payload = json.dumps(request, ensure_ascii=False, allow_nan=False)
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = repo._owned_run(db, user_id, run_id)
            if row is None or row.status != "queued":
                raise ValueError("run inputs are already sealed")
            row.request_json = payload

    @staticmethod
    def set_run_outcome(user_id: int, run_id: str, *, termination_confirmed: bool,
                        exit_code: int | None = None) -> None:
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = repo._owned_run(db, user_id, run_id)
            if row is not None and row.status not in {"completed", "failed", "cancelled", "interrupted"}:
                row.termination_confirmed = termination_confirmed
                row.exit_code = exit_code

    @staticmethod
    def list_runs(user_id: int = 1, session_id: str | None = None, *,
                  project_id: str | None = None,
                  limit: int = 50, offset: int = 0) -> list[dict]:
        with session_scope() as db:
            query = select(WebRun).join(ChatSessionRow)
            if session_id is not None:
                query = query.where(WebRun.session_id == session_id)
            if project_id is not None:
                query = query.where(ChatSessionRow.project_id == project_id)
            rows = db.scalars(query.order_by(desc(WebRun.created_at))
                              .limit(min(max(limit, 1), 100)).offset(max(offset, 0))).all()
            return [repo._run_dict(row) for row in rows]

    @staticmethod
    def run_storage(user_id: int, run_id: str) -> dict | None:
        with session_scope() as db:
            row = repo._owned_run(db, user_id, run_id)
            if row is None:
                return None
            sess = db.get(ChatSessionRow, row.session_id)
            proj = db.get(Project, sess.project_id) if sess else None
            return {
                "session_id": row.session_id,
                "layout": row.workspace_layout,
                "project_id": sess.project_id if sess else None,
                "project_path": proj.root_path if proj else None,
            }

    @staticmethod
    def list_run_layouts(user_id: int, session_id: str, run_ids: list[str]) -> dict[str, str]:
        if not run_ids:
            return {}
        with session_scope() as db:
            sess = db.get(ChatSessionRow, session_id)
            if sess is None:
                return {}
            rows = db.execute(
                select(WebRun.id, WebRun.workspace_layout)
                .where(WebRun.session_id == session_id, WebRun.id.in_(run_ids))
            ).all()
            return {rid: layout for rid, layout in rows}

    @staticmethod
    def get_run_info(user_id: int, run_id: str) -> dict | None:
        with session_scope() as db:
            row = repo._owned_run(db, user_id, run_id)
            return repo._run_dict(row) if row is not None else None

    @staticmethod
    def get_run(user_id: int, run_id: str, *, after: int = 0,
                limit: int = 500) -> dict | None:
        with session_scope() as db:
            row = repo._owned_run(db, user_id, run_id)
            if row is None:
                return None
            events = db.scalars(select(RunEvent).where(
                RunEvent.run_id == run_id, RunEvent.sequence > after,
            ).order_by(RunEvent.sequence).limit(min(max(limit, 1), 1000))).all()
            first = db.scalar(select(func.min(RunEvent.sequence)).where(RunEvent.run_id == run_id))
            return {**repo._run_dict(row), "events": [
                {"type": item.type, "data": json.loads(item.data_json),
                 "sequence": item.sequence, "ts": item.created_at}
                for item in events
            ], "events_truncated": first is not None and first > after + 1}

    @staticmethod
    def append_run_event(user_id: int, run_id: str, event_type: str, data: dict,
                         *, status: str | None = None) -> dict | None:
        terminal = {"completed", "failed", "cancelled", "interrupted"}
        allowed = terminal | {"queued", "running", "waiting_approval", "stopping"}
        if status is not None and status not in allowed:
            raise ValueError("invalid run status")
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False)
        if len(payload) > 8192:
            raise ValueError("run event is too large")
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            row = repo._owned_run(db, user_id, run_id)
            if row is None or row.status in terminal:
                return None
            if row.status == "stopping" and status not in (None, "cancelled", "failed", "interrupted"):
                return None
            row.sequence += 1
            row.updated_at = time.time()
            if status is not None:
                row.status = status
                if status in terminal:
                    row.finished_at = row.updated_at
            event = RunEvent(run_id=run_id, sequence=row.sequence, type=event_type,
                             data_json=payload, created_at=row.updated_at)
            db.add(event)
            if row.sequence > 1000:
                db.execute(delete(RunEvent).where(
                    RunEvent.run_id == run_id, RunEvent.sequence <= row.sequence - 1000,
                ))
            return {"type": event_type, "data": data, "sequence": row.sequence,
                    "ts": row.updated_at, "run_id": run_id, "status": row.status}

    @staticmethod
    def _artifact_dict(row: Artifact, run: WebRun, *, internal: bool = False) -> dict:
        result = {key: getattr(row, key) for key in (
            "id", "run_id", "filename", "content_type", "kind", "size_bytes", "sha256", "created_at",
        )}
        result.update(session_id=run.session_id, skill_name=run.skill_name,
                      metadata=json.loads(row.metadata_json))
        if row.scope_key is not None:
            result['scope_key'] = row.scope_key
        layout = result["metadata"].get("_storage_layout", "session")
        result["metadata"] = {key: value for key, value in result["metadata"].items() if not key.startswith("_")}
        if internal:
            result["storage_name"] = row.storage_name
            result["storage_layout"] = layout
        return result

    @staticmethod
    def create_artifact(user_id: int, run_id: str, *, artifact_id: str,
                        filename: str, content_type: str, kind: str,
                        size_bytes: int, sha256: str, storage_name: str,
                        metadata: dict, allow_finished: bool = False, storage_layout="session",
                        resources: list[dict] | None = None, scope_key: str | None = None) -> dict:
        if storage_layout not in {"legacy", "session", "project"}:
            raise ValueError("invalid artifact storage layout")
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            run = repo._owned_run(db, user_id, run_id)
            if run is None or not (run.status in {"running", "waiting_approval"}
                    if not allow_finished else repo._run_dict(run)["editable"]):
                raise ValueError("run is not accepting artifacts")
            candidates = db.scalars(select(Artifact).where(
                Artifact.run_id == run_id, Artifact.filename == filename, Artifact.sha256 == sha256,
                Artifact.scope_key == scope_key,
            )).all()
            def same_origin(item):
                stored = json.loads(item.metadata_json)
                return all(stored.get(k) == metadata.get(k) for k in ('bundle_sha256', 'provenance'))
            existing = next((item for item in candidates if same_origin(item)), None)
            if existing is not None:
                return repo._artifact_dict(existing, run)
            if len(resources or []) > 20 or resources and kind != "viz":
                raise ValueError("invalid artifact resources")
            count = db.scalar(select(func.count(Artifact.id)).where(Artifact.run_id == run_id)) or 0
            if count >= 50:
                raise ValueError("a run can publish at most 50 artifacts")
            row = Artifact(id=artifact_id, run_id=run_id, filename=filename,
                           content_type=content_type, kind=kind, size_bytes=size_bytes,
                           sha256=sha256, storage_name=storage_name, scope_key=scope_key,
                           metadata_json=json.dumps({**metadata, "_storage_layout": storage_layout}, ensure_ascii=False, allow_nan=False))
            db.add(row)
            db.flush()
            for resource in resources or []:
                db.add(ArtifactResource(id=resource["asset_id"], artifact_id=artifact_id,
                    filename=resource["filename"], content_type=resource["content_type"], kind=resource["kind"],
                    size_bytes=resource["size_bytes"], sha256=resource["sha256"], storage_name=resource["storage_name"]))
            db.flush()
            return repo._artifact_dict(row, run)

    @staticmethod
    def _resource_query(user_id, artifact_id):
        return select(ArtifactResource, Artifact, WebRun).join(
            Artifact, ArtifactResource.artifact_id == Artifact.id
        ).join(WebRun, Artifact.run_id == WebRun.id).where(Artifact.id == artifact_id)

    @staticmethod
    def _resource_dict(resource, artifact, run, *, internal=False):
        result = {key: getattr(resource, key) for key in ("filename", "content_type", "kind", "size_bytes", "sha256")}
        result.update(asset_id=resource.id, artifact_id=artifact.id, run_id=run.id, session_id=run.session_id)
        if internal:
            result.update(storage_name=resource.storage_name,
                storage_layout=json.loads(artifact.metadata_json).get("_storage_layout", "session"))
        return result

    @staticmethod
    def list_artifact_resources(user_id: int, artifact_id: str) -> list[dict]:
        with session_scope() as db:
            rows = db.execute(repo._resource_query(user_id, artifact_id).order_by(ArtifactResource.id)).all()
            return [repo._resource_dict(*row) for row in rows]

    @staticmethod
    def get_artifact_resource(user_id: int, artifact_id: str, resource_id: str) -> dict | None:
        with session_scope() as db:
            row = db.execute(repo._resource_query(user_id, artifact_id).where(ArtifactResource.id == resource_id)).first()
            return repo._resource_dict(*row, internal=True) if row else None

    @staticmethod
    def get_viz_manifest(user_id: int, artifact_id: str) -> dict | None:
        with session_scope() as db:
            row = db.execute(select(Artifact, WebRun).join(WebRun).where(Artifact.id == artifact_id)).first()
            if row is None:
                return None
            metadata = json.loads(row[0].metadata_json)
            document = metadata.get("_viz_document")
            return {"document": document, "sha256": row[0].sha256, "bundle_sha256": metadata["bundle_sha256"]} if document is not None else None

    @staticmethod
    def list_artifacts(user_id: int = 1, *, session_id: str | None = None,
                       project_id: str | None = None,
                       run_id: str | None = None, scope_key: str | None = None,
                       limit: int = 50, offset: int = 0) -> list[dict]:
        if scope_key is not None and not project_id:
            raise ValueError('project_id required for scope_key')
        with session_scope() as db:
            query = select(Artifact, WebRun).join(WebRun).join(ChatSessionRow)
            if scope_key is not None:
                query = query.where(Artifact.scope_key == scope_key)
            if session_id is not None:
                query = query.where(WebRun.session_id == session_id)
            if project_id is not None:
                query = query.where(ChatSessionRow.project_id == project_id)
            if run_id is not None:
                query = query.where(Artifact.run_id == run_id)
            rows = db.execute(query.order_by(desc(Artifact.created_at))
                              .limit(min(max(limit, 1), 100)).offset(max(offset, 0))).all()
            return [repo._artifact_dict(artifact, run) for artifact, run in rows]

    @staticmethod
    def get_artifact(user_id: int, artifact_id: str, *, internal: bool = False) -> dict | None:
        with session_scope() as db:
            row = db.execute(select(Artifact, WebRun).join(WebRun).where(Artifact.id == artifact_id)).first()
            return repo._artifact_dict(row[0], row[1], internal=internal) if row else None

    # ── Pending Approvals (ContinuationToken) ──────────────────────────

    @staticmethod
    def _approval_dict(row: PendingApproval) -> dict:
        return {
            "id": row.id,
            "continuation_token": row.continuation_token,
            "session_id": row.session_id,
            "user_id": 1,
            "run_id": row.run_id,
            "turn": row.turn,
            "step": row.step,
            "call_id": row.call_id,
            "tool_name": row.tool_name,
            "arguments": json.loads(row.arguments_json) if row.arguments_json else {},
            "modified_arguments": json.loads(row.modified_arguments_json) if row.modified_arguments_json else None,
            "reason": row.reason,
            "risk_level": row.risk_level,
            "policy": row.policy,
            "status": row.status,
            "outcome": row.outcome,
            "decided_by": row.decided_by,
            "comment": row.comment,
            "created_at": row.created_at,
            "expires_at": row.expires_at,
            "decided_at": row.decided_at,
        }

    @staticmethod
    def create_pending_approval(
        *,
        approval_id: str,
        continuation_token: str,
        session_id: str,
        user_id: int = 1,
        run_id: str | None = None,
        turn: int = 1,
        step: int = 1,
        call_id: str,
        tool_name: str,
        arguments: dict | str,
        reason: str,
        risk_level: str = "high",
        policy: str = "ask",
        expires_in_seconds: float = 86400,
    ) -> dict:
        parsed_arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
        if not isinstance(parsed_arguments, dict):
            raise ValueError("Approval arguments must be an object")
        args_str = json.dumps(parsed_arguments, ensure_ascii=False, allow_nan=False)
        if len(args_str.encode("utf-8")) > 64 * 1024:
            raise ValueError("Approval arguments exceed the byte budget")
        if type(expires_in_seconds) not in (int, float) or not math.isfinite(expires_in_seconds):
            raise ValueError("Invalid approval expiry")
        now = time.time()
        row = PendingApproval(
            id=approval_id,
            continuation_token=continuation_token,
            session_id=session_id,
            run_id=run_id,
            turn=turn,
            step=step,
            call_id=call_id,
            tool_name=tool_name,
            arguments_json=args_str,
            reason=reason,
            risk_level=risk_level,
            policy=policy,
            status="pending",
            created_at=now,
            expires_at=now + expires_in_seconds,
        )
        with session_scope() as db:
            sess = db.get(ChatSessionRow, session_id)
            if sess is None:
                raise ValueError("Approval session does not exist")
            if run_id is not None:
                run = db.get(WebRun, run_id)
                if not run or run.session_id != session_id or run.status not in {"queued", "running", "waiting_approval"}:
                    raise ValueError("Approval run is not active in this session")
            db.add(row)
            db.flush()
            return repo._approval_dict(row)

    @staticmethod
    def get_pending_approval(approval_id: str, user_id: int | None = None) -> dict | None:
        with session_scope() as db:
            row = db.scalar(select(PendingApproval).where(PendingApproval.id == approval_id))
            return repo._approval_dict(row) if row else None

    @staticmethod
    def get_pending_approval_by_token(continuation_token: str) -> dict | None:
        with session_scope() as db:
            row = db.scalar(select(PendingApproval).where(PendingApproval.continuation_token == continuation_token))
            return repo._approval_dict(row) if row else None

    @staticmethod
    def update_approval_decision(
        approval_id: str,
        *,
        outcome: str,
        decided_by: str | None = None,
        comment: str | None = None,
        modified_arguments: dict | None = None,
        decided_at: float | None = None,
        user_id: int | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
        continuation_token: str | None = None,
    ) -> bool:
        if outcome not in {"allowed-once", "rejected"}:
            raise ValueError("Invalid approval outcome")
        if comment is not None and (not isinstance(comment, str) or len(comment) > 2000):
            raise ValueError("Approval comment is too long")
        values = {"status": "decided", "outcome": outcome, "decided_by": decided_by,
                  "comment": comment, "decided_at": time.time() if decided_at is None else decided_at}
        if modified_arguments is not None:
            if not isinstance(modified_arguments, dict):
                raise ValueError("Modified approval arguments must be an object")
            arguments_json = json.dumps(modified_arguments, ensure_ascii=False, allow_nan=False)
            if len(arguments_json.encode("utf-8")) > 64 * 1024:
                raise ValueError("Modified approval arguments exceed the byte budget")
            values["modified_arguments_json"] = arguments_json
        with session_scope() as db:
            query = update(PendingApproval).where(
                PendingApproval.id == approval_id, PendingApproval.status == "pending",
                PendingApproval.expires_at > time.time(),
            )
            if session_id is not None:
                query = query.where(PendingApproval.session_id == session_id)
            if continuation_token is not None:
                query = query.where(PendingApproval.continuation_token == continuation_token)
            if run_id is not None:
                query = query.where(PendingApproval.run_id == run_id,
                    PendingApproval.run_id.in_(select(WebRun.id).where(
                        WebRun.id == run_id,
                        WebRun.session_id == PendingApproval.session_id,
                        WebRun.status.in_(("queued", "running", "waiting_approval")))))
            result = db.execute(query.values(**values))
            return result.rowcount == 1

    @staticmethod
    def finish_pending_approval(user_id: int, session_id: str, run_id: str,
                                approval_id: str | None = None, *, status: str) -> bool:
        if status not in {"expired", "cancelled", "interrupted"}:
            raise ValueError("Invalid terminal approval status")
        with session_scope() as db:
            query = update(PendingApproval).where(
                PendingApproval.session_id == session_id,
                PendingApproval.run_id == run_id, PendingApproval.status == "pending")
            if approval_id is not None:
                query = query.where(PendingApproval.id == approval_id)
            result = db.execute(query.values(status=status, decided_at=time.time()))
            return result.rowcount > 0

    @staticmethod
    def list_pending_approvals(user_id: int = 1, *, session_id: str | None = None, status: str = "pending") -> list[dict]:
        with session_scope() as db:
            query = select(PendingApproval)
            if session_id is not None:
                query = query.where(PendingApproval.session_id == session_id)
            if status:
                query = query.where(PendingApproval.status == status)
            if status == "pending":
                query = query.where(PendingApproval.expires_at > time.time())
            rows = db.scalars(query.order_by(desc(PendingApproval.created_at)).limit(100)).all()
            return [repo._approval_dict(r) for r in rows]

    # ── Web UI preferences ─────────────────────────────────────────────

    @staticmethod
    def get_preference(key: str) -> str | None:
        with session_scope() as db:
            row = db.get(WebPreference, key)
            return row.value if row is not None else None

    @staticmethod
    def set_preference(key: str, value: str) -> None:
        with session_scope() as db:
            existing = db.get(WebPreference, key)
            if existing is not None:
                existing.value = value
                existing.updated_at = time.time()
            else:
                db.add(WebPreference(key=key, value=value, updated_at=time.time()))

    @staticmethod
    def delete_preference(key: str) -> None:
        with session_scope() as db:
            existing = db.get(WebPreference, key)
            if existing is not None:
                db.delete(existing)
