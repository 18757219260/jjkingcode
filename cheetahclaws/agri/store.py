"""Private SQLite persistence for agricultural drafts, records, and media."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class SQLiteStore:
    def __init__(self, base_dir: str | os.PathLike[str] | None = None):
        configured = base_dir or os.environ.get("CHEETAHCLAWS_AGRI_DIR")
        self.base_dir = Path(configured).expanduser() if configured else Path.home() / ".cheetahclaws" / "agri"
        self.base_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.base_dir.chmod(0o700)
        except OSError:
            pass
        self.attachments_dir = self.base_dir / "attachments"
        self.attachments_dir.mkdir(mode=0o700, exist_ok=True)
        self.db_path = self.base_dir / "agri.sqlite3"
        self._initialize()
        try:
            self.db_path.chmod(0o600)
            self.attachments_dir.chmod(0o700)
        except OSError:
            pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10, isolation_level=None,
                               factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _initialize(self) -> None:
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS plots (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                    area_mu REAL, created_at TEXT NOT NULL,
                    UNIQUE(user_id, name)
                );
                CREATE TABLE IF NOT EXISTS seasons (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, plot_id TEXT NOT NULL,
                    label TEXT NOT NULL, crop_type TEXT, version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL, UNIQUE(user_id, plot_id, label),
                    FOREIGN KEY(plot_id) REFERENCES plots(id)
                );
                CREATE TABLE IF NOT EXISTS drafts (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    plot_id TEXT NOT NULL, season_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    status TEXT NOT NULL, mode TEXT NOT NULL, data TEXT NOT NULL,
                    field_meta TEXT NOT NULL, sources TEXT NOT NULL, raw_inputs TEXT NOT NULL,
                    questions TEXT NOT NULL, errors TEXT NOT NULL, warnings TEXT NOT NULL,
                    context TEXT NOT NULL, record_id TEXT, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(plot_id) REFERENCES plots(id),
                    FOREIGN KEY(season_id) REFERENCES seasons(id)
                );
                CREATE INDEX IF NOT EXISTS drafts_owner_session ON drafts(user_id, session_id, updated_at);
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, draft_id TEXT NOT NULL UNIQUE,
                    plot_id TEXT NOT NULL, season_id TEXT NOT NULL, data TEXT NOT NULL,
                    events TEXT NOT NULL, sources TEXT NOT NULL, field_meta TEXT NOT NULL,
                    raw_inputs TEXT NOT NULL, created_at TEXT NOT NULL,
                    FOREIGN KEY(plot_id) REFERENCES plots(id),
                    FOREIGN KEY(season_id) REFERENCES seasons(id)
                );
                CREATE INDEX IF NOT EXISTS records_owner_plot ON records(user_id, plot_id, season_id);
                CREATE TABLE IF NOT EXISTS attachments (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    filename TEXT NOT NULL, content_type TEXT NOT NULL, size INTEGER NOT NULL,
                    storage_name TEXT NOT NULL UNIQUE, status TEXT NOT NULL, text TEXT,
                    created_at TEXT NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(attachments)")}
            if "metadata" not in columns:
                db.execute("ALTER TABLE attachments ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'")
            if "processing_token" not in columns:
                db.execute("ALTER TABLE attachments ADD COLUMN processing_token TEXT")
            db.commit()

    @staticmethod
    def encode(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    @staticmethod
    def decode(value: str, default: Any) -> Any:
        if not value:
            return default
        return json.loads(value)

    def ensure_context(self, user_id: str, plot_id: str | None, season_id: str | None,
                       context: dict[str, Any] | None, now: str) -> tuple[str, str]:
        context = context or {}
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if plot_id:
                plot = db.execute("SELECT id,area_mu FROM plots WHERE id=? AND user_id=?", (plot_id, user_id)).fetchone()
                if not plot:
                    raise ValueError("地块不存在或无权访问")
                requested_area = context.get("area_mu")
                if requested_area is not None and plot["area_mu"] is not None \
                        and not math.isclose(float(requested_area), float(plot["area_mu"]), rel_tol=1e-9):
                    raise ValueError("地块面积与既有档案冲突")
                if requested_area is not None and plot["area_mu"] is None:
                    db.execute("UPDATE plots SET area_mu=? WHERE id=?", (requested_area, plot_id))
            else:
                plot_name = str(context.get("plot_name") or "默认地块").strip()
                row = db.execute("SELECT id,area_mu FROM plots WHERE user_id=? AND name=?", (user_id, plot_name)).fetchone()
                if row:
                    plot_id = row["id"]
                    requested_area = context.get("area_mu")
                    if requested_area is not None and row["area_mu"] is not None \
                            and not math.isclose(float(requested_area), float(row["area_mu"]), rel_tol=1e-9):
                        raise ValueError("地块面积与既有档案冲突")
                    if requested_area is not None and row["area_mu"] is None:
                        db.execute("UPDATE plots SET area_mu=? WHERE id=?", (requested_area, plot_id))
                else:
                    plot_id = str(uuid.uuid4())
                    db.execute("INSERT INTO plots(id,user_id,name,area_mu,created_at) VALUES(?,?,?,?,?)",
                               (plot_id, user_id, plot_name, context.get("area_mu"), now))
            if season_id:
                season = db.execute("SELECT id,crop_type FROM seasons WHERE id=? AND user_id=? AND plot_id=?",
                                    (season_id, user_id, plot_id)).fetchone()
                if not season:
                    raise ValueError("作季不存在或无权访问")
                requested_crop = context.get("crop_type")
                if requested_crop and season["crop_type"] and requested_crop != season["crop_type"]:
                    raise ValueError("作季作物类型与既有档案冲突")
                if requested_crop and not season["crop_type"]:
                    db.execute("UPDATE seasons SET crop_type=? WHERE id=?", (requested_crop, season_id))
            else:
                label = str(context.get("season_label") or "未指定作季").strip()
                row = db.execute("SELECT id,crop_type FROM seasons WHERE user_id=? AND plot_id=? AND label=?",
                                 (user_id, plot_id, label)).fetchone()
                if row:
                    season_id = row["id"]
                    requested_crop = context.get("crop_type")
                    if requested_crop and row["crop_type"] and requested_crop != row["crop_type"]:
                        raise ValueError("作季作物类型与既有档案冲突")
                    if requested_crop and not row["crop_type"]:
                        db.execute("UPDATE seasons SET crop_type=? WHERE id=?", (requested_crop, season_id))
                else:
                    season_id = str(uuid.uuid4())
                    db.execute("INSERT INTO seasons(id,user_id,plot_id,label,crop_type,created_at) VALUES(?,?,?,?,?,?)",
                               (season_id, user_id, plot_id, label, context.get("crop_type"), now))
            db.commit()
        return plot_id, season_id

    def season_version(self, user_id: str, season_id: str) -> int:
        with self._connect() as db:
            row = db.execute("SELECT version FROM seasons WHERE id=? AND user_id=?", (season_id, user_id)).fetchone()
        if row is None:
            raise ValueError("作季不存在或无权访问")
        return int(row["version"])

    def insert_draft(self, row: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute("""INSERT INTO drafts(id,user_id,session_id,plot_id,season_id,revision,status,mode,
                data,field_meta,sources,raw_inputs,questions,errors,warnings,context,record_id,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                row["id"], row["user_id"], row["session_id"], row["plot_id"], row["season_id"],
                row["revision"], row["status"], row["mode"], self.encode(row["data"]),
                self.encode(row["field_meta"]), self.encode(row["sources"]), self.encode(row["raw_inputs"]),
                self.encode(row["questions"]), self.encode(row["errors"]), self.encode(row["warnings"]),
                self.encode(row["context"]), row.get("record_id"), row["created_at"], row["updated_at"]))

    def get_draft(self, user_id: str, draft_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM drafts WHERE id=? AND user_id=?", (draft_id, user_id)).fetchone()
        return self._draft_row(row) if row else None

    def list_drafts(self, user_id: str, session_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM drafts WHERE user_id=?"
        params: list[Any] = [user_id]
        if session_id is not None:
            query += " AND session_id=?"
            params.append(session_id)
        query += " AND status NOT IN ('confirmed','cancelled') ORDER BY updated_at DESC"
        with self._connect() as db:
            rows = db.execute(query, params).fetchall()
        return [self._draft_row(row) for row in rows]

    def update_draft(self, user_id: str, draft_id: str, revision: int, values: dict[str, Any], now: str) -> dict[str, Any] | None:
        fields = ("status", "mode", "data", "field_meta", "sources", "raw_inputs", "questions", "errors", "warnings", "context")
        assignments = [f"{name}=?" for name in fields] + ["revision=revision+1", "updated_at=?"]
        params = [values[name] if name in ("status", "mode") else self.encode(values[name]) for name in fields]
        params.extend([now, draft_id, user_id, revision])
        with self._connect() as db:
            cur = db.execute(f"UPDATE drafts SET {','.join(assignments)} WHERE id=? AND user_id=? AND revision=? AND status='draft'", params)
            if cur.rowcount != 1:
                return None
        return self.get_draft(user_id, draft_id)

    def confirm(self, user_id: str, draft_id: str, revision: int, record_data: dict[str, Any],
                events: list[dict[str, Any]], now: str) -> tuple[dict[str, Any] | None, str]:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM drafts WHERE id=? AND user_id=?", (draft_id, user_id)).fetchone()
            if row is None:
                db.rollback()
                return None, "missing"
            if row["status"] == "confirmed" and row["record_id"]:
                saved = db.execute("SELECT * FROM records WHERE id=? AND user_id=?", (row["record_id"], user_id)).fetchone()
                db.commit()
                return self._record_row(saved), "already_confirmed"
            if row["revision"] != revision or row["status"] != "draft":
                db.rollback()
                return None, "conflict"
            draft_data = self._draft_row(row)
            context = draft_data["context"]
            season = db.execute("SELECT version,crop_type FROM seasons WHERE id=? AND user_id=? AND plot_id=?",
                                (row["season_id"], user_id, row["plot_id"])).fetchone()
            if season is None or season["version"] != context.get("__season_version"):
                db.rollback()
                return None, "season_conflict"
            record = record_data.get("record", {})
            basic = record.get("basic_info", {}) if isinstance(record, dict) else {}
            crop_type = basic.get("crop_type") if isinstance(basic, dict) else None
            if season["crop_type"] and crop_type and season["crop_type"] != crop_type:
                db.rollback()
                return None, "season_conflict"
            plot = db.execute("SELECT area_mu FROM plots WHERE id=? AND user_id=?", (row["plot_id"], user_id)).fetchone()
            area_mu = basic.get("area_mu") if isinstance(basic, dict) else None
            if plot and plot["area_mu"] is not None and area_mu is not None \
                    and not math.isclose(float(plot["area_mu"]), float(area_mu), rel_tol=1e-9):
                db.rollback()
                return None, "season_conflict"
            if plot and plot["area_mu"] is None and area_mu is not None:
                db.execute("UPDATE plots SET area_mu=? WHERE id=? AND user_id=?", (area_mu, row["plot_id"], user_id))
            db.execute("UPDATE seasons SET version=version+1,crop_type=COALESCE(crop_type,?) WHERE id=? AND user_id=?",
                       (crop_type, row["season_id"], user_id))
            record_id = str(uuid.uuid4())
            db.execute("""INSERT INTO records(id,user_id,draft_id,plot_id,season_id,data,events,sources,field_meta,raw_inputs,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (record_id, user_id, draft_id, row["plot_id"], row["season_id"],
                self.encode(record_data), self.encode(events), self.encode(draft_data["sources"]),
                self.encode(record_data.get("field_meta", draft_data["field_meta"])),
                self.encode(draft_data["raw_inputs"]), now))
            changed = db.execute("UPDATE drafts SET status='confirmed',record_id=?,updated_at=? WHERE id=? AND user_id=? AND revision=? AND status='draft'",
                                 (record_id, now, draft_id, user_id, revision)).rowcount
            if changed != 1:
                db.rollback()
                return None, "conflict"
            db.commit()
            saved = db.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
            return self._record_row(saved), "saved"

    def list_records(self, user_id: str, plot_id: str | None = None,
                     season_id: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM records WHERE user_id=?"
        params: list[Any] = [user_id]
        if plot_id:
            query += " AND plot_id=?"
            params.append(plot_id)
        if season_id:
            query += " AND season_id=?"
            params.append(season_id)
        query += " ORDER BY created_at DESC"
        with self._connect() as db:
            rows = db.execute(query, params).fetchall()
        return [self._record_row(row) for row in rows]

    def get_record(self, user_id: str, record_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM records WHERE id=? AND user_id=?", (record_id, user_id)).fetchone()
        return self._record_row(row) if row else None

    def put_attachment(self, row: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute("""INSERT INTO attachments(id,user_id,session_id,filename,content_type,size,storage_name,status,text,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""", (row["id"], row["user_id"], row["session_id"], row["filename"],
                row["content_type"], row["size"], row["storage_name"], row["status"], row.get("text"), row["created_at"]))

    def get_attachment(self, user_id: str, attachment_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM attachments WHERE id=? AND user_id=?", (attachment_id, user_id)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["metadata"] = self.decode(result.get("metadata"), {})
        return result

    def claim_attachment(self, user_id: str, attachment_id: str, token: str,
                         expected_status: str) -> bool:
        with self._connect() as db:
            return db.execute("""UPDATE attachments SET status='processing',processing_token=?
                WHERE id=? AND user_id=? AND processing_token IS NULL AND status=?""",
                (token, attachment_id, user_id, expected_status)).rowcount == 1

    def finish_attachment(self, user_id: str, attachment_id: str, token: str,
                          text: str | None, status: str, metadata: dict) -> dict[str, Any] | None:
        with self._connect() as db:
            changed = db.execute("""UPDATE attachments SET text=?,status=?,metadata=?,processing_token=NULL
                WHERE id=? AND user_id=? AND processing_token=? AND status='processing'""",
                (text, status, self.encode(metadata), attachment_id, user_id, token)).rowcount
        return self.get_attachment(user_id, attachment_id) if changed else None

    def update_transcript(self, user_id: str, attachment_id: str, text: str, status: str) -> dict[str, Any] | None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT metadata FROM attachments WHERE id=? AND user_id=?",
                             (attachment_id, user_id)).fetchone()
            if not row:
                return None
            metadata = self.decode(row["metadata"], {})
            metadata["reviewed"] = True
            changed = db.execute("UPDATE attachments SET text=?,status=?,metadata=?,processing_token=NULL WHERE id=? AND user_id=?",
                                 (text, status, self.encode(metadata), attachment_id, user_id)).rowcount
            db.commit()
        return self.get_attachment(user_id, attachment_id) if changed else None

    def context(self, user_id: str) -> dict[str, list[dict[str, Any]]]:
        with self._connect() as db:
            plots = db.execute("SELECT id,name,area_mu FROM plots WHERE user_id=? ORDER BY name", (user_id,)).fetchall()
            seasons = db.execute("SELECT id,plot_id,label,crop_type,version FROM seasons WHERE user_id=? ORDER BY label", (user_id,)).fetchall()
        return {"plots": [dict(r) for r in plots], "seasons": [dict(r) for r in seasons]}

    @staticmethod
    def _draft_row(row: sqlite3.Row) -> dict[str, Any]:
        if row is None:
            return {}
        result = dict(row)
        for key in ("data", "field_meta", "sources", "raw_inputs", "questions", "errors", "warnings", "context"):
            result[key] = SQLiteStore.decode(result[key], {} if key in ("data", "field_meta", "context") else [])
        result["revision"] = result.pop("revision")
        return result

    @staticmethod
    def _record_row(row: sqlite3.Row) -> dict[str, Any]:
        if row is None:
            return {}
        result = dict(row)
        for key in ("data", "events", "sources", "field_meta", "raw_inputs"):
            result[key] = SQLiteStore.decode(result[key], {} if key == "data" else [])
        result["record"] = result["data"].get("record", {})
        result["context"] = result["data"].get("context", {})
        return result
