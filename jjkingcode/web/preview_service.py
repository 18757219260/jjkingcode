"""Read an authorized immutable version before choosing a trusted renderer."""
from __future__ import annotations

from pathlib import Path

from jjkingcode.common.media import MediaError
from . import artifact_preview
from .artifact_protocol import PREVIEW_RESPONSE
from .uploads import UploadService
from .workspace import Workspace

DOCUMENT_BYTES = 8 * 1024 * 1024


class PreviewService:
    def __init__(self, workspace=None):
        self.workspace = workspace or Workspace()

    @staticmethod
    def _version(actual, expected):
        if expected is not None and actual != expected:
            raise MediaError("预览文件版本已变化，请重新选择", code="input_version_conflict", status=409)

    def artifact(self, uid, identifier, *, sha256=None, page=1, sheet=None):
        original = self.workspace.artifact(uid, identifier, read=True)
        self._version(original["sha256"], sha256)
        record = {key: value for key, value in original.items() if key != "data"}
        asset = {key: record[key] for key in ("id", "run_id", "session_id", "filename", "content_type", "kind", "size_bytes", "sha256", "metadata")}
        payload = self._payload(uid, {**asset, "source": "artifact"}, original["data"], page=page, sheet=sheet)
        return PREVIEW_RESPONSE.validate_python({**payload, "asset": {**asset, "source": "artifact"}, "artifact": record}).model_dump(mode="json")

    def data(self, uid, identifier, *, sha256, page=1, sheet=None):
        record, source = UploadService(workspace=self.workspace).open_asset(uid, identifier)
        with source:
            self._version(record.sha256, sha256)
            suffix = Path(record.filename).suffix.lower()
            raster = suffix in {".tif", ".tiff"}
            prefix = suffix in {".txt", ".md", ".log", ".csv", ".tsv"}
            limit = 4 if raster else artifact_preview.TEXT_BYTES + 1 if prefix else DOCUMENT_BYTES + 1
            data = source.read(limit)
        too_large = not raster and not prefix and record.size_bytes > DOCUMENT_BYTES
        if too_large:
            content_type, kind, metadata = record.content_type, "download", {"reason": "文件超过8MiB在线预览预算；可下载原件。"}
        else:
            content_type, kind, metadata = artifact_preview.describe(record.filename, data)
        asset = {"source": "data", "id": record.id, "run_id": None, "session_id": record.session_id,
                 "filename": record.filename, "content_type": content_type, "kind": kind,
                 "size_bytes": record.size_bytes, "sha256": record.sha256, "metadata": metadata}
        payload = {"kind": "download", "reason": metadata["reason"]} if too_large else self._payload(uid, asset, data, page=page, sheet=sheet)
        return PREVIEW_RESPONSE.validate_python({**payload, "asset": asset}).model_dump(mode="json")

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
