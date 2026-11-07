"""Persistence for resumable transfers and owned immutable input assets.

Mixed into db.repo; callers keep using the existing repository boundary.
"""
from __future__ import annotations

import json
import time

from sqlalchemy import delete, func, select

from .models import ChatSessionRow, DataAsset, UploadIntent, UploadPart


_UPLOAD_FIELDS = (
    "id", "user_id", "session_id", "request_key", "request_digest", "kind", "filename", "content_type",
    "size_bytes", "expected_sha256", "sha256", "chunk_size", "chunk_count", "asset_id", "status", "error", "created_at", "updated_at",
)


def _upload(row):
    if row is None:
        return None
    return {**{name: getattr(row, name) for name in _UPLOAD_FIELDS},
            "chunk_hashes": json.loads(row.chunk_hashes_json)}


def _asset(row):
    if row is None:
        return None
    return {**{name: getattr(row, name) for name in (
        "id", "user_id", "session_id", "filename", "content_type", "size_bytes", "sha256", "scope", "created_at")},
        "metadata": json.loads(row.metadata_json)}


class UploadRepository:
    @staticmethod
    def owned_session_ids(user_id: int, identifiers: list[str]) -> set[str]:
        from .db import session_scope
        with session_scope() as db:
            return set(db.scalars(select(ChatSessionRow.id).where(ChatSessionRow.user_id == user_id,
                ChatSessionRow.id.in_(identifiers[:501]))))

    @staticmethod
    def create_upload_intent(user_id: int, values: dict) -> dict:
        from .db import session_scope
        with session_scope() as db:
            existing = db.scalar(select(UploadIntent).where(
                UploadIntent.user_id == user_id, UploadIntent.request_key == values["request_key"]))
            if existing:
                if existing.request_digest != values["request_digest"]:
                    raise ValueError("上传请求编号已用于不同文件")
                return _upload(existing)
            session = db.scalar(select(ChatSessionRow.id).where(
                ChatSessionRow.id == values["session_id"], ChatSessionRow.user_id == user_id))
            if session is None:
                raise ValueError("上传所属会话不存在")
            row = UploadIntent(user_id=user_id, **values)
            db.add(row)
            db.flush()
            return _upload(row)

    @staticmethod
    def get_upload_intent(user_id: int, identifier: str) -> dict | None:
        from .db import session_scope
        with session_scope() as db:
            return _upload(db.scalar(select(UploadIntent).where(
                UploadIntent.id == identifier, UploadIntent.user_id == user_id)))

    @staticmethod
    def find_upload_request(user_id: int, key: str) -> dict | None:
        from .db import session_scope
        with session_scope() as db:
            return _upload(db.scalar(select(UploadIntent).where(
                UploadIntent.user_id == user_id, UploadIntent.request_key == key)))

    @staticmethod
    def list_upload_intents(user_id: int, session_id: str | None = None, *, active_only=False) -> list[dict]:
        from .db import session_scope
        with session_scope() as db:
            query = select(UploadIntent).where(UploadIntent.user_id == user_id)
            if session_id is not None:
                query = query.where(UploadIntent.session_id == session_id)
            if active_only:
                query = query.where(UploadIntent.status.in_(("uploading", "finalizing")))
            rows = db.scalars(query.order_by(UploadIntent.updated_at.desc()).limit(100))
            return [_upload(row) for row in rows]

    @staticmethod
    def upload_usage(user_id: int | None = None) -> dict:
        from .db import session_scope
        with session_scope() as db:
            query = select(UploadIntent.kind, func.count(), func.sum(UploadIntent.size_bytes)).where(
                UploadIntent.status.in_(("uploading", "finalizing")))
            if user_id is not None:
                query = query.where(UploadIntent.user_id == user_id)
            rows = db.execute(query.group_by(UploadIntent.kind))
            return {kind: {"count": count, "bytes": total or 0} for kind, count, total in rows}

    @staticmethod
    def stale_uploads(before: float) -> list[dict]:
        from .db import session_scope
        with session_scope() as db:
            rows = db.scalars(select(UploadIntent).where(
                UploadIntent.status.in_(("uploading", "finalizing")), UploadIntent.updated_at < before
            ).order_by(UploadIntent.updated_at).limit(100))
            return [_upload(row) for row in rows]

    @staticmethod
    def update_upload_intent(user_id: int, identifier: str, *, status: str | None = None,
                             error: str | None = None, sha256: str | None = None, asset_id: str | None = None):
        from .db import session_scope
        with session_scope() as db:
            row = db.scalar(select(UploadIntent).where(UploadIntent.user_id == user_id, UploadIntent.id == identifier))
            if row is None:
                return None
            if status is not None:
                row.status = status
            if error is not None:
                row.error = error
            if sha256 is not None:
                row.sha256 = sha256
            if asset_id is not None:
                row.asset_id = asset_id
            row.updated_at = time.time()
            db.flush()
            return _upload(row)

    @staticmethod
    def list_upload_parts(user_id: int, identifier: str) -> list[dict]:
        from .db import session_scope
        with session_scope() as db:
            rows = db.execute(select(UploadPart).join(UploadIntent).where(
                UploadIntent.user_id == user_id, UploadIntent.id == identifier).order_by(UploadPart.number))
            return [{"number": row.number, "size_bytes": row.size_bytes, "sha256": row.sha256} for (row,) in rows]

    @staticmethod
    def save_upload_part(user_id: int, identifier: str, number: int, size: int, sha256: str):
        from .db import session_scope
        with session_scope() as db:
            intent = db.scalar(select(UploadIntent).where(
                UploadIntent.id == identifier, UploadIntent.user_id == user_id))
            if intent is None or intent.status != "uploading":
                raise ValueError("上传状态已变化")
            row = db.get(UploadPart, (identifier, number))
            if row is None:
                db.add(UploadPart(intent_id=identifier, number=number, size_bytes=size, sha256=sha256))
            elif row.size_bytes != size or row.sha256 != sha256:
                raise ValueError("同一块已上传不同内容")
            intent.updated_at = time.time()

    @staticmethod
    def forget_upload_parts(user_id: int, identifier: str):
        from .db import session_scope
        with session_scope() as db:
            owned = db.scalar(select(UploadIntent.id).where(
                UploadIntent.user_id == user_id, UploadIntent.id == identifier))
            if owned:
                db.execute(delete(UploadPart).where(UploadPart.intent_id == identifier))

    @staticmethod
    def data_asset_usage(user_id: int | None = None) -> int:
        from .db import session_scope
        with session_scope() as db:
            query = select(func.sum(DataAsset.size_bytes))
            if user_id is not None:
                query = query.where(DataAsset.user_id == user_id)
            return db.scalar(query) or 0

    @staticmethod
    def create_data_asset(user_id: int, *, asset_id: str, session_id: str, filename: str,
                          content_type: str, size_bytes: int, sha256: str, scope="upload", metadata=None) -> dict:
        from .db import session_scope
        with session_scope() as db:
            row = db.get(DataAsset, asset_id)
            if row is not None:
                if row.user_id != user_id or row.sha256 != sha256 or row.size_bytes != size_bytes \
                        or row.session_id != session_id or row.filename != filename or row.content_type != content_type:
                    raise ValueError("数据资产编号或内容冲突")
                return _asset(row)
            row = DataAsset(id=asset_id, user_id=user_id, session_id=session_id, filename=filename,
                            content_type=content_type, size_bytes=size_bytes, sha256=sha256, scope=scope,
                            metadata_json=json.dumps(metadata or {}, ensure_ascii=False, allow_nan=False))
            db.add(row)
            db.flush()
            return _asset(row)

    @staticmethod
    def find_data_asset_by_hash(user_id: int, session_id: str, filename: str, size_bytes: int, sha256: str) -> dict | None:
        from .db import session_scope
        with session_scope() as db:
            row = db.scalar(
                select(DataAsset).where(
                    DataAsset.user_id == user_id,
                    DataAsset.session_id == session_id,
                    DataAsset.filename == filename,
                    DataAsset.size_bytes == size_bytes,
                    DataAsset.sha256 == sha256,
                ).order_by(DataAsset.created_at.desc())
            )
            return _asset(row) if row is not None else None

    @staticmethod
    def get_data_asset(user_id: int, asset_id: str) -> dict | None:
        from .db import session_scope
        with session_scope() as db:
            return _asset(db.scalar(select(DataAsset).where(DataAsset.user_id == user_id, DataAsset.id == asset_id)))

    @staticmethod
    def list_data_assets(user_id: int, session_id: str | None = None, *, limit=100, scope: str | None = None) -> list[dict]:
        from .db import session_scope
        with session_scope() as db:
            query = select(DataAsset).where(DataAsset.user_id == user_id)
            if session_id is not None:
                query = query.where(DataAsset.session_id == session_id)
            if scope is not None:
                query = query.where(DataAsset.scope == scope)
            return [_asset(row) for row in db.scalars(query.order_by(DataAsset.created_at.desc()).limit(min(max(limit, 1), 501)))]

    @staticmethod
    def find_session_input(user_id: int, session_id: str, reference: dict) -> dict | None:
        from .db import session_scope
        with session_scope() as db:
            rows = db.scalars(select(DataAsset).where(DataAsset.user_id == user_id,
                DataAsset.session_id == session_id, DataAsset.scope == "input"))
            for row in rows:
                metadata = json.loads(row.metadata_json)
                if metadata.get("source_kind") == reference["kind"] and metadata.get("source_id") == reference["id"] \
                        and metadata.get("source_sha256") == reference["sha256"]:
                    return _asset(row)
            return None

    @staticmethod
    def session_input_usage(user_id: int, session_id: str) -> dict:
        from .db import session_scope
        with session_scope() as db:
            count, size = db.execute(select(func.count(), func.sum(DataAsset.size_bytes)).where(
                DataAsset.user_id == user_id, DataAsset.session_id == session_id, DataAsset.scope == "input")).one()
            return {"files": count, "bytes": size or 0}
