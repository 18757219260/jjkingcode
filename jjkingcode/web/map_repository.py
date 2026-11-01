"""Transactional map quotes, mixed into the existing Web repository."""
from __future__ import annotations

import json
from sqlalchemy import select, text

from .models import ChatSessionRow, DataAsset, MapPacket


_FIELDS = ("id", "user_id", "session_id", "request_key", "sha256", "aoi_asset_id", "aoi_sha256",
           "label", "feature_count", "vertex_count", "size_bytes", "created_at")


def _packet(row):
    return {key: getattr(row, key) for key in _FIELDS} if row is not None else None


class MapRepository:
    @staticmethod
    def _owned_map_query(user_id, session_id):
        return select(MapPacket).join(ChatSessionRow, MapPacket.session_id == ChatSessionRow.id).where(
            MapPacket.user_id == user_id, ChatSessionRow.user_id == user_id, MapPacket.session_id == session_id)

    @staticmethod
    def get_map_packet(user_id: int, session_id: str, packet_id: str) -> dict | None:
        from .db import session_scope
        with session_scope() as db:
            return _packet(db.scalar(MapRepository._owned_map_query(user_id, session_id).where(MapPacket.id == packet_id)))

    @staticmethod
    def find_map_packet_request(user_id: int, session_id: str, request_key: str) -> dict | None:
        from .db import session_scope
        with session_scope() as db:
            return _packet(db.scalar(MapRepository._owned_map_query(user_id, session_id).where(MapPacket.request_key == request_key)))

    @staticmethod
    def create_map_packet(user_id: int, session_id: str, values: dict, assets: list[dict]) -> dict:
        from .db import session_scope
        if len(assets) != 2 or {item["id"] for item in assets} != {values["id"], values["aoi_asset_id"]}:
            raise ValueError("地图快照须同时登记声明与AOI")
        with session_scope() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            owned = db.scalar(select(ChatSessionRow.id).where(ChatSessionRow.id == session_id, ChatSessionRow.user_id == user_id))
            if owned is None:
                raise ValueError("地图所属会话已不存在")
            existing = db.scalar(MapRepository._owned_map_query(user_id, session_id).where(MapPacket.request_key == values["request_key"]))
            if existing is not None:
                if existing.sha256 != values["sha256"]:
                    raise ValueError("请求编号已用于不同地图快照")
                return _packet(existing)
            for asset in assets:
                db.add(DataAsset(id=asset["id"], user_id=user_id, session_id=session_id, scope="input",
                    filename=asset["filename"], content_type=asset["content_type"], size_bytes=asset["size_bytes"],
                    sha256=asset["sha256"], metadata_json=json.dumps(asset["metadata"], ensure_ascii=False, allow_nan=False)))
            row = MapPacket(user_id=user_id, session_id=session_id, **values)
            db.add(row)
            db.flush()
            return _packet(row)
