"""Safe direct file browsing, text editing and preview inside a registered Project root."""
from __future__ import annotations

import hashlib
import mimetypes
import os
from pathlib import Path
import stat
import uuid

from jjkingcode.common.media import IMAGE_EXTENSIONS, MediaError
from jjkingcode.common.raster_formats import classify_direct_raster_head, is_aaigrid_header, is_srtm_hgt_meta
from . import artifact_preview, db
from .file_responses import AUDIO_MIME_BY_SUFFIX
from .gis_constants import (
    CRS_IMPORT_HINT,
    DIRECT_RASTER_SUFFIXES,
    FAST_FILE_HASH_THRESHOLD,
    MAX_ASCII_DEM_BYTES,
    RASTER_SUFFIXES,
    SHP_ALL_SUFFIXES,
    TEMPORAL_RASTER_SUFFIXES,
    VECTOR_PREVIEW_SUFFIXES,
)
from .gis_runtime import run_gis_worker
from .preview_service import DOCUMENT_BYTES, IMAGE_PREVIEW_BYTES, PDF_PREVIEW_BYTES
from .run_requests import content_hash, relative_path
from .vector_formats import MAX_SOURCE_BYTES as MAX_VECTOR_BYTES
from .workspace import TEXT_EDIT_BYTES, _CREDENTIAL_NAMES


_BLOCKED_EXACT_NAMES = frozenset({
    "web_secret", "web.db", "web.db-wal", "web.db-shm", "web.db-journal",
    "agri.sqlite3", "agri.sqlite3-wal", "agri.sqlite3-shm",
})
_HIDDEN_NOISE_DIRS = frozenset({
    ".jjkingcode", "node_modules", "__pycache__", ".venv", "venv",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", ".nox",
    ".cache", ".next", ".nuxt",
})


def _is_blocked_name(name: str) -> bool:
    lower = name.lower()
    if lower in _CREDENTIAL_NAMES or lower in _BLOCKED_EXACT_NAMES:
        return True
    if lower.startswith(".env.") and not any(
        lower.endswith(suffix) for suffix in (".example", ".sample", ".template")
    ):
        return True
    if lower.endswith((".pem", ".key", ".p12", ".pfx")):
        return True
    return False


def _read_header_bytes(target: Path, limit: int = 1024) -> bytes:
    try:
        with target.open("rb") as fh:
            return fh.read(limit)
    except OSError:
        return b""


class ProjectFiles:
    @staticmethod
    def _project_root(project_id: str) -> tuple[dict, Path]:
        project = db.repo.get_project(project_id)
        if project is None:
            raise MediaError("项目不存在", code="project_not_found", status=404)
        root = Path(project["root_path"]).resolve()
        if not root.is_dir():
            raise MediaError("项目目录不存在或无法访问", code="workspace_unavailable", status=409)
        return project, root

    @staticmethod
    def _safe_target(
        root: Path,
        rel_path: str,
        *,
        allow_empty: bool = False,
        allow_missing: bool = False,
    ) -> tuple[str, Path]:
        rel = relative_path(rel_path, directory=allow_empty) if rel_path else ""
        if not rel and not allow_empty:
            raise MediaError("请指定文件路径", status=400)
        if rel:
            parts = Path(rel).parts
            if any(_is_blocked_name(part) for part in parts):
                raise MediaError("凭据、密钥和版本库内部文件不可通过工作台访问", code="workspace_path_denied", status=403)

        target = root / rel if rel else root
        # Reject symlinks along any segment inside root so links cannot escape root.
        cur = root
        for part in (Path(rel).parts if rel else ()):
            cur = cur / part
            if cur.is_symlink():
                raise MediaError("不支持通过符号链接访问项目外路径", code="workspace_path_denied", status=403)
        try:
            resolved = target.resolve() if target.exists() else (target.parent.resolve() / target.name)
        except OSError as exc:
            raise MediaError("文件路径无效", status=400) from exc
        if resolved != root and root not in resolved.parents:
            raise MediaError("文件路径超出当前项目目录", code="workspace_path_denied", status=403)
        if not allow_missing and not target.exists():
            raise MediaError("文件或目录不存在", code="file_not_found", status=404)
        return rel, resolved

    def list_dir(self, project_id: str, rel_path: str = "") -> dict:
        project, root = self._project_root(project_id)
        rel, target = self._safe_target(root, rel_path, allow_empty=True)
        if not target.is_dir():
            raise MediaError("目标路径不是目录", status=400)
        entries = []
        truncated = False
        try:
            with os.scandir(target) as it:
                for entry in it:
                    if _is_blocked_name(entry.name) or entry.name in _HIDDEN_NOISE_DIRS:
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    is_dir = stat.S_ISDIR(info.st_mode)
                    is_reg = stat.S_ISREG(info.st_mode)
                    if not (is_dir or is_reg):
                        continue
                    child_rel = f"{rel}/{entry.name}" if rel else entry.name
                    ctype = "" if is_dir else (mimetypes.guess_type(entry.name)[0] or "application/octet-stream")
                    suffix = Path(entry.name).suffix.lower()
                    editable = bool(
                        not is_dir
                        and info.st_size <= TEXT_EDIT_BYTES
                        and (
                            ctype.startswith("text/")
                            or suffix in {".md", ".txt", ".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".yaml", ".yml", ".toml", ".csv", ".sh", ".sql", ".r", ".ini", ".cfg"}
                            or entry.name in {"AGENTS.md", "CLAUDE.md", "README.md", "MEMORY.md"}
                        )
                    )
                    entries.append({
                        "name": entry.name,
                        "path": child_rel,
                        "kind": "directory" if is_dir else "file",
                        "size_bytes": None if is_dir else info.st_size,
                        "content_type": ctype,
                        "editable": editable,
                        "modified_at": info.st_mtime,
                    })
                    if len(entries) >= 500:
                        truncated = True
                        break
        except PermissionError as exc:
            raise MediaError("无权读取该目录", status=403) from exc

        entries.sort(key=lambda item: (item["kind"] != "directory", item["name"].lower()))
        return {
            "project_id": project["id"],
            "project_name": project["name"],
            "root_path": project["root_path"],
            "path": rel,
            "entries": entries,
            "truncated": truncated,
        }

    def read_file(
        self,
        project_id: str,
        rel_path: str,
        *,
        page: int = 1,
        sheet: str | None = None,
        layer: str | None = None,
        vector_tiles=None,
    ) -> dict:
        _, root = self._project_root(project_id)
        rel, target = self._safe_target(root, rel_path)
        if target.is_dir() and target.suffix.lower() == ".gdb":
            if vector_tiles is None:
                return {
                    "path": rel,
                    "name": target.name,
                    "kind": "download",
                    "content_type": "application/octet-stream",
                    "size_bytes": 0,
                    "sha256": None,
                    "editable": False,
                    "text": None,
                    "truncated": False,
                    "reason": "FileGDB 目录需要矢量瓦片服务支持；请等待地图服务就绪。",
                }
            try:
                tile_info = vector_tiles.project_info(project_id, rel, layer=layer)
            except MediaError as exc:
                return {
                    "path": rel,
                    "name": target.name,
                    "kind": "download",
                    "content_type": "application/octet-stream",
                    "size_bytes": 0,
                    "sha256": None,
                    "editable": False,
                    "text": None,
                    "truncated": False,
                    "reason": exc.message,
                }
            return {
                "path": rel,
                "name": target.name,
                "kind": "vector_tiles",
                "content_type": "application/json",
                "size_bytes": 0,
                "sha256": None,
                "editable": False,
                "text": None,
                "truncated": False,
                "reason": "",
                "vector_tile": tile_info,
            }
        if not target.is_file():
            raise MediaError("目标不是普通文件", status=400)
        st = target.stat()
        size_bytes = st.st_size
        suffix = target.suffix.lower()
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"

        if suffix in DIRECT_RASTER_SUFFIXES:
            header = _read_header_bytes(target)
            raster_driver = classify_direct_raster_head(target.name, header, size_bytes=size_bytes)
            if suffix == ".dem":
                if raster_driver is None:
                    return {
                        "path": rel,
                        "name": target.name,
                        "kind": "download",
                        "content_type": ctype,
                        "size_bytes": size_bytes,
                        "sha256": None,
                        "editable": False,
                        "text": None,
                        "truncated": False,
                        "reason": "未识别为 GeoTIFF、原生 USGSDEM 或 ASCII Grid 高程格式；可下载或交由 Agent 读取分析。",
                    }
                if raster_driver in {"USGSDEM", "AAIGrid"} and size_bytes > MAX_ASCII_DEM_BYTES:
                    return {
                        "path": rel,
                        "name": target.name,
                        "kind": "download",
                        "content_type": ctype,
                        "size_bytes": size_bytes,
                        "sha256": None,
                        "editable": False,
                        "text": None,
                        "truncated": False,
                        "reason": "文本高程文件超过 256 MiB 在线预览上限；可下载查看。",
                    }
            elif suffix == ".hgt":
                if not is_srtm_hgt_meta(target.name, size_bytes):
                    return {
                        "path": rel,
                        "name": target.name,
                        "kind": "download",
                        "content_type": ctype,
                        "size_bytes": size_bytes,
                        "sha256": None,
                        "editable": False,
                        "text": None,
                        "truncated": False,
                        "reason": "SRTM .hgt 需符合标准瓦片命名（如 N32E120.hgt）及标准字节大小；可下载查看。",
                    }
            elif suffix == ".asc":
                if is_aaigrid_header(header):
                    if size_bytes > MAX_ASCII_DEM_BYTES:
                        return {
                            "path": rel,
                            "name": target.name,
                            "kind": "download",
                            "content_type": ctype,
                            "size_bytes": size_bytes,
                            "sha256": None,
                            "editable": False,
                            "text": None,
                            "truncated": False,
                            "reason": "ASCII Grid 高程文件超过 256 MiB 在线预览上限；可下载查看。",
                        }
                else:
                    raster_driver = None
            if suffix != ".asc" or raster_driver is not None:
                if suffix == ".vrt":
                    from .raster_worker import RasterFailure, validate_safe_vrt
                    try:
                        validate_safe_vrt(target, root)
                    except (MediaError, RasterFailure) as exc:
                        return {
                            "path": rel,
                            "name": target.name,
                            "kind": "download",
                            "content_type": ctype,
                            "size_bytes": size_bytes,
                            "sha256": None,
                            "editable": False,
                            "text": None,
                            "truncated": False,
                            "reason": exc.message,
                        }
                sha = self.raster_version_digest(project_id, {
                    "path": rel,
                    "size_bytes": size_bytes,
                    "st_dev": st.st_dev,
                    "st_ino": st.st_ino,
                    "st_mtime_ns": st.st_mtime_ns,
                    "target": target,
                })
                raster_ctype = (
                    "image/jp2" if suffix == ".jp2"
                    else ("application/xml" if suffix == ".vrt"
                          else ("image/tiff" if raster_driver == "GTiff" else "application/octet-stream"))
                )
                return {
                    "path": rel,
                    "name": target.name,
                    "kind": "raster",
                    "content_type": raster_ctype,
                    "size_bytes": size_bytes,
                    "sha256": sha,
                    "editable": False,
                    "text": None,
                    "truncated": False,
                    "reason": "",
                }

        if suffix in VECTOR_PREVIEW_SUFFIXES:
            return self._read_vector_preview(
                project_id, root, rel, target, suffix, ctype, size_bytes,
                layer=layer, vector_tiles=vector_tiles,
            )

        if suffix == ".zip" and size_bytes > 0:
            import zipfile
            try:
                with zipfile.ZipFile(target) as archive:
                    names = [item.filename.lower() for item in archive.infolist() if not item.is_dir()]
            except Exception:
                names = []
            has_gdb = any(".gdb/" in name for name in names)
            has_geoparquet = any(name.endswith(".geoparquet") for name in names)
            has_vector = has_gdb or has_geoparquet or any(
                name.endswith((".shp", ".geojson", ".kml", ".gpx", ".gpkg")) for name in names
            )
            if has_vector:
                if has_gdb or has_geoparquet or size_bytes > MAX_VECTOR_BYTES:
                    if vector_tiles is not None:
                        try:
                            tile_info = vector_tiles.project_info(project_id, rel, layer=layer)
                            return {
                                "path": rel,
                                "name": target.name,
                                "kind": "vector_tiles",
                                "content_type": "application/json",
                                "size_bytes": size_bytes,
                                "sha256": None,
                                "editable": False,
                                "text": None,
                                "truncated": False,
                                "reason": "",
                                "vector_tile": tile_info,
                            }
                        except MediaError as exc:
                            msg = exc.message
                            if any(k in msg for k in ("坐标系", "CRS", ".prj", "编码")):
                                msg = f"{msg}{CRS_IMPORT_HINT}"
                            return {
                                "path": rel,
                                "name": target.name,
                                "kind": "download",
                                "content_type": ctype,
                                "size_bytes": size_bytes,
                                "sha256": None,
                                "editable": False,
                                "text": None,
                                "truncated": False,
                                "reason": msg,
                            }
                return self._read_vector_preview(
                    project_id, root, rel, target, suffix, ctype, size_bytes,
                    layer=layer, vector_tiles=vector_tiles,
                )

        if suffix in IMAGE_EXTENSIONS:
            return {
                "path": rel,
                "name": target.name,
                "kind": "image",
                "content_type": ctype,
                "size_bytes": size_bytes,
                "sha256": None,
                "editable": False,
                "text": None,
                "truncated": False,
                "reason": "",
            }

        if suffix in AUDIO_MIME_BY_SUFFIX:
            return {
                "path": rel,
                "name": target.name,
                "kind": "audio",
                "content_type": AUDIO_MIME_BY_SUFFIX[suffix],
                "size_bytes": size_bytes,
                "sha256": None,
                "editable": False,
                "text": None,
                "truncated": False,
                "reason": "",
            }

        if suffix in {".xlsx", ".xls", ".pdf", ".docx", ".pptx"}:
            doc_limit = PDF_PREVIEW_BYTES if suffix == ".pdf" else DOCUMENT_BYTES
            if size_bytes > doc_limit:
                cap_mib = doc_limit // (1024 * 1024)
                return {
                    "path": rel, "name": target.name, "kind": "download",
                    "content_type": ctype, "size_bytes": size_bytes, "sha256": None,
                    "editable": False, "text": None, "truncated": False,
                    "reason": f"文件超过 {cap_mib} MB 在线预览上限，请下载查看。",
                }
            from jjkingcode.tools.documents import preview_document
            try:
                if suffix == ".pdf":
                    doc = preview_document(target.name, page=page, sheet=sheet, file_path=target)
                else:
                    doc = preview_document(target.name, target.read_bytes(), page=page, sheet=sheet)
            except MediaError as exc:
                return {
                    "path": rel, "name": target.name, "kind": "download",
                    "content_type": ctype, "size_bytes": size_bytes, "sha256": None,
                    "editable": False, "text": None, "truncated": False, "reason": exc.message,
                }
            return {
                "path": rel, "name": target.name, "content_type": ctype,
                "size_bytes": size_bytes, "sha256": None, "editable": False,
                "text": None, **doc,
            }

        if suffix == ".parquet":
            from .vector_tiles import inspect_geoparquet_meta
            if inspect_geoparquet_meta(target) is not None and vector_tiles is not None:
                try:
                    tile_info = vector_tiles.project_info(project_id, rel, layer=layer)
                    return {
                        "path": rel,
                        "name": target.name,
                        "kind": "vector_tiles",
                        "content_type": "application/json",
                        "size_bytes": size_bytes,
                        "sha256": None,
                        "editable": False,
                        "text": None,
                        "truncated": False,
                        "reason": "",
                        "vector_tile": tile_info,
                    }
                except MediaError:
                    pass
            from jjkingcode.tools.scientific import preview_parquet_table
            try:
                doc = preview_parquet_table(file_path=target)
            except MediaError as exc:
                return {
                    "path": rel, "name": target.name, "kind": "download",
                    "content_type": ctype, "size_bytes": size_bytes, "sha256": None,
                    "editable": False, "text": None, "truncated": False, "reason": exc.message,
                }
            return {
                "path": rel, "name": target.name, "content_type": "application/vnd.apache.parquet",
                "size_bytes": size_bytes, "sha256": None, "editable": False,
                "text": None, **doc,
            }

        if suffix in TEMPORAL_RASTER_SUFFIXES:
            from jjkingcode.tools.registry import ToolOutcome
            from jjkingcode.tools.scientific import inspect_hdf5, inspect_netcdf
            from .temporal_raster import inspect_temporal_raster
            res = inspect_netcdf(target) if suffix == ".nc" else inspect_hdf5(target)
            if isinstance(res, ToolOutcome):
                return {
                    "path": rel, "name": target.name, "kind": "download",
                    "content_type": ctype, "size_bytes": size_bytes, "sha256": None,
                    "editable": False, "text": None, "truncated": False, "reason": str(res),
                }
            temporal_meta = inspect_temporal_raster(target)
            raster_capable = temporal_meta is not None
            sha = (
                self.raster_version_digest(project_id, {
                    "path": rel,
                    "size_bytes": size_bytes,
                    "st_dev": st.st_dev,
                    "st_ino": st.st_ino,
                    "st_mtime_ns": st.st_mtime_ns,
                    "target": target,
                })
                if raster_capable
                else None
            )
            encoded = res.encode("utf-8")
            return {
                "path": rel,
                "name": target.name,
                "kind": "text",
                "content_type": "application/x-netcdf" if suffix == ".nc" else "application/x-hdf5",
                "size_bytes": size_bytes,
                "sha256": sha,
                "raster_capable": raster_capable,
                "editable": False,
                "text": encoded[:artifact_preview.TEXT_BYTES].decode("utf-8", errors="ignore"),
                "truncated": len(encoded) > artifact_preview.TEXT_BYTES,
                "reason": "",
            }

        limit = TEXT_EDIT_BYTES
        if size_bytes <= limit:
            data = target.read_bytes()
            if b"\0" not in data:
                try:
                    text_val = data.decode("utf-8")
                    if suffix in {".csv", ".tsv"}:
                        doc = artifact_preview.preview("table", target.name, data)
                        return {
                            "path": rel, "name": target.name, "content_type": ctype,
                            "size_bytes": size_bytes, "sha256": hashlib.sha256(data).hexdigest(),
                            "editable": suffix == ".csv", "text": text_val, **doc,
                        }
                    return {
                        "path": rel,
                        "name": target.name,
                        "kind": "text",
                        "content_type": ctype,
                        "size_bytes": size_bytes,
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "editable": True,
                        "text": text_val,
                        "truncated": False,
                        "reason": "",
                    }
                except UnicodeDecodeError:
                    try:
                        text_val = data.decode("gb18030", errors="strict")
                        if suffix in {".csv", ".tsv"}:
                            doc = artifact_preview.preview("table", target.name, data)
                            return {
                                "path": rel, "name": target.name, "content_type": ctype,
                                "size_bytes": size_bytes, "sha256": None,
                                "editable": False, "text": text_val, **doc,
                                "reason": "文件为 GB18030 编码，当前只读预览。",
                            }
                        return {
                            "path": rel,
                            "name": target.name,
                            "kind": "text",
                            "content_type": ctype,
                            "size_bytes": size_bytes,
                            "sha256": None,
                            "editable": False,
                            "text": text_val,
                            "truncated": False,
                            "reason": "文件为 GB18030 编码，当前只读预览。",
                        }
                    except UnicodeDecodeError:
                        pass
        else:
            # Read bounded UTF-8/GB18030 prefix for large log/csv files
            with target.open("rb") as fh:
                chunk = fh.read(artifact_preview.TEXT_BYTES)
            if b"\0" not in chunk:
                try:
                    text_val = artifact_preview.decode_text_bytes(chunk, truncated=True)
                    return {
                        "path": rel, "name": target.name, "kind": "text",
                        "content_type": ctype, "size_bytes": size_bytes, "sha256": None,
                        "editable": False, "text": text_val, "truncated": True,
                        "reason": "文件超过 1 MB，仅展示前段内容（只读）。",
                    }
                except Exception:
                    pass

        return {
            "path": rel,
            "name": target.name,
            "kind": "download",
            "content_type": ctype,
            "size_bytes": size_bytes,
            "sha256": None,
            "editable": False,
            "text": None,
            "truncated": False,
            "reason": "二进制文件暂不支持文本编辑，请下载查看。",
        }

    def save_file(
        self,
        project_id: str,
        rel_path: str,
        text_content: str,
        expected_sha256: str | None = None,
        *,
        create_parents: bool = False,
    ) -> dict:
        expected_sha256 = content_hash(expected_sha256, optional=True)
        if not isinstance(text_content, str) or "\0" in text_content:
            raise MediaError("文件内容须为无 NUL 字符的 UTF-8 文本", status=400)
        try:
            data = text_content.encode("utf-8")
        except UnicodeError as exc:
            raise MediaError("文件内容不是有效 UTF-8 文本", status=400) from exc
        if len(data) > TEXT_EDIT_BYTES:
            raise MediaError("可编辑文本不能超过 1 MB", status=413)

        _, root = self._project_root(project_id)
        rel, target = self._safe_target(root, rel_path, allow_missing=True)
        if target.exists():
            if not target.is_file():
                raise MediaError("目标不是普通文件", status=400)
            st = target.stat()
            if st.st_size > TEXT_EDIT_BYTES:
                with target.open("rb") as fh:
                    head = fh.read(8192)
                if b"\0" in head:
                    raise MediaError("二进制文件不可通过文本编辑器覆盖", status=415)
                raise MediaError("现有文件超过 1 MB，不可通过文本编辑器覆盖", status=413)
            with target.open("rb") as fh:
                current = fh.read(TEXT_EDIT_BYTES + 1)
            if len(current) > TEXT_EDIT_BYTES:
                raise MediaError("现有文件超过 1 MB，不可通过文本编辑器覆盖", status=413)
            if b"\0" in current:
                raise MediaError("二进制文件不可通过文本编辑器覆盖", status=415)
            try:
                current.decode("utf-8")
            except UnicodeError as exc:
                raise MediaError("二进制文件不可通过文本编辑器覆盖", status=415) from exc
            if expected_sha256 is not None and hashlib.sha256(current).hexdigest() != expected_sha256:
                raise MediaError("文件已被修改，请刷新后重试", code="file_version_conflict", status=409)
        elif create_parents:
            target.parent.mkdir(parents=True, exist_ok=True)
        elif not target.parent.is_dir():
            raise MediaError("父目录不存在", status=404)

        tmp = target.parent / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return {
            "path": rel,
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
            "saved": True,
        }

    def read_image_png(self, project_id: str, rel_path: str) -> bytes:
        _, root = self._project_root(project_id)
        _, target = self._safe_target(root, rel_path)
        if not target.is_file():
            raise MediaError("文件不存在", status=404)
        if target.stat().st_size > IMAGE_PREVIEW_BYTES:
            raise MediaError("图片超过安全预览大小上限（32 MB）", status=413)
        data = target.read_bytes()
        _, kind, _ = artifact_preview.describe(target.name, data)
        if kind != "image":
            raise MediaError("此文件不支持图片预览", status=415)
        from jjkingcode.tools.file import normalize_image
        return normalize_image(data, allowed_formats={"PNG", "JPEG", "WEBP", "GIF", "BMP"})

    def render_pdf_page_png(self, project_id: str, rel_path: str, *, page: int = 1, dpi: int = 150) -> bytes:
        _, root = self._project_root(project_id)
        meta = self.stat_raw_in_root(root, rel_path)
        target = meta["target"]
        if target.suffix.lower() != ".pdf":
            raise MediaError("此文件不是 PDF", status=415)
        if meta["size_bytes"] > PDF_PREVIEW_BYTES:
            raise MediaError("PDF超过32MB在线预览上限", code="document_too_large", status=413)
        sha = self.raster_version_digest(project_id, meta)
        from jjkingcode.tools.documents import render_pdf_page_png
        return render_pdf_page_png(target.name, page=page, dpi=dpi, sha256=sha, file_path=target)

    def open_audio(self, project_id: str, rel_path: str):
        _, root = self._project_root(project_id)
        meta = self.stat_raw_in_root(root, rel_path)
        target = meta["target"]
        suffix = target.suffix.lower()
        if suffix not in AUDIO_MIME_BY_SUFFIX:
            raise MediaError("此文件不是可播放音频", status=415)
        sha = self.raster_version_digest(project_id, meta)
        return {
            "filename": target.name,
            "size_bytes": meta["size_bytes"],
            "sha256": sha,
            "media_type": AUDIO_MIME_BY_SUFFIX[suffix],
        }, target.open("rb")

    @staticmethod
    def stat_raw_in_root(root: Path, rel_path: str) -> dict:
        """Validate path inside an already-resolved project root without hitting SQLite."""
        rel, target = ProjectFiles._safe_target(root, rel_path)
        if not target.is_file():
            raise MediaError("文件不存在", status=404)
        st = target.stat()
        return {
            "path": rel,
            "filename": target.name,
            "size_bytes": st.st_size,
            "st_dev": st.st_dev,
            "st_ino": st.st_ino,
            "st_mtime_ns": st.st_mtime_ns,
            "target": target,
            "kind": "raster" if target.suffix.lower() in RASTER_SUFFIXES else "file",
        }

    def stat_raw(self, project_id: str, rel_path: str) -> dict:
        """Validate path & return lightweight os.stat metadata without reading file bytes."""
        _, root = self._project_root(project_id)
        return self.stat_raw_in_root(root, rel_path)

    def open_raw(self, project_id: str, rel_path: str):
        _, root = self._project_root(project_id)
        meta = self.stat_raw_in_root(root, rel_path)
        sha = self.raster_version_digest(project_id, meta)
        metadata = {
            "path": meta["path"],
            "filename": meta["filename"],
            "size_bytes": meta["size_bytes"],
            "sha256": sha,
            "kind": meta["kind"],
        }
        return metadata, meta["target"].open("rb")

    @staticmethod
    def _hash_file(target: Path) -> str:
        checksum = hashlib.sha256()
        with target.open("rb") as fh:
            while chunk := fh.read(512 * 1024):
                checksum.update(chunk)
        return checksum.hexdigest()

    @staticmethod
    def raster_version_digest(project_id: str, meta: dict) -> str:
        """Use exact SHA-256 up to threshold and fast stat digest for larger files."""
        if int(meta["size_bytes"]) <= FAST_FILE_HASH_THRESHOLD:
            return ProjectFiles._hash_file(meta["target"])
        identity = (
            f"project-stat:{project_id}:{meta['path']}:{meta['st_dev']}:"
            f"{meta['st_ino']}:{meta['size_bytes']}:{meta['st_mtime_ns']}"
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def _read_vector_preview(
        self,
        project_id: str,
        root: Path,
        rel: str,
        target: Path,
        suffix: str,
        ctype: str,
        size_bytes: int,
        *,
        layer: str | None = None,
        vector_tiles=None,
    ) -> dict:
        import base64
        max_vector_mib = max(1, MAX_VECTOR_BYTES // (1024 * 1024))

        def fallback_download(reason: str) -> dict:
            return {
                "path": rel,
                "name": target.name,
                "kind": "download",
                "content_type": ctype,
                "size_bytes": size_bytes,
                "sha256": None,
                "editable": False,
                "text": None,
                "truncated": False,
                "reason": reason,
            }

        def try_tiled(fallback_reason: str) -> dict:
            if vector_tiles is None:
                return fallback_download(fallback_reason)
            try:
                tile_info = vector_tiles.project_info(project_id, rel, layer=layer)
            except MediaError as exc:
                msg = exc.message
                if any(k in msg for k in ("坐标系", "CRS", ".prj", "编码")):
                    msg = f"{msg}{CRS_IMPORT_HINT}"
                return fallback_download(msg)
            return {
                "path": rel,
                "name": target.name,
                "kind": "vector_tiles",
                "content_type": "application/json",
                "size_bytes": size_bytes,
                "sha256": None,
                "editable": False,
                "text": None,
                "truncated": False,
                "reason": "",
                "vector_tile": tile_info,
            }

        if size_bytes <= 0:
            return fallback_download("空矢量文件无法预览。")
        if suffix == ".geoparquet":
            return try_tiled("GeoParquet 需通过矢量瓦片引擎解析。")
        if size_bytes > MAX_VECTOR_BYTES:
            return try_tiled(f"矢量文件超过 {max_vector_mib} MiB 在线预览上限，请下载或简化后查看。")

        files_payload: list[dict] = []
        if suffix == ".shp":
            stem_cf = target.stem.casefold()
            parent_rel = str(Path(rel).parent) if "/" in rel else ""
            matched_suffixes: set[str] = set()
            total = 0
            try:
                with os.scandir(target.parent) as it:
                    for entry in it:
                        ext = Path(entry.name).suffix.casefold()
                        if ext not in SHP_ALL_SUFFIXES or ext in matched_suffixes:
                            continue
                        if Path(entry.name).stem.casefold() != stem_cf:
                            continue
                        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                            continue
                        cand_rel = f"{parent_rel}/{entry.name}" if parent_rel else entry.name
                        _, cand_path = self._safe_target(root, cand_rel)
                        raw = cand_path.read_bytes()
                        total += len(raw)
                        if total > MAX_VECTOR_BYTES:
                            return try_tiled(f"Shapefile 及配套文件合计超过 {max_vector_mib} MiB 在线预览上限。")
                        matched_suffixes.add(ext)
                        files_payload.append({
                            "filename": entry.name,
                            "data": base64.b64encode(raw).decode("ascii"),
                        })
            except MediaError as exc:
                return fallback_download(exc.message)

            missing = [req for req in (".shx", ".dbf") if req not in matched_suffixes]
            if missing:
                return fallback_download(
                    f"Shapefile 缺少同目录配套文件（{' / '.join(missing)}），无法单独预览。"
                    "请将同名的 .shp/.shx/.dbf（及 .prj）放在同一目录。"
                )
        else:
            raw = target.read_bytes()
            files_payload.append({
                "filename": target.name,
                "data": base64.b64encode(raw).decode("ascii"),
            })

        try:
            result = run_gis_worker({
                "mode": "import",
                "files": files_payload,
                "crs": None,
                "override_crs": False,
                "encoding": "UTF-8",
                **({"layer": layer} if layer else {}),
            })
            stats = artifact_preview.validate_geojson(result["data"])
            return {
                "path": rel,
                "name": target.name,
                "kind": "geojson",
                "content_type": "application/geo+json",
                "size_bytes": size_bytes,
                "sha256": None,
                "editable": False,
                "text": None,
                "truncated": False,
                "reason": "",
                "data": result["data"],
                "vector_meta": {
                    "format": result.get("format"),
                    "source_crs": result.get("source_crs"),
                    "feature_count": stats["feature_count"],
                    "warnings": result.get("warnings") or [],
                    **({"layers": result["layers"]} if result.get("layers") else {}),
                    **({"selected_layer": result["selected_layer"]} if result.get("selected_layer") else {}),
                },
            }
        except MediaError as exc:
            msg = exc.message
            if exc.code == "vector_too_large" or any(k in msg for k in ("超过", "预算", "20000", "1000")):
                return try_tiled(msg)
            if any(k in msg for k in ("坐标系", "CRS", ".prj", "编码")):
                msg = f"{msg}{CRS_IMPORT_HINT}"
            return fallback_download(msg)
