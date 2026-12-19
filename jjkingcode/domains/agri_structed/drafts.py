"""Private, restart-safe staging DB for agronomic review drafts and spatial preview plans."""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import hmac
import json
import os
import re
from typing import Any

from .db import AgriStorageError, canonical_json, open_sqlite_connection, validate_local_db_path
from .delta import DRAFT_SCHEMA_VERSION
from .validation import RecordError

SPATIAL_PLAN_TTL_SECONDS = 24 * 3600
MAX_AGRI_DRAFT_BYTES = 512 * 1024
MAX_SPATIAL_PLAN_BYTES = 32 * 1024 * 1024


def expired(preview: dict[str, Any]) -> bool:
    return dt.datetime.fromisoformat(preview["expires_at"]) <= dt.datetime.now(dt.timezone.utc)


class DraftStore:
    """Keep one agronomic candidate per session and staged spatial plans by plan_id."""

    def __init__(self, store=None):
        if store is None:
            from .storage import SQLiteStore
            store = SQLiteStore()
        self.path = validate_local_db_path(store.base_dir / "review_drafts.sqlite3")
        self._store = store

    def _ensure_tables(self, db) -> None:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS review_drafts (
                session_id TEXT PRIMARY KEY,
                expires_at TEXT NOT NULL,
                body       TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS spatial_plans (
                plan_id    TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                digest     TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                consumed   INTEGER NOT NULL DEFAULT 0,
                body       TEXT NOT NULL
            )
            """
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_spatial_plans_session ON spatial_plans(session_id, expires_at)")

    @contextmanager
    def _connection(self, *, read_only: bool = False):
        if not read_only:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | os.O_RDWR, 0o600)
            os.close(fd)
        try:
            db = open_sqlite_connection(self.path, readonly=read_only, synchronous="NORMAL")
        except AgriStorageError as exc:
            raise RecordError(str(exc), code=exc.code, status=exc.status) from exc
        try:
            yield db
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Agronomic review drafts (1 active per session)
    # ------------------------------------------------------------------

    def current(self, sid: str) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        with self._connection(read_only=True) as db:
            return self._current(db, sid)

    @staticmethod
    def _current(db, sid: str) -> dict[str, Any] | None:
        has_tbl = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_drafts'").fetchone()
        if not has_tbl:
            return None
        row = db.execute("SELECT body FROM review_drafts WHERE session_id=?", (sid,)).fetchone()
        if not row:
            return None
        doc = json.loads(row[0])
        if not isinstance(doc, dict) or doc.get("schema_version") != DRAFT_SCHEMA_VERSION:
            return None
        return doc

    @contextmanager
    def locked(self, sid: str):
        """Keep a confirmation pinned to its current version until commit returns."""
        with self._connection() as db:
            self._ensure_tables(db)
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db, self._current(db, sid)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def replace(
        self,
        sid: str,
        preview: dict[str, Any],
        *,
        previous_id: str | None,
        previous_digest: str | None = None,
        inherited: bool = False,
    ) -> None:
        if not isinstance(preview, dict) or preview.get("schema_version") != DRAFT_SCHEMA_VERSION:
            raise RecordError("草稿结构版本无效，请重新生成预览", code="invalid_payload", status=400)
        with self.locked(sid) as (db, current):
            cur_id = current["id"] if current else None
            cur_digest = str(current.get("digest") or "") if current else None
            if cur_id != previous_id:
                raise RecordError("已有更新的预览，请重新核对", code="preview_changed", status=409)
            if current is not None and (
                not isinstance(previous_digest, str)
                or not previous_digest
                or not hmac.compare_digest(cur_digest or "", previous_digest)
            ):
                raise RecordError("草稿已被修改，请重新核对最新版本", code="preview_changed", status=409)
            if inherited and (
                current is None
                or expired(current)
                or self._store.saved_draft_receipt(sid, previous_id)
            ):
                raise RecordError("已有更新的预览，请重新核对", code="preview_changed", status=409)
            body = canonical_json(preview).encode("utf-8")
            if len(body) > MAX_AGRI_DRAFT_BYTES:
                raise RecordError("农事草稿过大，请拆分记录", code="input_too_large", status=413)
            now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
            db.execute("DELETE FROM review_drafts WHERE expires_at<=?", (now_iso,))
            db.execute(
                """
                INSERT INTO review_drafts(session_id, expires_at, body)
                VALUES (?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    expires_at = excluded.expires_at,
                    body = excluded.body
                """,
                (sid, preview["expires_at"], body.decode("utf-8")),
            )

    def restore(self, sid: str, preview: dict[str, Any] | None) -> bool:
        """Restore or clear a session's review draft during rollback."""
        invalid = (
            preview is None
            or not isinstance(preview, dict)
            or preview.get("schema_version") != DRAFT_SCHEMA_VERSION
            or expired(preview)
        )
        if not self.path.is_file() and invalid:
            return False
        with self.locked(sid) as (db, current):
            if invalid:
                if current is None:
                    return False
                db.execute("DELETE FROM review_drafts WHERE session_id=?", (sid,))
                return True
            encoded = canonical_json(preview)
            if len(encoded.encode("utf-8")) > MAX_AGRI_DRAFT_BYTES:
                if current is None:
                    return False
                db.execute("DELETE FROM review_drafts WHERE session_id=?", (sid,))
                return True
            db.execute(
                """
                INSERT INTO review_drafts(session_id, expires_at, body)
                VALUES (?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    expires_at = excluded.expires_at,
                    body = excluded.body
                """,
                (sid, preview["expires_at"], encoded),
            )
            return True

    def discard(self, sid: str, preview_id: str, *, expected_digest: str) -> dict[str, Any]:
        if not isinstance(expected_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_digest):
            raise RecordError("放弃草稿须提供精确版本摘要 expected_digest", code="invalid_payload", status=400)
        if self._store.saved_draft_receipt(sid, preview_id):
            raise RecordError("该农事草稿已保存入库，无法放弃", code="already_saved", status=409)
        with self.locked(sid) as (db, current):
            if current is None or current.get("id") != preview_id:
                raise RecordError("待核对草稿不存在或已变更", code="preview_not_found", status=404)
            if not hmac.compare_digest(str(current.get("digest") or ""), expected_digest):
                raise RecordError("草稿已被修改，请刷新核对后再放弃", code="preview_changed", status=409)
            db.execute("DELETE FROM review_drafts WHERE session_id=?", (sid,))
            return {"status": "discarded", "preview_id": preview_id}

    # ------------------------------------------------------------------
    # Spatial preview plans (ParcelImportPreview / ParcelEditPreview)
    # ------------------------------------------------------------------

    def save_spatial_plan(self, sid: str, plan: dict[str, Any]) -> dict[str, Any]:
        plan_id = str(plan["plan_id"])
        expires_at = plan.get("expires_at") or (
            dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=SPATIAL_PLAN_TTL_SECONDS)
        ).isoformat()
        stored_plan = {**plan, "session_id": sid, "expires_at": expires_at}
        encoded = canonical_json(stored_plan)
        if len(encoded.encode("utf-8")) > MAX_SPATIAL_PLAN_BYTES:
            raise RecordError("空间预演计划过大（超过 32MB），请分批导入", code="input_too_large", status=413)
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        with self._connection() as db:
            self._ensure_tables(db)
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("DELETE FROM spatial_plans WHERE expires_at <= ?", (now_iso,))
                db.execute(
                    """
                    INSERT INTO spatial_plans(plan_id, session_id, digest, expires_at, consumed, body)
                    VALUES (?, ?, ?, ?, 0, ?)
                    ON CONFLICT(plan_id) DO UPDATE SET
                        digest = excluded.digest,
                        expires_at = excluded.expires_at,
                        body = excluded.body
                    """,
                    (plan_id, sid, stored_plan["digest"], expires_at, encoded),
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return stored_plan

    def get_spatial_plan(self, plan_id: str, *, sid: str | None = None) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        with self._connection(read_only=True) as db:
            has_tbl = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='spatial_plans'").fetchone()
            if not has_tbl:
                return None
            row = db.execute("SELECT session_id, expires_at, consumed, body FROM spatial_plans WHERE plan_id = ?", (plan_id,)).fetchone()
            if row is None:
                return None
            if sid is not None and row["session_id"] and row["session_id"] != sid:
                return None
            doc = json.loads(row["body"])
            doc["_consumed"] = bool(row["consumed"])
            return doc

    def mark_spatial_plan_consumed(self, plan_id: str) -> None:
        if not self.path.is_file():
            return
        with self._connection() as db:
            self._ensure_tables(db)
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("UPDATE spatial_plans SET consumed = 1 WHERE plan_id = ?", (plan_id,))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
