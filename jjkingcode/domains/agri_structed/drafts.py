"""Private, restart-safe review snapshots; these are not business records."""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import json
import os
import sqlite3

from .storage import SQLiteStore, encode
from .validation import RecordError


def expired(preview):
    return dt.datetime.fromisoformat(preview["expires_at"]) <= dt.datetime.now(dt.timezone.utc)


class DraftStore:
    """Keep one candidate per user/session; serialize replacement and confirmation."""

    def __init__(self, store=None):
        self.path = (store or SQLiteStore()).base_dir / "review_drafts.sqlite3"

    def current(self, uid, sid):
        if not self.path.is_file():
            return None
        with self._connection(read_only=True) as db:
            return self._current(db, uid, sid)

    @contextmanager
    def _connection(self, *, read_only=False):
        if not read_only:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
            os.close(fd)
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro" if read_only else str(self.path),
                             uri=read_only, timeout=10, isolation_level=None)
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _current(db, uid, sid):
        row = db.execute("SELECT body FROM review_drafts WHERE user_id=? AND session_id=?", (uid, sid)).fetchone() \
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_drafts'").fetchone() else None
        return json.loads(row[0]) if row else None

    @contextmanager
    def locked(self, uid, sid):
        """Keep a confirmation pinned to its current version until commit returns."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS review_drafts (
                user_id TEXT NOT NULL, session_id TEXT NOT NULL, expires_at TEXT NOT NULL,
                body TEXT NOT NULL, PRIMARY KEY (user_id, session_id))""")
            yield db, self._current(db, uid, sid)
            db.commit()

    def replace(self, uid, sid, preview, *, previous_id, inherited=False):
        with self.locked(uid, sid) as (db, current):
            if (current["id"] if current else None) != previous_id or inherited and (
                    expired(current) or SQLiteStore().saved_draft(uid, sid, previous_id)):
                raise RecordError("已有更新的预览，请重新核对", code="preview_changed", status=409)
            if len(body := encode(preview).encode()) > 512 * 1024:
                raise RecordError("农事草稿过大，请拆分记录", code="input_too_large", status=413)
            db.execute("DELETE FROM review_drafts WHERE expires_at<=?", (dt.datetime.now(dt.timezone.utc).isoformat(),))
            db.execute("""INSERT INTO review_drafts(user_id,session_id,expires_at,body) VALUES(?,?,?,?)
                ON CONFLICT(user_id,session_id) DO UPDATE SET expires_at=excluded.expires_at,body=excluded.body""",
                       (uid, sid, preview["expires_at"], body.decode()))

    def restore(self, uid, sid, preview: dict | None) -> bool:
        """Restore or clear a session's review draft during rollback."""
        if not self.path.is_file() and (preview is None or expired(preview)):
            return False
        with self.locked(uid, sid) as (db, current):
            if preview is None or expired(preview):
                if current is None:
                    return False
                db.execute("DELETE FROM review_drafts WHERE user_id=? AND session_id=?", (uid, sid))
                return True
            encoded = encode(preview)
            if len(encoded.encode()) > 512 * 1024:
                if current is None:
                    return False
                db.execute("DELETE FROM review_drafts WHERE user_id=? AND session_id=?", (uid, sid))
                return True
            db.execute(
                """INSERT INTO review_drafts(user_id,session_id,expires_at,body) VALUES(?,?,?,?)
                ON CONFLICT(user_id,session_id) DO UPDATE SET expires_at=excluded.expires_at,body=excluded.body""",
                (uid, sid, preview["expires_at"], encoded),
            )
            return True

    def discard(self, uid, sid, preview_id):
        if SQLiteStore().saved_draft(uid, sid, preview_id):
            raise RecordError("该农事草稿已保存入库，无法放弃", code="already_saved", status=409)
        with self.locked(uid, sid) as (db, current):
            if current is None or current.get("id") != preview_id:
                raise RecordError("待核对草稿不存在或已变更", code="preview_not_found", status=404)
            db.execute("DELETE FROM review_drafts WHERE user_id=? AND session_id=?", (uid, sid))
            return {"status": "discarded", "preview_id": preview_id}
