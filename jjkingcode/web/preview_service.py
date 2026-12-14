"""Read an authorized immutable version before choosing a trusted renderer."""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
import zipfile

from jjkingcode.common.media import MediaError
from jjkingcode.tools.documents import (
    MAX_DOCUMENT_BYTES as DOCUMENT_BYTES,
    MAX_PDF_PREVIEW_BYTES as PDF_PREVIEW_BYTES,
)
from . import artifact_preview, db
from .artifact_preview import IMAGE_PREVIEW_BYTES
from .artifact_protocol import PREVIEW_RESPONSE
from .file_responses import AUDIO_MIME_BY_SUFFIX
from .gis_constants import (
    CRS_IMPORT_HINT,
    DIRECT_RASTER_SUFFIXES,
    SHP_SIDECAR_SUFFIXES,
    VECTOR_DOWNLOAD_SUFFIXES,
)
from .gis_runtime import run_gis_worker
from .uploads import UploadService
from .vector_formats import MAX_SOURCE_BYTES as MAX_VECTOR_BYTES
from .workspace import Workspace


def _is_geoparquet_stream(source) -> bool:
    try:
        pos = source.tell()
    except Exception:
        return False
    try:
        import pyarrow.parquet as pq
        source.seek(0)
        schema = pq.read_schema(source)
        return bool(schema.metadata and b"geo" in schema.metadata)
    except Exception:
        return False
    finally:
        try:
            source.seek(pos)
        except Exception:
            pass


class PreviewService:
    MAX_AUDIO_PREVIEW_BYTES = 128 * 1024 * 1024

    def __init__(self, workspace=None):
        self.workspace = workspace or Workspace()

    @staticmethod
    def _version(actual, expected):
        if expected is not None and actual != expected:
            raise MediaError("预览文件版本已变化，请重新选择", code="input_version_conflict", status=409)

    def artifact(self, uid, identifier, *, sha256=None, page=1, sheet=None, vector_tiles=None):
        original, source = self.workspace.open_artifact(uid, identifier)
        with source:
            self._version(original["sha256"], sha256)
            kind = original["kind"]
            size_bytes = original["size_bytes"]
            suffix = Path(original["filename"]).suffix.lower()
            too_large = False
            is_geoparquet = suffix == ".parquet" and _is_geoparquet_stream(source)
            is_vector_download = (
                (kind == "download" and suffix in VECTOR_DOWNLOAD_SUFFIXES)
                or suffix == ".geojson"
                or is_geoparquet
            )
            is_audio = kind == "audio" or suffix in AUDIO_MIME_BY_SUFFIX
            if is_audio:
                data = b""
                too_large = size_bytes > self.MAX_AUDIO_PREVIEW_BYTES
            elif is_vector_download:
                if size_bytes > MAX_VECTOR_BYTES:
                    too_large = True
                    data = b""
                else:
                    data = source.read(MAX_VECTOR_BYTES + 1)
            elif kind in {"raster", "download"}:
                data = b""
            elif suffix in {".parquet", ".nc", ".h5", ".hdf"}:
                if size_bytes > DOCUMENT_BYTES:
                    too_large = True
                    data = b""
                else:
                    data = source.read(DOCUMENT_BYTES + 1)
            elif kind in {"text", "table"}:
                data = source.read(artifact_preview.TEXT_BYTES + 1)
            elif kind in {"chart", "geojson", "json", "viz", "html"}:
                if size_bytes > artifact_preview.PREVIEW_BYTES:
                    too_large = True
                    data = b""
                else:
                    data = source.read(artifact_preview.PREVIEW_BYTES + 1)
            elif kind == "image" or suffix in artifact_preview._IMAGE_PREVIEW_SUFFIXES:
                if size_bytes > IMAGE_PREVIEW_BYTES:
                    too_large = True
                    data = b""
                else:
                    data = source.read(IMAGE_PREVIEW_BYTES + 1)
            elif suffix == ".pdf":
                if size_bytes > PDF_PREVIEW_BYTES:
                    too_large = True
                    data = b""
                else:
                    data = source.read(PDF_PREVIEW_BYTES + 1)
            elif size_bytes > DOCUMENT_BYTES:
                too_large = True
                data = b""
            else:
                data = source.read(DOCUMENT_BYTES + 1)
        record = {key: value for key, value in original.items() if key != "data"}
        asset = {key: record[key] for key in ("id", "run_id", "session_id", "filename", "content_type", "kind", "size_bytes", "sha256", "metadata")}
        if too_large:
            if is_vector_download and vector_tiles is not None:
                payload = self._try_tiled_asset(
                    uid, source_kind="artifact", asset_id=original["id"], sha256=original["sha256"],
                    filename=original["filename"], fallback_reason="文件超过在线预览预算；可下载原件。",
                    vector_tiles=vector_tiles,
                )
            else:
                payload = {"kind": "download", "reason": "文件超过在线预览预算；可下载原件。", "truncated": False}
        elif is_audio:
            asset["kind"] = "audio"
            asset["content_type"] = AUDIO_MIME_BY_SUFFIX.get(suffix, record["content_type"])
            payload = {"kind": "audio", "truncated": False}
        elif is_vector_download:
            payload = self._preview_vector_bytes(
                uid,
                filename=original["filename"],
                data=data,
                session_id=original.get("session_id"),
                source_kind="artifact",
                asset_id=original["id"],
                sha256=original["sha256"],
                vector_tiles=vector_tiles,
            )
            if payload["kind"] == "geojson":
                asset["kind"] = "geojson"
                asset["content_type"] = "application/geo+json"
            elif payload["kind"] == "vector_tiles":
                asset["kind"] = "vector_tiles"
                asset["content_type"] = "application/json"
        else:
            payload = self._payload(uid, {**asset, "source": "artifact"}, data, page=page, sheet=sheet)
        return PREVIEW_RESPONSE.validate_python({**payload, "asset": {**asset, "source": "artifact"}, "artifact": record}).model_dump(mode="json")

    def data(self, uid, identifier, *, sha256, page=1, sheet=None, vector_tiles=None):
        record, source = UploadService(workspace=self.workspace).open_asset(uid, identifier)
        with source:
            self._version(record.sha256, sha256)
            suffix = Path(record.filename).suffix.lower()
            is_geoparquet = suffix == ".parquet" and _is_geoparquet_stream(source)
            raster = suffix in DIRECT_RASTER_SUFFIXES
            audio = suffix in AUDIO_MIME_BY_SUFFIX
            vector = suffix in VECTOR_DOWNLOAD_SUFFIXES or suffix == ".geojson" or is_geoparquet
            prefix = suffix in (artifact_preview._TEXT_PREVIEW_SUFFIXES | {".csv", ".tsv"})
            doc_cap = (
                PDF_PREVIEW_BYTES
                if suffix == ".pdf"
                else IMAGE_PREVIEW_BYTES
                if suffix in artifact_preview._IMAGE_PREVIEW_SUFFIXES
                else DOCUMENT_BYTES
            )
            if suffix == ".asc":
                data = source.read(artifact_preview.TEXT_BYTES + 1)
                from jjkingcode.common.raster_formats import is_aaigrid_header
                raster = is_aaigrid_header(data)
            elif raster or audio:
                limit = 1024 if raster else 4
                data = source.read(limit)
            elif vector:
                limit = MAX_VECTOR_BYTES + 1
                data = source.read(limit) if record.size_bytes <= MAX_VECTOR_BYTES else b""
            elif prefix:
                limit = artifact_preview.TEXT_BYTES + 1
                data = source.read(limit)
            else:
                limit = doc_cap + 1
                data = source.read(limit) if record.size_bytes <= doc_cap else b""
        if audio:
            too_large = record.size_bytes > self.MAX_AUDIO_PREVIEW_BYTES
        elif suffix == ".asc" and not raster:
            too_large = record.size_bytes > artifact_preview.TEXT_BYTES
        elif raster or prefix:
            too_large = False
        elif vector:
            too_large = record.size_bytes > MAX_VECTOR_BYTES
        else:
            too_large = record.size_bytes > doc_cap
        if too_large:
            cap_mib = doc_cap // (1024 * 1024) if not (vector or audio) else (MAX_VECTOR_BYTES // (1024 * 1024) if vector else self.MAX_AUDIO_PREVIEW_BYTES // (1024 * 1024))
            fallback_reason = f"文件超过{cap_mib}MiB在线预览预算；可下载原件。"
            if vector and vector_tiles is not None:
                payload = self._try_tiled_asset(
                    uid, source_kind="data", asset_id=record.id, sha256=record.sha256,
                    filename=record.filename, fallback_reason=fallback_reason, vector_tiles=vector_tiles,
                )
                kind = payload["kind"]
                content_type = "application/json" if kind == "vector_tiles" else record.content_type
                metadata = {} if kind == "vector_tiles" else {"reason": payload.get("reason", fallback_reason)}
                asset = {"source": "data", "id": record.id, "run_id": None, "session_id": record.session_id,
                         "filename": record.filename, "content_type": content_type, "kind": kind,
                         "size_bytes": record.size_bytes, "sha256": record.sha256, "metadata": metadata}
            else:
                content_type, kind, metadata = record.content_type, "download", {"reason": fallback_reason}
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
                asset_id=record.id,
                sha256=record.sha256,
                vector_tiles=vector_tiles,
            )
            kind = payload["kind"]
            content_type = "application/geo+json" if kind == "geojson" else ("application/json" if kind == "vector_tiles" else record.content_type)
            asset = {"source": "data", "id": record.id, "run_id": None, "session_id": record.session_id,
                     "filename": record.filename, "content_type": content_type, "kind": kind,
                     "size_bytes": record.size_bytes, "sha256": record.sha256, "metadata": {}}
        else:
            content_type, kind, metadata = artifact_preview.describe(record.filename, data, size_bytes=record.size_bytes)
            asset = {"source": "data", "id": record.id, "run_id": None, "session_id": record.session_id,
                     "filename": record.filename, "content_type": content_type, "kind": kind,
                     "size_bytes": record.size_bytes, "sha256": record.sha256, "metadata": metadata}
            payload = self._payload(uid, asset, data, page=page, sheet=sheet)
        return PREVIEW_RESPONSE.validate_python({**payload, "asset": asset}).model_dump(mode="json")

    def data_pdf_page(self, uid: int, identifier: str, *, sha256: str, page: int = 1, dpi: int = 150) -> bytes:
        record, source = UploadService(workspace=self.workspace).open_asset(uid, identifier)
        with source:
            self._version(record.sha256, sha256)
            if Path(record.filename).suffix.lower() != ".pdf":
                raise MediaError("此文件不是 PDF", code="unsupported_document", status=415)
            if record.size_bytes > PDF_PREVIEW_BYTES:
                raise MediaError("PDF超过32MB在线预览上限", code="document_too_large", status=413)
            data = source.read(PDF_PREVIEW_BYTES + 1)
        from jjkingcode.tools.documents import render_pdf_page_png
        return render_pdf_page_png(record.filename, data, page=page, dpi=dpi, sha256=record.sha256)

    def artifact_pdf_page(self, uid: int, identifier: str, *, sha256: str | None = None,
                          page: int = 1, dpi: int = 150) -> bytes:
        original, source = self.workspace.open_artifact(uid, identifier)
        with source:
            self._version(original["sha256"], sha256)
            if Path(original["filename"]).suffix.lower() != ".pdf":
                raise MediaError("此文件不是 PDF", code="unsupported_document", status=415)
            if original["size_bytes"] > PDF_PREVIEW_BYTES:
                raise MediaError("PDF超过32MB在线预览上限", code="document_too_large", status=413)
            data = source.read(PDF_PREVIEW_BYTES + 1)
        from jjkingcode.tools.documents import render_pdf_page_png
        return render_pdf_page_png(original["filename"], data, page=page, dpi=dpi, sha256=original["sha256"])

    def open_audio_data(self, uid: int, identifier: str, *, sha256: str | None = None):
        record, source = UploadService(workspace=self.workspace).open_asset(uid, identifier)
        try:
            self._version(record.sha256, sha256)
            suffix = Path(record.filename).suffix.lower()
            if suffix not in AUDIO_MIME_BY_SUFFIX:
                raise MediaError("此文件不是可播放音频", code="unsupported_media", status=415)
            return {
                "filename": record.filename,
                "size_bytes": record.size_bytes,
                "sha256": record.sha256,
                "media_type": AUDIO_MIME_BY_SUFFIX[suffix],
            }, source
        except Exception:
            source.close()
            raise

    def open_audio_artifact(self, uid: int, identifier: str, *, sha256: str | None = None):
        original, source = self.workspace.open_artifact(uid, identifier)
        try:
            self._version(original["sha256"], sha256)
            suffix = Path(original["filename"]).suffix.lower()
            if suffix not in AUDIO_MIME_BY_SUFFIX:
                raise MediaError("此文件不是可播放音频", code="unsupported_media", status=415)
            return {
                "filename": original["filename"],
                "size_bytes": original["size_bytes"],
                "sha256": original["sha256"],
                "media_type": AUDIO_MIME_BY_SUFFIX[suffix],
            }, source
        except Exception:
            source.close()
            raise

    @staticmethod
    def _try_tiled_asset(
        uid: int,
        *,
        source_kind: str,
        asset_id: str | None,
        sha256: str | None,
        filename: str,
        fallback_reason: str,
        vector_tiles,
        extra_refs: list | None = None,
    ) -> dict:
        if vector_tiles is None or not asset_id or not sha256:
            return {"kind": "download", "reason": fallback_reason, "truncated": False}
        from .protocol import FileReference
        refs = [FileReference(kind="artifact" if source_kind == "artifact" else "data", id=asset_id, sha256=sha256)]
        if extra_refs:
            refs.extend(extra_refs)
        try:
            tile_info = vector_tiles.import_tiled_assets(uid, refs)
        except MediaError as exc:
            msg = exc.message
            if any(k in msg for k in ("坐标系", "CRS", ".prj", "编码")):
                msg = f"{msg}{CRS_IMPORT_HINT}"
            return {"kind": "download", "reason": msg, "truncated": False}
        return {"kind": "vector_tiles", "info": tile_info, "truncated": False}

    def _preview_vector_bytes(
        self,
        uid: int,
        *,
        filename: str,
        data: bytes,
        session_id: str | None = None,
        source_kind: str = "data",
        asset_id: str | None = None,
        sha256: str | None = None,
        vector_tiles=None,
    ) -> dict:
        suffix = Path(filename).suffix.lower()
        if suffix == ".zip":
            try:
                with zipfile.ZipFile(BytesIO(data)) as archive:
                    names = [item.filename.lower() for item in archive.infolist() if not item.is_dir()]
            except Exception:
                return {"kind": "download", "reason": "此格式仅提供下载。", "truncated": False}
            has_gdb = any(".gdb/" in name for name in names)
            has_geoparquet = any(name.endswith(".geoparquet") for name in names)
            if not has_gdb and not has_geoparquet and not any(
                name.endswith((".shp", ".geojson", ".kml", ".gpx", ".gpkg")) for name in names
            ):
                return {"kind": "download", "reason": "此压缩包不包含可预览的矢量文件，请下载查看。", "truncated": False}
            if has_gdb or has_geoparquet:
                return self._try_tiled_asset(
                    uid, source_kind=source_kind, asset_id=asset_id, sha256=sha256,
                    filename=filename, fallback_reason="压缩包包含大型矢量数据集，请通过矢量瓦片引擎预览。",
                    vector_tiles=vector_tiles,
                )

        if suffix in {".geoparquet", ".parquet"}:
            return self._try_tiled_asset(
                uid, source_kind=source_kind, asset_id=asset_id, sha256=sha256,
                filename=filename, fallback_reason="GeoParquet 需通过矢量瓦片引擎解析。",
                vector_tiles=vector_tiles,
            )

        from .protocol import FileReference
        extra_refs: list[FileReference] = []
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
            for _, cand in matched.items():
                if cand.get("id") and cand.get("sha256"):
                    extra_refs.append(FileReference(kind="data", id=cand["id"], sha256=cand["sha256"]))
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
                    return self._try_tiled_asset(
                        uid, source_kind=source_kind, asset_id=asset_id, sha256=sha256,
                        filename=filename, fallback_reason="Shapefile 套件合计超过 8 MiB 在线预览预算。",
                        vector_tiles=vector_tiles, extra_refs=extra_refs,
                    )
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
            if exc.code == "vector_too_large" or any(k in msg for k in ("超过", "预算", "20000", "1000")):
                return self._try_tiled_asset(
                    uid, source_kind=source_kind, asset_id=asset_id, sha256=sha256,
                    filename=filename, fallback_reason=msg, vector_tiles=vector_tiles, extra_refs=extra_refs,
                )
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
