"""Web 附件生命周期：认证调用者、私有文件、受限解析和外发同意。"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sqlite3
import uuid

from jjkingcode.common.media import MediaError, MediaManager
from jjkingcode.tools import documents, files
from jjkingcode.voice import qwen_asr


MAX_BYTES = 8 * 1024 * 1024
MAX_TEXT_CHARS = 32 * 1024
ALLOWED_TYPES = {
    ".txt": {"text/plain"}, ".log": {"text/plain"}, ".csv": {"text/csv", "application/vnd.ms-excel"},
    ".json": {"application/json"}, ".pdf": {"application/pdf"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
    ".png": {"image/png"}, ".jpg": {"image/jpeg"}, ".jpeg": {"image/jpeg"},
    ".webm": {"audio/webm"}, ".ogg": {"audio/ogg", "audio/opus"}, ".wav": {"audio/wav", "audio/x-wav"},
    ".mp3": {"audio/mpeg"}, ".m4a": {"audio/mp4", "audio/x-m4a"}, ".mp4": {"audio/mp4", "video/mp4"},
}


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class _Connection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def validate_attachment(filename: str, content_type: str, data: bytes) -> tuple[str, str]:
    if not isinstance(filename, str) or not filename or len(filename) > 240 or Path(filename).name != filename \
            or "\\" in filename or any(ord(char) < 32 or ord(char) == 127 for char in filename):
        raise MediaError("invalid filename", code="invalid_attachment", status=400)
    if not isinstance(content_type, str) or len(content_type) > 100:
        raise MediaError("content_type is required", code="invalid_attachment", status=400)
    suffix = Path(filename).suffix.lower()
    parts = content_type.split(";") if isinstance(content_type, str) else []
    mime = parts[0].strip().lower() if parts else ""
    if mime not in ALLOWED_TYPES.get(suffix, set()) or any(
            not part.strip().lower().startswith("codecs=") for part in parts[1:]):
        raise MediaError("unsupported attachment type", code="unsupported_attachment_type", status=400)
    if not isinstance(data, bytes) or not data:
        raise MediaError("attachment is empty", code="attachment_empty", status=400)
    if len(data) > MAX_BYTES:
        raise MediaError("附件超过8MB", code="attachment_too_large", status=413)
    return suffix, mime


class AttachmentStore:
    def __init__(self, database_path: str | Path):
        self.db_path = Path(database_path)
        self.media = MediaManager(self.db_path.parent / "attachments", MAX_BYTES)

    def _connect(self, *, readonly=False):
        path = self.db_path.resolve().as_uri() + "?mode=ro" if readonly else str(self.db_path)
        db = sqlite3.connect(path, uri=readonly, timeout=10, isolation_level=None, factory=_Connection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _initialize(self):
        self.db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.db_path.parent.chmod(0o700)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,user_id TEXT NOT NULL,session_id TEXT NOT NULL,
                filename TEXT NOT NULL,content_type TEXT NOT NULL,size INTEGER NOT NULL,
                storage_name TEXT NOT NULL UNIQUE,status TEXT NOT NULL,text TEXT,created_at TEXT NOT NULL,
                metadata TEXT NOT NULL DEFAULT '{}',processing_token TEXT)""")
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(attachments)")}
            if "metadata" not in columns:
                db.execute("ALTER TABLE attachments ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'")
            if "processing_token" not in columns:
                db.execute("ALTER TABLE attachments ADD COLUMN processing_token TEXT")
            db.commit()
        self.db_path.chmod(0o600)

    def _row(self, uid, aid):
        row = None
        if self.db_path.is_file():
            with self._connect(readonly=True) as db:
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'").fetchone()
                if exists:
                    row = db.execute("SELECT * FROM attachments WHERE id=? AND user_id=?", (aid, str(uid))).fetchone()
        if row is None:
            raise MediaError("附件不存在", code="attachment_not_found", status=404)
        result = dict(row)
        result["metadata"] = json.loads(result.get("metadata") or "{}")
        return result

    @staticmethod
    def _response(row):
        return {"attachment": {key: row[key] for key in (
            "id", "session_id", "filename", "content_type", "size", "status", "text", "metadata")}}

    def list_files(self, uid, sid=None, *, limit=501):
        if not self.db_path.is_file():
            return []
        with self._connect(readonly=True) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attachments'").fetchone():
                return []
            query = "SELECT id,session_id,filename,content_type,size,status,created_at FROM attachments WHERE user_id=?"
            values = [str(uid)]
            if sid is not None:
                query += " AND session_id=?"
                values.append(sid)
            values.append(min(max(int(limit), 1), 501))
            return [dict(row) for row in db.execute(query + " ORDER BY created_at DESC LIMIT ?", values)]

    def metadata(self, uid, aid):
        return self._response(self._row(uid, aid))

    def read(self, uid, aid):
        row = self._row(uid, aid)
        return {**self._response(row), "data": self.media.read(row["storage_name"])}

    def save(self, uid, sid, filename: str, content_type: str, data: bytes, *, _reserved_id: str | None = None):
        if not uid or not sid:
            raise MediaError("缺少用户/会话身份", code="invalid_identity", status=400)
        suffix, mime = validate_attachment(filename, content_type, data)
        text = self.media.extract_text(filename, data)
        if text is not None and len(text) > MAX_TEXT_CHARS:
            raise MediaError("附件文字超过32K字符，请拆分或作为资料文件上传", code="parse_input_too_large", status=413)
        self._initialize()
        if _reserved_id is not None:
            if str(uuid.UUID(_reserved_id)) != _reserved_id:
                raise MediaError("无效的内部附件编号", status=400)
            try:
                existing = self._row(uid, _reserved_id)
            except MediaError as exc:
                if exc.status != 404:
                    raise
            else:
                if (existing["session_id"], existing["filename"], existing["content_type"], existing["size"]) != \
                        (sid, filename, mime, len(data)) or self.media.read(existing["storage_name"]) != data:
                    raise MediaError("预留附件编号内容冲突", code="upload_conflict", status=409)
                return self._response(existing)
        aid = _reserved_id or str(uuid.uuid4())
        storage_name = aid + suffix
        try:
            path = self.media.write(storage_name, data)
        except FileExistsError:
            if _reserved_id is None or self.media.read(storage_name) != data:
                raise MediaError("附件文件已存在且内容不同", code="upload_conflict", status=409)
            path = self.media.directory / storage_name
        status = "text_extracted" if text is not None else "uploaded_pending"
        try:
            with self._connect() as db:
                db.execute("""INSERT INTO attachments(id,user_id,session_id,filename,content_type,size,storage_name,status,text,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""", (aid, str(uid), sid, filename, mime, len(data), storage_name, status, text, _now()))
        except Exception:
            path.unlink(missing_ok=True)
            raise
        if suffix in {".pdf", ".xlsx"}:
            try:
                return self.extract(uid, aid)
            except MediaError:
                pass  # Keep the original attachment and publish the processing error.
        return self.metadata(uid, aid)

    def _finish(self, uid, aid, token, text, status, metadata):
        with self._connect() as db:
            changed = db.execute("""UPDATE attachments SET text=?,status=?,metadata=?,processing_token=NULL
                WHERE id=? AND user_id=? AND processing_token=? AND status='processing'""",
                (text, status, _encode(metadata), aid, str(uid), token)).rowcount
        if not changed:
            raise MediaError("附件文字已被修改，未覆盖人工校对", code="attachment_changed", status=409)
        return self.metadata(uid, aid)

    def _process(self, uid, row, processor, process):
        if row["status"] in {"transcript_reviewed", "text_extracted", "transcribed_unreviewed", "vision_unreviewed"}:
            return self._response(row)
        self._initialize()
        token = str(uuid.uuid4())
        with self._connect() as db:
            changed = db.execute("""UPDATE attachments SET status='processing',processing_token=?
                WHERE id=? AND user_id=? AND processing_token IS NULL AND status=?""",
                (token, row["id"], str(uid), row["status"])).rowcount
        if not changed:
            raise MediaError("附件正在处理或已更新，请稍后查看", code="attachment_busy", status=409)
        metadata = {"processor": processor, "review_required": processor.startswith("cloud_"), "reviewed": False}
        try:
            result = process(self.media.read(row["storage_name"]))
            metadata.update({key: value for key, value in result.items() if key not in {"text", "status"}})
            metadata["original_text"] = result["text"]
        except Exception as exc:
            error = exc if isinstance(exc, MediaError) else MediaError("附件处理失败，原文件已保留", code="attachment_processing_failed")
            metadata.update(error.details)
            metadata.update(error=error.message, error_code=error.code, complete=False)
            partial = error.details.get("partial_text")
            status = "recognition_partial" if partial else "not_ready" if error.code.endswith("not_ready") else "processing_failed"
            self._finish(uid, row["id"], token, partial, status, metadata)
            raise error from (exc if error is not exc else None)
        return self._finish(uid, row["id"], token, result["text"], result["status"], metadata)

    def transcribe(self, uid, aid, config=None, *, cloud_consent=False):
        row = self._row(uid, aid)
        if not row["content_type"].startswith("audio/"):
            raise MediaError("该附件不是可转写的音频", code="unsupported_transcription", status=415)
        if cloud_consent is not True:
            raise MediaError("录音需发送到阿里云，请先明确同意云端转写", code="cloud_consent_required")
        if not qwen_asr.api_key(config):
            raise MediaError("请配置DashScope Key后再转写录音", code="cloud_not_configured", status=503)
        return self._process(uid, row, "cloud_asr", lambda data: qwen_asr.transcribe(row["filename"], data, config or {}))

    def extract(self, uid, aid, config=None, *, cloud_consent=False):
        row = self._row(uid, aid)
        if row["content_type"].startswith("image/"):
            if cloud_consent is not True:
                raise MediaError("图片需发送到智谱，请先明确同意云端识别", code="cloud_consent_required")
            if not files.vision_readiness(config)["configured"]:
                raise MediaError("请配置智谱Key后再识别图片", code="cloud_not_configured", status=503)
            return self._process(uid, row, "cloud_vision", lambda data: files.understand_image(data, config or {}))
        suffix = Path(row["filename"]).suffix.lower()
        if suffix not in {".pdf", ".xlsx"}:
            raise MediaError("该附件不支持文档或图片提取", code="unsupported_extraction", status=415)
        return self._process(uid, row, "pdf_local" if suffix == ".pdf" else "xlsx_local",
                             lambda data: files.extract_document(row["filename"], data))

    def set_transcript(self, uid, aid, text):
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
            raise MediaError("校对文本不能为空或超过32K字符", code="invalid_transcript", status=400)
        self._initialize()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT metadata FROM attachments WHERE id=? AND user_id=?", (aid, str(uid))).fetchone()
            if not row:
                raise MediaError("附件不存在", code="attachment_not_found", status=404)
            metadata = json.loads(row["metadata"])
            metadata["reviewed"] = True
            db.execute("""UPDATE attachments SET text=?,status='transcript_reviewed',metadata=?,processing_token=NULL
                WHERE id=? AND user_id=?""", (text.strip(), _encode(metadata), aid, str(uid)))
            db.commit()
        return self.metadata(uid, aid)

    def sources(self, uid, sid, identifiers):
        sources, texts = [], []
        for aid in dict.fromkeys(identifiers):
            row = self._row(uid, aid)
            if row["session_id"] != sid:
                raise MediaError("附件不属于当前会话", code="attachment_not_found", status=404)
            metadata = row["metadata"]
            reviewed = row["status"] == "transcript_reviewed"
            suffix = Path(row["filename"]).suffix.lower()
            is_image = row["content_type"].startswith("image/") or suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
            if not is_image:
                if metadata.get("review_required") and not reviewed:
                    raise MediaError("请先校对并保存识别文字，再作为来源", code="attachment_not_reviewed")
                if not row["text"] or row["status"] not in {"text_extracted", "transcript_reviewed"}:
                    raise MediaError("附件尚无可用文字，请先提取或手工整理", code="attachment_not_ready")
            text = row["text"] or (f"[图片附件: {row['filename']}]" if is_image else "")
            sources.append({"kind": "image" if is_image else ("transcript" if reviewed else "attachment"),
                            "raw": text,
                            "attachment_id": aid, "processor": metadata.get("processor"), "reviewed": reviewed})
            for segment in metadata.get("segments", []):
                sources.append({"kind": "attachment", "attachment_id": aid, "reviewed": reviewed,
                                "processor": metadata.get("processor"), **{key: value for key, value in segment.items()
                                if key in {"raw", "page", "sheet", "cell_range", "start_seconds", "end_seconds"}}})
            texts.append(text)
        return sources, texts

    @staticmethod
    def capabilities(config=None):
        asr = qwen_asr.readiness(config)
        vision = files.vision_readiness(config)
        pdf, xlsx = documents.available(".pdf"), documents.available(".xlsx")
        return [
            {"id": "attachment_text", "name": "文本附件", "available": True, "description": "本地读取 TXT/CSV/JSON；上传不等于理解。"},
            {"id": "pdf_xlsx", "name": "本地PDF/XLSX提取", "available": pdf and xlsx,
             "pdf_available": pdf, "xlsx_available": xlsx, "description": "受限本地解析，不上传云端；扫描PDF仍需OCR或手工整理。"},
            {"id": "asr", "name": "云端语音转写", "available": asr["available"], "configured": asr["configured"],
             "sdk_available": asr["sdk"], "ffmpeg_available": asr["ffmpeg"], "connection": "unverified",
             "description": "Qwen-Audio-3.1-ASR；需同意外发并校对。已配置不代表连接验证成功。"},
            {"id": "image_ocr", "name": "云端图片理解", "available": vision["available"], "connection": "unverified",
             "description": "GLM-4V-Flash；需同意外发并人工校对。"},
        ]
