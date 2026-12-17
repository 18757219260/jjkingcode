"""Owned map quotes registered with two immutable, read-only session inputs."""
from __future__ import annotations

import hashlib
import os
import re
import uuid

from pydantic import ValidationError

from jjkingcode.common.media import MediaError
from . import db
from .artifact_preview import _json, validate_geojson
from .file_paths import asset_name, asset_parts
from .gis_runtime import validate_map_topology
from .map_protocol import (
    MAX_MAP_BYTES,
    MAX_MAP_FEATURES,
    MAX_MAP_VERTICES,
    MapPacketCreate,
    MapPacketDetail,
    MapPacketInfo,
    MapSnapshot,
    canonical_map_json,
)
from .protocol import FileReference, MapContextRef
from .session_files import MAX_SESSION_INPUTS, SessionFiles
from .uploads import UploadService
from .workspace import Workspace


def _aoi_filename(label: str, existing_names: set[str] | None = None) -> str:
    """Turn a user-visible map selection label into a unique safe .geojson filename."""
    clean = (label or "").strip()
    clean = re.sub(r"\.(?:geo)?json$", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" ._")
    if not clean or clean == "地图范围":
        stem = "aoi"
    else:
        stem = clean[:60].rstrip(" ._") or "aoi"
    used = existing_names or set()
    candidate = f"{stem}.geojson"
    if candidate.casefold() not in used:
        return candidate
    suffix = 2
    while f"{stem}_{suffix}.geojson".casefold() in used:
        suffix += 1
    return f"{stem}_{suffix}.geojson"


class MapPackets:
    def __init__(self, workspace=None):
        self.workspace = workspace or Workspace()
        self.files = SessionFiles(self.workspace)
        self.uploads = UploadService(workspace=self.workspace)

    @staticmethod
    def info(row) -> MapPacketInfo:
        return MapPacketInfo(reference=MapContextRef(packet_id=row["id"], sha256=row["sha256"]),
            session_id=row["session_id"], label=row["label"], feature_count=row["feature_count"],
            vertex_count=row["vertex_count"], size_bytes=row["size_bytes"], created_at=row["created_at"],
            packet_file=FileReference(kind="data", id=row["id"], sha256=row["sha256"]),
            aoi_file=FileReference(kind="data", id=row["aoi_asset_id"], sha256=row["aoi_sha256"]))

    def _read_asset(self, sid, identifier, expected, filename=None, *, expected_role=None):
        metadata, source = self.uploads.open_asset(identifier)
        with source:
            role_ok = True
            if expected_role == "aoi":
                meta_dict = metadata.metadata if isinstance(metadata.metadata, dict) else {}
                meta_role = meta_dict.get("role")
                name_ok = metadata.filename.lower().endswith(".geojson") and (meta_role is None or meta_role == "aoi")
                role_ok = name_ok
            else:
                name_ok = metadata.filename == filename
            if metadata.scope != "input" or metadata.session_id != sid or not name_ok or not role_ok \
                    or metadata.sha256 != expected or metadata.size_bytes > MAX_MAP_BYTES:
                raise MediaError("地图输入版本或归属不一致", code="map_packet_changed", status=409)
            data = source.read(MAX_MAP_BYTES + 1)
        if len(data) != metadata.size_bytes or hashlib.sha256(data).hexdigest() != expected:
            raise MediaError("地图输入内容已变化", code="map_packet_changed", status=409)
        return data

    def read(self, sid, reference: MapContextRef) -> MapPacketDetail:
        row = db.repo.get_map_packet(sid, reference.packet_id)
        if row is None:
            raise MediaError("当前会话的地图引用不存在", code="map_packet_not_found", status=404)
        if row["sha256"] != reference.sha256:
            raise MediaError("地图引用版本不一致", code="map_packet_changed", status=409)
        packet = self._read_asset(sid, row["id"], row["sha256"], "packet.json")
        aoi = self._read_asset(sid, row["aoi_asset_id"], row["aoi_sha256"], expected_role="aoi")
        try:
            snapshot = MapSnapshot.model_validate(_json(packet))
        except ValidationError as exc:
            raise MediaError("地图输入声明无效", code="map_packet_changed", status=409) from exc
        stats = validate_geojson(snapshot.features, max_features=MAX_MAP_FEATURES, max_vertices=MAX_MAP_VERTICES)
        expected_fcount = stats["feature_count"] or (
            len(snapshot.parcel_selection_ref.parcel_uids) if snapshot.parcel_selection_ref else 0
        )
        if aoi != canonical_map_json(snapshot.features) or row["size_bytes"] != len(packet) + len(aoi) \
                or row["feature_count"] != expected_fcount or row["vertex_count"] != stats["vertex_count"]:
            raise MediaError("地图快照与AOI不一致", code="map_packet_changed", status=409)
        return MapPacketDetail(packet=self.info(row), snapshot=snapshot)

    def _existing(self, sid, key, checksum):
        row = db.repo.find_map_packet_request(sid, key)
        if row is None:
            return None
        if row["sha256"] != checksum:
            raise MediaError("请求编号已用于不同地图快照", code="map_packet_conflict", status=409)
        return self.read(sid, self.info(row).reference).packet

    def create(self, sid: str, command: MapPacketCreate) -> MapPacketInfo:
        if db.repo.get_session(sid) is None:
            raise MediaError("地图所属会话不存在", status=404)
        packet = canonical_map_json(command.snapshot.model_dump(mode="python"))
        aoi = canonical_map_json(command.snapshot.features)
        checksum = hashlib.sha256(packet).hexdigest()
        existing = self._existing(sid, command.request_key, checksum)
        if existing is not None:
            return existing
        # Validation must not hold the global upload quota lock while a worker runs.
        # Replay reads only the saved quote, never mutable sources or a provider.
        self.files.references(command.snapshot.source_refs)
        validate_map_topology(command.snapshot.features)
        self.files.ensure(sid)
        with self.uploads._lock("quota"), self.workspace._lock("session_" + sid):
            existing = self._existing(sid, command.request_key, checksum)
            if existing is not None:
                return existing
            usage = db.repo.session_input_usage(sid)
            total = len(packet) + len(aoi)
            if usage["files"] + 2 > MAX_SESSION_INPUTS or db.repo.data_asset_usage() + total > self.uploads.user_asset_bytes:
                raise MediaError("地图输入或用户资料存储配额不足", code="input_quota", status=413)
            identifier, aoi_id = uuid.uuid4().hex, uuid.uuid4().hex
            existing_assets = db.repo.list_data_assets(sid, scope="input", limit=1000)
            existing_names = {
                str(item.get("filename") or "").casefold()
                for item in existing_assets
                if item.get("filename")
            }
            aoi_filename = _aoi_filename(command.snapshot.label, existing_names=existing_names)
            stats = validate_geojson(command.snapshot.features, max_features=MAX_MAP_FEATURES, max_vertices=MAX_MAP_VERTICES)
            eff_fcount = stats["feature_count"] or (
                len(command.snapshot.parcel_selection_ref.parcel_uids) if command.snapshot.parcel_selection_ref else 0
            )
            values = {"id": identifier, "request_key": command.request_key, "sha256": checksum,
                      "aoi_asset_id": aoi_id, "aoi_sha256": hashlib.sha256(aoi).hexdigest(),
                      "label": command.snapshot.label, "feature_count": eff_fcount,
                      "vertex_count": stats["vertex_count"], "size_bytes": total}
            assets = [{"id": identifier, "filename": "packet.json", "content_type": "application/json",
                       "size_bytes": len(packet), "sha256": checksum,
                       "metadata": {"purpose": "map_packet", "packet_id": identifier, "role": "packet"}},
                      {"id": aoi_id, "filename": aoi_filename, "content_type": "application/geo+json",
                       "size_bytes": len(aoi), "sha256": values["aoi_sha256"],
                       "metadata": {"purpose": "map_packet", "packet_id": identifier, "role": "aoi", "label": command.snapshot.label}}]
            _, directory = self.workspace._directory(asset_parts(sid, "input"))
            temporary, staged, keep = [], [], False
            try:
                if hasattr(os, "fstatvfs"):
                    disk = os.fstatvfs(directory)
                    reserved = 2 * sum(item["bytes"] for item in db.repo.upload_usage().values())
                    if disk.f_bavail * disk.f_frsize < total + reserved + 16 * 1024 * 1024:
                        raise MediaError("地图快照磁盘空间不足", code="input_quota", status=507)
                for asset, data in zip(assets, (packet, aoi)):
                    name = asset_name(asset["id"], asset["filename"], "input")
                    scratch = ".map-" + uuid.uuid4().hex
                    descriptor = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=directory)
                    temporary.append(scratch)
                    with os.fdopen(descriptor, "wb") as output:
                        output.write(data)
                        output.flush()
                        os.fchmod(output.fileno(), 0o400)
                        os.fsync(output.fileno())
                    os.link(scratch, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                    staged.append(name)
                    os.unlink(scratch, dir_fd=directory)
                os.fsync(directory)
                try:
                    row = db.repo.create_map_packet(sid, values, assets)
                except ValueError as exc:
                    raise MediaError(str(exc), code="map_packet_conflict", status=409) from exc
                keep = row["id"] == identifier
            finally:
                try:
                    for name in temporary + ([] if keep else staged):
                        try:
                            os.unlink(name, dir_fd=directory)
                        except FileNotFoundError:
                            pass
                    os.fsync(directory)
                finally:
                    os.close(directory)
        return self.read(sid, self.info(row).reference).packet

    def inputs(self, sid, reference: MapContextRef, *, cancelled=None) -> list[dict]:
        detail = self.read(sid, reference)
        if callable(cancelled) and cancelled():
            raise MediaError("任务已停止，未交付地图输入", code="input_cancelled", status=409)
        result = []
        for ref, role in ((detail.packet.packet_file, "map_packet"), (detail.packet.aoi_file, "map_aoi")):
            asset = self.files.pin(sid, ref, cancelled=cancelled)
            result.append({**{key: asset[key] for key in ("id", "filename", "path", "sha256", "size_bytes", "content_type")}, "role": role})
        return result
