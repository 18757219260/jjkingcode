"""SQLite-backed persistence for the JjKingCode web UI.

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
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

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
    from sqlalchemy import create_engine, desc, select, func, delete, text, update
    from sqlalchemy.orm import Session, sessionmaker
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "SQLAlchemy is required for the web UI. "
        "Install it with: pip install 'jjkingcode[web]'"
    ) from exc

from jjkingcode.common import logging_utils

from jjkingcode.web.models import (
    ApiCredential, Artifact, ArtifactResource, Base, ChatSessionRow, Folder, Message, RunEvent, User, WebRun,
    PendingApproval,
)
from jjkingcode.web.upload_repository import UploadRepository
from jjkingcode.web.map_repository import MapRepository
from jjkingcode.web.interaction_repository import InteractionRepository


# ── Engine / session factory ─────────────────────────────────────────────

DEFAULT_DB_PATH = Path.home() / ".jjkingcode" / "web.db"

_engine = None
_SessionLocal: Optional[sessionmaker] = None
_init_lock = threading.Lock()


def _ensure_db_path(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def init_db(db_path: Optional[Path] = None) -> None:
    """Create the SQLite file and tables if missing. Idempotent."""
    global _engine, _SessionLocal
    with _init_lock:
        if _engine is not None:
            return
        path = _ensure_db_path(Path(db_path or
                                    os.environ.get("JJKINGCODE_WEB_DB",
                                                   str(DEFAULT_DB_PATH))))
        # check_same_thread=False — we use SQLAlchemy's pool which serializes
        # access; many threads need to share the connection.
        _engine = create_engine(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False},
            future=True,
        )
        Base.metadata.create_all(_engine)
        # Light-touch migration for existing DBs that predate folders:
        # add chat_sessions.folder_id if missing. SQLite ALTER TABLE is
        # limited but ADD COLUMN with NULL default works fine.
        from sqlalchemy import text
        with _engine.begin() as conn:
            cols = {row[1] for row in conn.exec_driver_sql(
                "PRAGMA table_info(chat_sessions)"
            ).fetchall()}
            if "folder_id" not in cols:
                conn.exec_driver_sql(
                    "ALTER TABLE chat_sessions ADD COLUMN folder_id INTEGER"
                    " REFERENCES folders(id) ON DELETE SET NULL"
                )
                conn.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_chat_sessions_folder_id"
                    " ON chat_sessions(folder_id)"
                )
            message_columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(messages)")}
            if "model_content" not in message_columns:
                conn.exec_driver_sql("ALTER TABLE messages ADD COLUMN model_content TEXT")
            run_columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(web_runs)")}
            additions = {
                "kind": "TEXT NOT NULL DEFAULT 'agent'", "workspace_layout": "TEXT NOT NULL DEFAULT 'legacy'", "parent_run_id": "TEXT",
                "request_key": "TEXT", "request_digest": "TEXT", "request_json": "TEXT",
                "termination_confirmed": "BOOLEAN", "exit_code": "INTEGER",
            }
            for name, declaration in additions.items():
                if name not in run_columns:
                    conn.exec_driver_sql(f"ALTER TABLE web_runs ADD COLUMN {name} {declaration}")
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_web_run_request"
                " ON web_runs(user_id, session_id, request_key)"
            )
            upload_columns = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(web_upload_intents)")}
            if "sha256" not in upload_columns:
                conn.exec_driver_sql("ALTER TABLE web_upload_intents ADD COLUMN sha256 TEXT")
            if "chunk_hashes_json" not in upload_columns:
                conn.exec_driver_sql("ALTER TABLE web_upload_intents ADD COLUMN chunk_hashes_json TEXT NOT NULL DEFAULT '[]'")
            # PendingApproval is created by Base.metadata.create_all above.
            # Native generator continuations cannot survive a server restart.
            conn.exec_driver_sql(
                "UPDATE web_pending_approvals SET status='interrupted' WHERE status='pending'"
            )
            conn.exec_driver_sql(
                "UPDATE web_runs SET status='interrupted', termination_confirmed=0, finished_at=?, updated_at=?"
                " WHERE status IN ('queued','running','waiting_approval','stopping')",
                (time.time(), time.time()),
            )
            conn.exec_driver_sql(
                "UPDATE web_user_interactions SET status='superseded' WHERE status='pending'"
                " AND origin_run_id IN (SELECT id FROM web_runs WHERE status IN ('failed','cancelled','interrupted'))"
            )
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False,
                                     expire_on_commit=False, future=True)
        # Tighten file permissions — the DB now holds password hashes & API keys.
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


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


# ── Repository ───────────────────────────────────────────────────────────
# Thin functions returning plain dicts so callers don't hold ORM objects
# across session boundaries (avoids DetachedInstanceError).

class repo(UploadRepository, MapRepository, InteractionRepository):
    """Namespace for CRUD helpers."""

    # ── Users ──────────────────────────────────────────────────────────

    @staticmethod
    def user_count() -> int:
        with session_scope() as db:
            return db.scalar(select(func.count(User.id))) or 0

    @staticmethod
    def get_user_by_username(username: str) -> Optional[dict]:
        with session_scope() as db:
            u = db.scalar(select(User).where(User.username == username))
            if not u:
                return None
            return {"id": u.id, "username": u.username,
                    "password_hash": u.password_hash, "is_admin": u.is_admin,
                    "created_at": u.created_at}

    @staticmethod
    def get_user(user_id: int) -> Optional[dict]:
        with session_scope() as db:
            u = db.get(User, user_id)
            if not u:
                return None
            return {"id": u.id, "username": u.username,
                    "is_admin": u.is_admin, "created_at": u.created_at}

    @staticmethod
    def create_user(username: str, password_hash: str,
                    is_admin: bool = False) -> dict:
        with session_scope() as db:
            u = User(username=username, password_hash=password_hash,
                     is_admin=is_admin)
            db.add(u)
            db.flush()
            return {"id": u.id, "username": u.username,
                    "is_admin": u.is_admin, "created_at": u.created_at}

    # ── Chat sessions ──────────────────────────────────────────────────

    @staticmethod
    def upsert_session(session_id: str, user_id: int, *,
                       title: Optional[str] = None,
                       config: Optional[dict] = None) -> None:
        """Create or update a chat session row. Updates last_active."""
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if row is None:
                row = ChatSessionRow(
                    id=session_id, user_id=user_id,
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
    def list_sessions(user_id: int) -> list[dict]:
        with session_scope() as db:
            rows = db.execute(
                select(
                    ChatSessionRow,
                    func.count(Message.id).label("msg_count"),
                )
                .outerjoin(Message, Message.session_id == ChatSessionRow.id)
                .where(ChatSessionRow.user_id == user_id)
                .group_by(ChatSessionRow.id)
                .order_by(desc(ChatSessionRow.last_active))
            ).all()
            return [
                {
                    "id": r.ChatSessionRow.id,
                    "title": r.ChatSessionRow.title,
                    "created_at": r.ChatSessionRow.created_at,
                    "last_active": r.ChatSessionRow.last_active,
                    "message_count": int(r.msg_count or 0),
                    "folder_id": r.ChatSessionRow.folder_id,
                }
                for r in rows
            ]

    @staticmethod
    def get_session(session_id: str, user_id: int) -> Optional[dict]:
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row or row.user_id != user_id:
                return None
            try:
                cfg = json.loads(row.config_json or "{}")
            except json.JSONDecodeError:
                cfg = {}
            return {
                "id": row.id, "title": row.title,
                "user_id": row.user_id,
                "created_at": row.created_at,
                "last_active": row.last_active,
                "config": cfg,
            }

    @staticmethod
    def rename_session(session_id: str, user_id: int, title: str) -> bool:
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row or row.user_id != user_id:
                return False
            row.title = title.strip()[:200] or "Untitled"
            return True

    @staticmethod
    def delete_session(session_id: str, user_id: int) -> bool:
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row or row.user_id != user_id:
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
    def move_session_to_folder(session_id: str, user_id: int,
                                folder_id: Optional[int]) -> bool:
        """Set or clear a session's folder. None means ungrouped.

        Verifies the folder (when given) belongs to the same user — silently
        rejects cross-user moves the same way other ownership checks do.
        """
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row or row.user_id != user_id:
                return False
            if folder_id is not None:
                fld = db.get(Folder, folder_id)
                if not fld or fld.user_id != user_id:
                    return False
            row.folder_id = folder_id
            return True

    # ── Folders ────────────────────────────────────────────────────────

    @staticmethod
    def list_folders(user_id: int) -> list[dict]:
        with session_scope() as db:
            rows = db.execute(
                select(
                    Folder,
                    func.count(ChatSessionRow.id).label("sess_count"),
                )
                .outerjoin(ChatSessionRow,
                            ChatSessionRow.folder_id == Folder.id)
                .where(Folder.user_id == user_id)
                .group_by(Folder.id)
                .order_by(Folder.created_at)
            ).all()
            return [
                {
                    "id": r.Folder.id,
                    "name": r.Folder.name,
                    "created_at": r.Folder.created_at,
                    "session_count": int(r.sess_count or 0),
                }
                for r in rows
            ]

    @staticmethod
    def create_folder(user_id: int, name: str) -> Optional[dict]:
        """Create a folder. Returns None if the name already exists for
        this user (UniqueConstraint violation)."""
        from sqlalchemy.exc import IntegrityError
        name = (name or "").strip()[:120]
        if not name:
            return None
        with session_scope() as db:
            f = Folder(user_id=user_id, name=name)
            db.add(f)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                return None
            return {"id": f.id, "name": f.name,
                    "created_at": f.created_at, "session_count": 0}

    @staticmethod
    def rename_folder(folder_id: int, user_id: int, name: str) -> bool:
        from sqlalchemy.exc import IntegrityError
        name = (name or "").strip()[:120]
        if not name:
            return False
        with session_scope() as db:
            f = db.get(Folder, folder_id)
            if not f or f.user_id != user_id:
                return False
            f.name = name
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                return False
            return True

    @staticmethod
    def delete_folder(folder_id: int, user_id: int) -> bool:
        """Delete a folder. Sessions inside it are preserved and become
        ungrouped. We NULL out folder_id explicitly because SQLite's
        PRAGMA foreign_keys is off in this engine, so the ON DELETE SET NULL
        wouldn't fire on its own."""
        from sqlalchemy import update
        with session_scope() as db:
            f = db.get(Folder, folder_id)
            if not f or f.user_id != user_id:
                return False
            db.execute(
                update(ChatSessionRow)
                .where(ChatSessionRow.folder_id == folder_id,
                       ChatSessionRow.user_id == user_id)
                .values(folder_id=None)
            )
            db.delete(f)
            return True

    # ── Messages ───────────────────────────────────────────────────────

    @staticmethod
    def append_message(session_id: str, role: str, content: str,
                       tool_calls: Optional[list] = None, *, model_content: str | None = None) -> int:
        with session_scope() as db:
            m = Message(
                session_id=session_id,
                role=role,
                content=content,
                model_content=model_content,
                tool_calls_json=json.dumps(tool_calls) if tool_calls else None,
            )
            db.add(m)
            row = db.get(ChatSessionRow, session_id)
            if row:
                row.last_active = time.time()
                # Auto-title from first user message
                if (role == "user" and row.title in ("New chat", "Untitled")
                        and content and not content.startswith("/")):
                    row.title = content.strip().splitlines()[0][:60]
            db.flush()
            return m.id

    @staticmethod
    def _messages(db: Session, session_id: str, *, user_id=None, for_model=False) -> list[dict]:
        from .message_content import ATTACHMENT_CONTEXT, legacy_attachment_text
        query = select(Message).where(Message.session_id == session_id).order_by(Message.id)
        if user_id is not None:
            query = query.join(ChatSessionRow).where(ChatSessionRow.user_id == user_id)
        rows = db.scalars(query).all()
        legacy = []
        if not for_model and any(row.role == "user" and row.model_content is None
                                 and ATTACHMENT_CONTEXT in row.content for row in rows):
            origins = db.execute(select(WebRun.created_at, RunEvent.created_at, WebRun.request_json)
                .join(RunEvent, RunEvent.run_id == WebRun.id).where(WebRun.session_id == session_id,
                    RunEvent.sequence == 1, WebRun.request_json.is_not(None))).all()
            for started, observed, payload in origins:
                try:
                    request = json.loads(payload)
                except (ValueError, TypeError):
                    continue
                if isinstance(request, dict):
                    legacy.append((started, observed, request))
        result = []
        for row in rows:
            content = row.model_content if for_model and row.model_content is not None else row.content
            if not for_model and row.role == "user" and row.model_content is None:
                for started, observed, request in legacy:
                    if started <= row.created_at <= observed:
                        display = legacy_attachment_text(content, request)
                        if display is not None:
                            content = display
                            break
            item = {"role": row.role, "content": content, "created_at": row.created_at}
            if row.tool_calls_json:
                try:
                    calls = json.loads(row.tool_calls_json)
                    if not for_model:
                        from .tool_views import public_tool_calls
                        calls = public_tool_calls(calls)
                    item["tool_calls"] = calls
                except json.JSONDecodeError:
                    pass
            result.append(item)
        return result

    @staticmethod
    def get_messages(session_id: str) -> list[dict]:
        """UI/export history; never expose private model-only input."""
        with session_scope() as db:
            return repo._messages(db, session_id)

    @staticmethod
    def get_model_messages(session_id: str, user_id: int) -> list[dict]:
        """Internal hydration requires the owning Web identity."""
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
            raise ValueError("model history requires an owning user")
        with session_scope() as db:
            return repo._messages(db, session_id, user_id=user_id, for_model=True)

    @staticmethod
    def clear_messages(session_id: str, user_id: int) -> bool:
        """Clear all messages for a session belonging to user_id."""
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
            raise ValueError("clearing messages requires an owning user")
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if not row or row.user_id != user_id:
                return False
            db.execute(delete(Message).where(Message.session_id == session_id))
            return True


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
    def _credential_aad(user_id: int, provider: str) -> bytes:
        return f"{user_id}:{provider}".encode("utf-8")

    @staticmethod
    def _encrypt_api_key(user_id: int, provider: str, plaintext: str) -> str:
        nonce = os.urandom(12)
        ct = AESGCM(repo._credential_key()).encrypt(
            nonce,
            plaintext.encode("utf-8"),
            repo._credential_aad(user_id, provider),
        )
        return repo._CRED_ENC_PREFIX + base64.urlsafe_b64encode(nonce + ct).decode("ascii")

    @staticmethod
    def _decrypt_api_key(user_id: int, provider: str, stored: str) -> Optional[str]:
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
                repo._credential_aad(user_id, provider),
            )
            return plaintext.decode("utf-8")
        except (ValueError, binascii.Error, InvalidTag, UnicodeDecodeError):
            logging_utils.warn("credential_decrypt_failed", user_id=user_id, provider=provider)
            return None

    @staticmethod
    def set_credential(user_id: int, provider: str, api_key: str) -> None:
        encrypted = repo._encrypt_api_key(user_id, provider, api_key)
        with session_scope() as db:
            existing = db.scalar(
                select(ApiCredential)
                .where(ApiCredential.user_id == user_id,
                       ApiCredential.provider == provider)
            )
            if existing:
                existing.api_key = encrypted
            else:
                db.add(ApiCredential(user_id=user_id, provider=provider,
                                     api_key=encrypted))

    @staticmethod
    def save_settings(user_id: int, session_id: str, config: dict, credentials: dict[str, str]) -> None:
        """Persist safe session settings and credential changes atomically."""
        with session_scope() as db:
            row = db.get(ChatSessionRow, session_id)
            if row is None or row.user_id != user_id:
                raise ValueError('会话不可用')
            row.config_json = json.dumps(config, allow_nan=False)
            for provider, api_key in credentials.items():
                existing = db.scalar(select(ApiCredential).where(
                    ApiCredential.user_id == user_id, ApiCredential.provider == provider))
                if not api_key:
                    if existing is not None:
                        db.delete(existing)
                else:
                    encrypted = repo._encrypt_api_key(user_id, provider, api_key)
                    if existing is not None:
                        existing.api_key = encrypted
                    else:
                        db.add(ApiCredential(user_id=user_id, provider=provider, api_key=encrypted))

    @staticmethod
    def get_credentials(user_id: int) -> dict[str, str]:
        with session_scope() as db:
            rows = db.scalars(
                select(ApiCredential).where(ApiCredential.user_id == user_id)
            ).all()
            result: dict[str, str] = {}
            for row in rows:
                plaintext = repo._decrypt_api_key(user_id, row.provider, row.api_key)
                if plaintext is not None:
                    result[row.provider] = plaintext
            return result

    @staticmethod
    def delete_credential(user_id: int, provider: str) -> bool:
        with session_scope() as db:
            existing = db.scalar(
                select(ApiCredential)
                .where(ApiCredential.user_id == user_id,
                       ApiCredential.provider == provider)
            )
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
        return db.scalar(select(WebRun).join(ChatSessionRow).where(
            WebRun.id == run_id, WebRun.user_id == user_id,
            ChatSessionRow.user_id == user_id,
        ))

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
                   request_digest: str | None = None, workspace_layout="legacy",
                   interaction_reply: dict | None = None) -> dict:
        if kind not in {"agent", "command"} or workspace_layout not in {"legacy", "session"}:
            raise ValueError("invalid run kind or workspace layout")
        payload = json.dumps(request, ensure_ascii=False, allow_nan=False) if request is not None else None
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            session = db.get(ChatSessionRow, session_id)
            if session is None or session.user_id != user_id:
                raise ValueError("session not found")
            if parent_run_id:
                parent = repo._owned_run(db, user_id, parent_run_id)
                if parent is None or parent.session_id != session_id:
                    raise ValueError("parent run not found")
            if request_key:
                existing = db.scalar(select(WebRun).where(WebRun.user_id == user_id,
                    WebRun.session_id == session_id, WebRun.request_key == request_key))
                if existing is not None:
                    if existing.request_digest != request_digest:
                        raise ValueError("request key was used for different inputs")
                    return {**repo._run_dict(existing), "_existing": True}
            row = WebRun(id=run_id, user_id=user_id, session_id=session_id,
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
            row = db.scalar(select(WebRun).join(ChatSessionRow).where(
                WebRun.user_id == user_id, ChatSessionRow.user_id == user_id,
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
    def list_runs(user_id: int, session_id: str | None = None, *,
                  limit: int = 50, offset: int = 0) -> list[dict]:
        with session_scope() as db:
            query = select(WebRun).join(ChatSessionRow).where(
                WebRun.user_id == user_id, ChatSessionRow.user_id == user_id,
            )
            if session_id is not None:
                query = query.where(WebRun.session_id == session_id)
            rows = db.scalars(query.order_by(desc(WebRun.created_at))
                              .limit(min(max(limit, 1), 100)).offset(max(offset, 0))).all()
            return [repo._run_dict(row) for row in rows]

    @staticmethod
    def run_storage(user_id: int, run_id: str) -> dict | None:
        with session_scope() as db:
            row = repo._owned_run(db, user_id, run_id)
            return {"session_id": row.session_id, "layout": row.workspace_layout} if row is not None else None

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
            # Serialize sequence allocation and the status change, including
            # events emitted from nested Skill threads.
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
        layout = result["metadata"].get("_storage_layout", "legacy")
        result["metadata"] = {key: value for key, value in result["metadata"].items() if not key.startswith("_")}
        if internal:
            result["storage_name"] = row.storage_name
            result["storage_layout"] = layout
        return result

    @staticmethod
    def create_artifact(user_id: int, run_id: str, *, artifact_id: str,
                        filename: str, content_type: str, kind: str,
                        size_bytes: int, sha256: str, storage_name: str,
                        metadata: dict, allow_finished: bool = False, storage_layout="legacy",
                        resources: list[dict] | None = None) -> dict:
        if storage_layout not in {"legacy", "session"}:
            raise ValueError("invalid artifact storage layout")
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            run = repo._owned_run(db, user_id, run_id)
            if run is None or not (run.status in {"running", "waiting_approval"}
                    if not allow_finished else repo._run_dict(run)["editable"]):
                raise ValueError("run is not accepting artifacts")
            candidates = db.scalars(select(Artifact).where(
                Artifact.run_id == run_id, Artifact.filename == filename, Artifact.sha256 == sha256,
            )).all()
            existing = next((item for item in candidates if json.loads(item.metadata_json).get("bundle_sha256") == metadata.get("bundle_sha256")), None)
            if existing is not None:
                return repo._artifact_dict(existing, run)
            if len(resources or []) > 20 or resources and kind != "viz":
                raise ValueError("invalid artifact resources")
            count = db.scalar(select(func.count(Artifact.id)).where(Artifact.run_id == run_id)) or 0
            if count >= 50:
                raise ValueError("a run can publish at most 50 artifacts")
            row = Artifact(id=artifact_id, run_id=run_id, filename=filename,
                           content_type=content_type, kind=kind, size_bytes=size_bytes,
                           sha256=sha256, storage_name=storage_name,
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
        return select(ArtifactResource, Artifact, WebRun).join(Artifact, ArtifactResource.artifact_id == Artifact.id).join(
            WebRun, Artifact.run_id == WebRun.id).join(ChatSessionRow, WebRun.session_id == ChatSessionRow.id).where(
            Artifact.id == artifact_id, WebRun.user_id == user_id, ChatSessionRow.user_id == user_id)

    @staticmethod
    def _resource_dict(resource, artifact, run, *, internal=False):
        result = {key: getattr(resource, key) for key in ("filename", "content_type", "kind", "size_bytes", "sha256")}
        result.update(asset_id=resource.id, artifact_id=artifact.id, run_id=run.id, session_id=run.session_id)
        if internal:
            result.update(storage_name=resource.storage_name,
                storage_layout=json.loads(artifact.metadata_json).get("_storage_layout", "legacy"))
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
            row = db.execute(select(Artifact, WebRun).join(WebRun).join(ChatSessionRow).where(
                Artifact.id == artifact_id, WebRun.user_id == user_id, ChatSessionRow.user_id == user_id)).first()
            if row is None:
                return None
            metadata = json.loads(row[0].metadata_json)
            document = metadata.get("_viz_document")
            return {"document": document, "sha256": row[0].sha256, "bundle_sha256": metadata["bundle_sha256"]} if document is not None else None

    @staticmethod
    def list_artifacts(user_id: int, *, session_id: str | None = None,
                       run_id: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
        with session_scope() as db:
            query = select(Artifact, WebRun).join(WebRun).join(ChatSessionRow).where(
                WebRun.user_id == user_id, ChatSessionRow.user_id == user_id,
            )
            if session_id is not None:
                query = query.where(WebRun.session_id == session_id)
            if run_id is not None:
                query = query.where(Artifact.run_id == run_id)
            rows = db.execute(query.order_by(desc(Artifact.created_at))
                              .limit(min(max(limit, 1), 100)).offset(max(offset, 0))).all()
            return [repo._artifact_dict(artifact, run) for artifact, run in rows]

    @staticmethod
    def get_artifact(user_id: int, artifact_id: str, *, internal: bool = False) -> dict | None:
        with session_scope() as db:
            row = db.execute(select(Artifact, WebRun).join(WebRun).join(ChatSessionRow).where(
                Artifact.id == artifact_id, WebRun.user_id == user_id, ChatSessionRow.user_id == user_id,
            )).first()
            return repo._artifact_dict(row[0], row[1], internal=internal) if row else None

    # ── Pending Approvals (ContinuationToken) ──────────────────────────

    @staticmethod
    def _approval_dict(row: PendingApproval) -> dict:
        return {
            "id": row.id,
            "continuation_token": row.continuation_token,
            "session_id": row.session_id,
            "user_id": row.user_id,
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
        user_id: int,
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
            user_id=user_id,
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
            owner = db.scalar(select(ChatSessionRow.user_id).where(ChatSessionRow.id == session_id))
            if owner != user_id:
                raise ValueError("Approval session is not owned by this user")
            if run_id is not None:
                run = db.get(WebRun, run_id)
                if not run or run.user_id != user_id or run.session_id != session_id or run.status not in {"queued", "running", "waiting_approval"}:
                    raise ValueError("Approval run is not active in this session")
            db.add(row)
            db.flush()
            return repo._approval_dict(row)

    @staticmethod
    def get_pending_approval(approval_id: str, user_id: int | None = None) -> dict | None:
        with session_scope() as db:
            query = select(PendingApproval).where(PendingApproval.id == approval_id)
            if user_id is not None:
                query = query.where(PendingApproval.user_id == user_id)
            row = db.scalar(query)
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
        # One SQL compare-and-set, not SELECT followed by a racy ORM write.
        # Callers must honor False; a decided DB row is not an execution permit.
        with session_scope() as db:
            query = update(PendingApproval).where(
                PendingApproval.id == approval_id, PendingApproval.status == "pending",
                PendingApproval.expires_at > time.time(),
            )
            if user_id is not None:
                query = query.where(PendingApproval.user_id == user_id)
            if session_id is not None:
                query = query.where(PendingApproval.session_id == session_id)
            if continuation_token is not None:
                query = query.where(PendingApproval.continuation_token == continuation_token)
            if run_id is not None:
                query = query.where(PendingApproval.run_id == run_id,
                    PendingApproval.run_id.in_(select(WebRun.id).where(
                        WebRun.id == run_id, WebRun.user_id == PendingApproval.user_id,
                        WebRun.session_id == PendingApproval.session_id,
                        WebRun.status.in_(("queued", "running", "waiting_approval")))))
            result = db.execute(query.values(**values))
            return result.rowcount == 1

    @staticmethod
    def finish_pending_approval(user_id: int, session_id: str, run_id: str,
                                approval_id: str | None = None, *, status: str) -> bool:
        """Close audit records when a native waiter expires or leaves its run."""
        if status not in {"expired", "cancelled", "interrupted"}:
            raise ValueError("Invalid terminal approval status")
        with session_scope() as db:
            query = update(PendingApproval).where(
                PendingApproval.user_id == user_id, PendingApproval.session_id == session_id,
                PendingApproval.run_id == run_id, PendingApproval.status == "pending")
            if approval_id is not None:
                query = query.where(PendingApproval.id == approval_id)
            result = db.execute(query.values(status=status, decided_at=time.time()))
            return result.rowcount > 0

    @staticmethod
    def list_pending_approvals(user_id: int, *, session_id: str | None = None, status: str = "pending") -> list[dict]:
        with session_scope() as db:
            query = select(PendingApproval).where(PendingApproval.user_id == user_id)
            if session_id is not None:
                query = query.where(PendingApproval.session_id == session_id)
            if status:
                query = query.where(PendingApproval.status == status)
            if status == "pending":
                query = query.where(PendingApproval.expires_at > time.time())
            rows = db.scalars(query.order_by(desc(PendingApproval.created_at)).limit(100)).all()
            return [repo._approval_dict(r) for r in rows]
