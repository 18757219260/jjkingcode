"""Read an authorized immutable version before choosing a trusted renderer."""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
import zipfile

from jjkingcode.common.media import MediaError
from jjkingcode.tools.documents import MAX_DOCUMENT_BYTES as DOCUMENT_BYTES
from . import artifact_preview, db
from .artifact_protocol import PREVIEW_RESPONSE
from .gis_constants import (
    CRS_IMPORT_HINT,
    RASTER_SUFFIXES,
    SHP_SIDECAR_SUFFIXES,
    VECTOR_DOWNLOAD_SUFFIXES,
)
from .gis_runtime import run_gis_worker
from .uploads import UploadService
from .vector_formats import MAX_SOURCE_BYTES as MAX_VECTOR_BYTES
from .workspace import Workspace


class PreviewService:
    def __init__(self, workspace=None):
        self.workspace = workspace or Workspace()

    @staticmethod
    def _version(actual, expected):
        if expected is not None and actual != expected:
            raise MediaError("预览文件版本已变化，请重新选择", code="input_version_conflict", status=409)

    def artifact(self, uid, identifier, *, sha256=None, page=1, sheet=None):
        original, source = self.workspace.open_artifact(uid, identifier)
        with source:
            self._version(original["sha256"], sha256)
            kind = original["kind"]
            size_bytes = original["size_bytes"]
            suffix = Path(original["filename"]).suffix.lower()
            too_large = False
            is_vector_download = kind == "download" and suffix in VECTOR_DOWNLOAD_SUFFIXES
            if is_vector_download:
                if size_bytes > MAX_VECTOR_BYTES:
                    too_large = True
                    data = b""
                else:
                    data = source.read(MAX_VECTOR_BYTES + 1)
            elif kind in {"raster", "download"}:
                data = b""
            elif kind in {"text", "table"}:
                data = source.read(artifact_preview.TEXT_BYTES + 1)
            elif kind in {"chart", "geojson", "json", "viz", "html"}:
                if size_bytes > artifact_preview.PREVIEW_BYTES:
                    too_large = True
                    data = b""
                else:
                    data = source.read(artifact_preview.PREVIEW_BYTES + 1)
            elif size_bytes > DOCUMENT_BYTES:
                too_large = True
                data = b""
            else:
                data = source.read(DOCUMENT_BYTES + 1)
        record = {key: value for key, value in original.items() if key != "data"}
        asset = {key: record[key] for key in ("id", "run_id", "session_id", "filename", "content_type", "kind", "size_bytes", "sha256", "metadata")}
        if too_large:
            payload = {"kind": "download", "reason": "文件超过在线预览预算；可下载原件。", "truncated": False}
        elif is_vector_download:
            payload = self._preview_vector_bytes(
                uid,
                filename=original["filename"],
                data=data,
                session_id=original.get("session_id"),
                source_kind="artifact",
            )
            if payload["kind"] == "geojson":
                asset["kind"] = "geojson"
                asset["content_type"] = "application/geo+json"
        else:
            payload = self._payload(uid, {**asset, "source": "artifact"}, data, page=page, sheet=sheet)
        return PREVIEW_RESPONSE.validate_python({**payload, "asset": {**asset, "source": "artifact"}, "artifact": record}).model_dump(mode="json")

    def data(self, uid, identifier, *, sha256, page=1, sheet=None):
        record, source = UploadService(workspace=self.workspace).open_asset(uid, identifier)
        with source:
            self._version(record.sha256, sha256)
            suffix = Path(record.filename).suffix.lower()
            raster = suffix in RASTER_SUFFIXES
            vector = suffix in VECTOR_DOWNLOAD_SUFFIXES
            prefix = suffix in {".txt", ".md", ".log", ".csv", ".tsv"}
            limit = 4 if raster else (MAX_VECTOR_BYTES + 1) if vector else artifact_preview.TEXT_BYTES + 1 if prefix else DOCUMENT_BYTES + 1
            data = source.read(limit)
        too_large = (not raster and not prefix) and (
            record.size_bytes > (MAX_VECTOR_BYTES if vector else DOCUMENT_BYTES)
        )
        if too_large:
            content_type, kind, metadata = record.content_type, "download", {"reason": "文件超过8MiB在线预览预算；可下载原件。"}
            asset = {"source": "data", "id": record.id, "run_id": None, "session_id": record.session_id,
                     "filename": record.filename, "content_type": content_type, "kind": kind,
                     "size_bytes": record.size_bytes, "sha256": record.sha256, "metadata": metadata}
            payload = {"kind": "download", "reason": metadata["reason"]}
        elif vector:
            payload = self._preview_vector_bytes(
                uid,
                filename=record.filename,
                data=data,
                session_id=record.session_id,
                source_kind="data",
            )
            kind = payload["kind"]
            content_type = "application/geo+json" if kind == "geojson" else record.content_type
            asset = {"source": "data", "id": record.id, "run_id": None, "session_id": record.session_id,
                     "filename": record.filename, "content_type": content_type, "kind": kind,
                     "size_bytes": record.size_bytes, "sha256": record.sha256, "metadata": {}}
        else:
            content_type, kind, metadata = artifact_preview.describe(record.filename, data)
            asset = {"source": "data", "id": record.id, "run_id": None, "session_id": record.session_id,
                     "filename": record.filename, "content_type": content_type, "kind": kind,
                     "size_bytes": record.size_bytes, "sha256": record.sha256, "metadata": metadata}
            payload = self._payload(uid, asset, data, page=page, sheet=sheet)
        return PREVIEW_RESPONSE.validate_python({**payload, "asset": asset}).model_dump(mode="json")

    def _preview_vector_bytes(self, uid: int, *, filename: str, data: bytes, session_id: str | None = None, source_kind: str = "data") -> dict:
        suffix = Path(filename).suffix.lower()
        if suffix == ".zip":
            try:
                with zipfile.ZipFile(BytesIO(data)) as archive:
                    names = [item.filename.lower() for item in archive.infolist() if not item.is_dir()]
            except Exception:
                return {"kind": "download", "reason": "此格式仅提供下载。", "truncated": False}
            if not any(name.endswith((".shp", ".geojson", ".kml", ".gpx", ".gpkg")) for name in names):
                return {"kind": "download", "reason": "此压缩包不包含可预览的矢量文件，请下载查看。", "truncated": False}

        files = [{"filename": Path(filename).name, "data": base64.b64encode(data).decode("ascii")}]
        if suffix == ".shp":
            stem_cf = Path(filename).stem.casefold()
            matched: dict[str, dict] = {}
            if source_kind == "data" and session_id:
                candidates = db.repo.list_data_assets(uid, session_id=session_id, limit=500)
                for cand in sorted(candidates, key=lambda item: item.get("created_at", 0), reverse=True):
                    cand_name = str(cand.get("filename") or "")
                    cand_ext = Path(cand_name).suffix.casefold()
                    if cand_ext in SHP_SIDECAR_SUFFIXES and Path(cand_name).stem.casefold() == stem_cf:
                        matched.setdefault(cand_ext, cand)
            missing = [req for req in (".shx", ".dbf") if req not in matched]
            if missing:
                return {
                    "kind": "download",
                    "reason": "Shapefile 缺少同名的 .shx / .dbf 配套文件，无法单独预览；请打包为 .zip 或在地图页同时多选 .shp/.shx/.dbf/.prj 上传。",
                    "truncated": False,
                }
            total = len(data)
            uploads = UploadService(workspace=self.workspace)
            for ext, cand in matched.items():
                try:
                    _, cand_source = uploads.open_asset(uid, cand["id"])
                    with cand_source:
                        cand_bytes = cand_source.read(MAX_VECTOR_BYTES + 1)
                except MediaError:
                    if ext in {".shx", ".dbf"}:
                        return {
                            "kind": "download",
                            "reason": "Shapefile 配套文件不可用，无法在线预览；请打包为 .zip 重新上传。",
                            "truncated": False,
                        }
                    continue
                total += len(cand_bytes)
                if total > MAX_VECTOR_BYTES:
                    return {"kind": "download", "reason": "Shapefile 套件合计超过 8 MiB 在线预览预算。", "truncated": False}
                files.append({
                    "filename": f"{Path(filename).stem}{ext}",
                    "data": base64.b64encode(cand_bytes).decode("ascii"),
                })

        try:
            result = run_gis_worker({
                "mode": "import",
                "files": files,
                "crs": None,
                "override_crs": False,
                "encoding": "UTF-8",
            })
            stats = artifact_preview.validate_geojson(result["data"])
            return {
                "kind": "geojson",
                "data": result["data"],
                "metadata": {
                    **stats,
                    "source_crs": result.get("source_crs"),
                    "warnings": result.get("warnings", []),
                },
                "truncated": False,
            }
        except MediaError as exc:
            msg = exc.message
            if any(k in msg for k in ("坐标系", "CRS", ".prj", "编码")):
                msg = f"{msg}{CRS_IMPORT_HINT}"
            return {"kind": "download", "reason": msg, "truncated": False}

    def resource(self, uid, artifact_id, resource_id, *, sha256):
        metadata, source = self.workspace.open_resource(uid, artifact_id, resource_id)
        with source:
            self._version(metadata["sha256"], sha256)
            data = source.read(artifact_preview.PREVIEW_BYTES + 1) if metadata["kind"] == "geojson" else b""
        if metadata["kind"] == "geojson":
            import hashlib
            if len(data) != metadata["size_bytes"] or hashlib.sha256(data).hexdigest() != metadata["sha256"]:
                raise MediaError("资源预览版本不一致", code="artifact_changed", status=409)
        asset = {"source": "artifact", "id": metadata["asset_id"], "run_id": metadata["run_id"],
                 "session_id": metadata["session_id"], "filename": metadata["filename"],
                 "content_type": metadata["content_type"], "kind": metadata["kind"],
                 "size_bytes": metadata["size_bytes"], "sha256": metadata["sha256"], "metadata": {}}
        return PREVIEW_RESPONSE.validate_python({**self._payload(uid, asset, data, page=1, sheet=None), "asset": asset}).model_dump(mode="json")

    def _payload(self, uid, asset, data, *, page, sheet):
        kind = asset["kind"]
        if kind in {"document", "workbook"}:
            from jjkingcode.tools.documents import preview_document
            try:
                return preview_document(asset["filename"], data, page=page, sheet=sheet)
            except MediaError as exc:
                return {"kind": "download", "reason": exc.message, "truncated": False}
        if kind == "raster":
            return {"kind": "raster", "truncated": False}
        if kind == "viz":
            from .viz_service import VizService
            return VizService(self.workspace).preview(uid, asset, data)
        result = artifact_preview.preview(kind, asset["filename"], data)
        if result["kind"] == "download":
            result["reason"] = asset["metadata"].get("reason", "此格式仅提供下载。")
        return result
