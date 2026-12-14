"""Owner-scoped metadata, tiles and pixel reads for immutable GeoTIFFs."""
from __future__ import annotations

import base64
from collections import OrderedDict
import hashlib
import json
import math
from pathlib import Path
import threading
import time

from pydantic import ValidationError

from jjkingcode.common.media import MediaError
from . import db
from .gis_constants import MAX_MAP_ZOOM, MAX_TILE_PNG_BYTES, RASTER_SUFFIXES, TEMPORAL_RASTER_SUFFIXES
from .gis_runtime import gis_dependencies, run_raster_worker
from .raster_cache import RasterCache
from .raster_protocol import RasterInfo, RasterPointInfo, RasterZonalRequest, RasterZonalResult
from .raster_worker import RasterFailure, validate_safe_vrt
from .viz_protocol import FixedRasterDisplay
from .uploads import UploadService
from .workspace import Workspace


class RasterService:
    _PROJECT_ROOT_TTL_S = 5.0

    def __init__(self, workspace: Workspace | None = None, cache: RasterCache | None = None):
        self.workspace = workspace or Workspace()
        self.cache = cache or RasterCache()
        self._hash_lock = threading.Lock()
        self._project_hashes: OrderedDict[tuple[str, str, int, int, int, int], str] = OrderedDict()
        self._project_roots: OrderedDict[str, tuple[float, Path]] = OrderedDict()

    def close(self):
        self.cache.close()

    def _metadata(self, uid, kind, asset_id, parent_id=None):
        if kind == "artifact":
            return self.workspace.artifact(uid, asset_id)
        if kind == "resource":
            self.workspace.artifact(uid, parent_id)
            metadata = db.repo.get_artifact_resource(uid, parent_id, asset_id)
            if metadata is None or metadata["artifact_id"] != parent_id:
                raise MediaError("工件资源不存在", code="artifact_not_found", status=404)
            return metadata
        if kind == "data":
            return UploadService(workspace=self.workspace).asset(uid, asset_id).model_dump()
        raise MediaError("无效的栅格资产类型", code="invalid_raster_asset", status=400)

    def _open(self, uid, kind, asset_id, parent_id, expected_sha):
        if kind == "artifact":
            metadata, source = self.workspace.open_artifact(uid, asset_id)
        elif kind == "resource":
            metadata, source = self.workspace.open_resource(uid, parent_id, asset_id)
        else:
            metadata, source = UploadService(workspace=self.workspace).open_asset(uid, asset_id)
        actual = metadata.sha256 if kind == "data" else metadata["sha256"]
        if actual != expected_sha:
            source.close()
            raise MediaError("栅格文件版本已变化", code="input_version_conflict", status=409)
        return source

    @staticmethod
    def _version(metadata, expected_sha):
        if metadata["sha256"] != expected_sha:
            raise MediaError("栅格版本与引用时不同，请重新选择", code="input_version_conflict", status=409)

    @staticmethod
    def _is_raster(kind, metadata):
        suffix = Path(metadata["filename"]).suffix.lower()
        if kind == "data":
            valid = suffix in RASTER_SUFFIXES
        elif kind == "project":
            valid = suffix in RASTER_SUFFIXES
        else:
            valid = metadata["kind"] == "raster" or suffix in RASTER_SUFFIXES
        if not valid:
            raise MediaError("指定资产不是已识别的TIFF/DEM/HGT/ASC/JP2/VRT/NetCDF/HDF5栅格", code="not_raster", status=415)
        if kind != "project" and suffix == ".vrt":
            raise MediaError("VRT 虚拟栅格依赖同目录源影像，请放在项目目录中直接打开", code="unsafe_vrt", status=422)

    @staticmethod
    def _require_rasterio():
        if not gis_dependencies()["raster"]:
            raise MediaError("当前环境缺少 rasterio，暂无法预览栅格。", code="raster_not_ready", status=503)

    def _prepare_target(
        self,
        cache_key,
        source_path: Path,
        *,
        allowed_root: Path | None = None,
        variable: str | None = None,
        time_index: int = 0,
    ) -> tuple[Path, dict | None, str | None]:
        suffix = source_path.suffix.lower()
        if suffix in TEMPORAL_RASTER_SUFFIXES:
            slice_path, temporal_meta = self.cache.get_or_build_slice(
                cache_key,
                source_path,
                variable=variable,
                time_index=time_index,
            )
            return slice_path, temporal_meta, None
        if suffix == ".vrt":
            try:
                validate_safe_vrt(source_path, allowed_root)
            except RasterFailure as exc:
                raise MediaError(exc.message, code=exc.code, status=exc.status) from exc
            return source_path, None, str(allowed_root) if allowed_root is not None else None
        if suffix in {".asc", ".dem"}:
            return source_path, None, str(allowed_root) if allowed_root is not None else None
        return source_path, None, None

    def _identity(self, uid, kind, asset_id, parent_id, metadata):
        return [uid, kind, parent_id or "", asset_id, metadata["sha256"]]

    def _info(self, uid, kind, asset_id, parent_id, sha256, *, variable: str | None = None, time_index: int = 0):
        metadata = self._metadata(uid, kind, asset_id, parent_id)
        self._version(metadata, sha256)
        self._is_raster(kind, metadata)
        self._require_rasterio()
        identity = self._identity(uid, kind, asset_id, parent_id, metadata)
        suffix = Path(metadata["filename"]).suffix.lower() or ".tif"
        with self.cache.source(identity, size_bytes=metadata["size_bytes"], sha256=sha256,
                               opener=lambda: self._open(uid, kind, asset_id, parent_id, sha256), suffix=suffix, filename=metadata["filename"]) as path:
            eff_path, temporal_meta, allowed_root_str = self._prepare_target(
                ["asset", identity],
                path,
                variable=variable,
                time_index=time_index,
            )
            payload = {"mode": "info"}
            if allowed_root_str:
                payload["allowed_root"] = allowed_root_str
            result = run_raster_worker(eff_path, payload)
            if temporal_meta is not None:
                result["driver"] = temporal_meta["driver"]
                result["temporal"] = dict(temporal_meta)
            if result.get("pixel_count", 0) > 4_000_000 and temporal_meta is None:
                self.cache.ensure_overview(
                    ["asset", identity],
                    eff_path,
                    pixels=result["pixel_count"],
                    sync=result["pixel_count"] <= 32_000_000,
                )
        try:
            return RasterInfo.model_validate({
                **result, "asset_id": asset_id, "filename": metadata["filename"], "sha256": sha256,
            }).model_dump(mode="json")
        except ValidationError as exc:
            raise MediaError("栅格元数据超出支持范围", code="invalid_raster", status=422) from exc

    def artifact(self, uid: int, asset_id: str, sha256: str, *, variable: str | None = None, time_index: int = 0) -> dict:
        return self._info(uid, "artifact", asset_id, None, sha256, variable=variable, time_index=time_index)

    def resource(self, uid: int, artifact_id: str, resource_id: str, sha256: str, *, variable: str | None = None, time_index: int = 0) -> dict:
        return self._info(uid, "resource", resource_id, artifact_id, sha256, variable=variable, time_index=time_index)

    def data(self, uid: int, asset_id: str, sha256: str, *, variable: str | None = None, time_index: int = 0) -> dict:
        return self._info(uid, "data", asset_id, None, sha256, variable=variable, time_index=time_index)

    @staticmethod
    def _rendering(mode, *, band, vmin, vmax, palette, bands, display=None, stretch=None, clip=None):
        if mode == "fixed":
            if any(value is not None for value in (band, vmin, vmax, palette, bands, stretch, clip)) or not isinstance(display, str) or len(display) > 7500:
                raise MediaError("固定显示须只提供 display 方案", code="invalid_raster_render", status=400)
            try:
                style = FixedRasterDisplay.model_validate_json(display)
            except (ValidationError, ValueError) as exc:
                raise MediaError("固定显示方案无效", code="invalid_raster_render", status=400) from exc
            return style.model_dump(mode="json", exclude_none=True)
        if display is not None:
            raise MediaError("display 仅用于固定显示模式", code="invalid_raster_render", status=400)
        if mode == "singleband":
            if stretch is not None or clip is not None:
                raise MediaError("单波段渲染参数无效", code="invalid_raster_render", status=400)
            effective_band = 1 if band is None else band
            effective_palette = "viridis" if palette is None else palette
            effective_vmin = 0.0 if vmin is None else vmin
            effective_vmax = 255.0 if vmax is None else vmax
            if bands is not None or not math.isfinite(effective_vmin) or not math.isfinite(effective_vmax) or effective_vmin >= effective_vmax \
                    or effective_palette not in {"viridis", "RdYlGn", "terrain", "hot", "gray"}:
                raise MediaError("单波段渲染参数无效", code="invalid_raster_render", status=400)
            return {"mode": mode, "band": effective_band, "range": [effective_vmin, effective_vmax], "palette": effective_palette}
        if mode == "rgb":
            if band is not None or palette is not None \
                    or not isinstance(bands, str) or len(bands) > 16:
                raise MediaError("RGB渲染参数无效", code="invalid_raster_render", status=400)
            if stretch not in {None, "native", "per_channel", "shared", "fixed"}:
                raise MediaError("RGB拉伸方式无效", code="invalid_raster_render", status=400)
            try:
                values = [int(item) for item in bands.split(",")]
            except ValueError as exc:
                raise MediaError("RGB必须指定三个不同波段", code="invalid_raster_render", status=400) from exc
            if len(values) != 3 or len(set(values)) != 3 or any(not 1 <= item <= 64 for item in values):
                raise MediaError("RGB必须指定三个不同波段", code="invalid_raster_render", status=400)
            if stretch == "fixed":
                if clip is not None or vmin is None or vmax is None or not math.isfinite(vmin) or not math.isfinite(vmax) or vmin >= vmax:
                    raise MediaError("固定范围RGB必须提供有限且递增的 vmin 和 vmax", code="invalid_raster_render", status=400)
                return {"mode": mode, "bands": values, "stretch": "fixed", "range": [float(vmin), float(vmax)]}
            if vmin is not None or vmax is not None:
                raise MediaError("仅固定范围模式接受 vmin/vmax", code="invalid_raster_render", status=400)
            if stretch == "native":
                if clip is not None:
                    raise MediaError("原生RGB模式不接受百分位裁剪参数", code="invalid_raster_render", status=400)
                return {"mode": mode, "bands": values, "stretch": "native"}
            clip_pair = None
            if clip is not None:
                if not isinstance(clip, str) or len(clip) > 16:
                    raise MediaError("RGB裁剪比例参数无效", code="invalid_raster_render", status=400)
                try:
                    parts = [float(item) for item in clip.split(",")]
                except ValueError as exc:
                    raise MediaError("RGB裁剪比例格式无效", code="invalid_raster_render", status=400) from exc
                if len(parts) != 2 or not all(math.isfinite(v) for v in parts) or not (0.0 <= parts[0] < parts[1] <= 100.0):
                    raise MediaError("RGB裁剪比例必须满足 0 <= low < high <= 100", code="invalid_raster_render", status=400)
                clip_pair = [parts[0], parts[1]]
            if stretch is None and clip_pair is None:
                return {"mode": mode, "bands": values}
            return {"mode": mode, "bands": values, "stretch": stretch or "per_channel", "clip": clip_pair or [2.0, 98.0]}
        raise MediaError("栅格渲染模式无效", code="invalid_raster_render", status=400)

    @staticmethod
    def _validate_tile_coords(z: int, x: int, y: int) -> None:
        if type(z) is not int or type(x) is not int or type(y) is not int or not 0 <= z <= MAX_MAP_ZOOM or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
            raise MediaError("瓦片坐标超出XYZ范围", code="invalid_raster_tile", status=400)

    @staticmethod
    def _decode_tile_png(result: dict) -> bytes:
        try:
            image = base64.b64decode(result["png"], validate=True)
        except (KeyError, ValueError) as exc:
            raise MediaError("栅格瓦片响应无效", code="invalid_raster", status=422) from exc
        if not image.startswith(b"\x89PNG\r\n\x1a\n") or len(image) > MAX_TILE_PNG_BYTES:
            raise MediaError("栅格瓦片响应类型或大小无效", code="invalid_raster", status=422)
        return image

    def tile(self, uid, kind, asset_id, parent_id, sha256, z, x, y, *, mode, band=None, vmin=None, vmax=None, palette=None, bands=None, display=None, datum="wgs84", variable: str | None = None, time_index: int = 0, stretch=None, clip=None):
        self._validate_tile_coords(z, x, y)
        if datum not in {"wgs84", "gcj02"}:
            raise MediaError("瓦片坐标系基准无效", code="invalid_raster_render", status=400)
        rendering = self._rendering(mode, band=band, vmin=vmin, vmax=vmax, palette=palette, bands=bands, display=display, stretch=stretch, clip=clip)
        metadata = self._metadata(uid, kind, asset_id, parent_id)
        self._version(metadata, sha256)
        self._is_raster(kind, metadata)
        self._require_rasterio()
        identity = self._identity(uid, kind, asset_id, parent_id, metadata)
        suffix = Path(metadata["filename"]).suffix.lower() or ".tif"
        is_temporal = suffix in TEMPORAL_RASTER_SUFFIXES
        ovr_path = None if is_temporal else self.cache.get_overview(["asset", identity])
        tile_key = hashlib.sha256(
            json.dumps(
                [identity, z, x, y, rendering, datum, bool(ovr_path), variable or "" if is_temporal else "", int(time_index) if is_temporal else 0],
                sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode()
        ).hexdigest()
        cached = self.cache.tile(tile_key)
        if cached is not None:
            return cached
        payload = {"mode": "tile", "z": z, "x": x, "y": y, "rendering": rendering}
        if datum != "wgs84":
            payload["datum"] = datum
        if ovr_path is not None:
            payload["overview_path"] = str(ovr_path)
        with self.cache.source(identity, size_bytes=metadata["size_bytes"], sha256=sha256,
                               opener=lambda: self._open(uid, kind, asset_id, parent_id, sha256), suffix=suffix, filename=metadata["filename"]) as path:
            eff_path, _tmeta, allowed_root_str = self._prepare_target(
                ["asset", identity],
                path,
                variable=variable,
                time_index=time_index,
            )
            if allowed_root_str:
                payload["allowed_root"] = allowed_root_str
            result = run_raster_worker(eff_path, payload)
        image = self._decode_tile_png(result)
        self.cache.save_tile(tile_key, image)
        return image

    def point(self, uid, kind, asset_id, parent_id, sha256, longitude, latitude, *, variable: str | None = None, time_index: int = 0):
        metadata = self._metadata(uid, kind, asset_id, parent_id)
        self._version(metadata, sha256)
        self._is_raster(kind, metadata)
        self._require_rasterio()
        identity = self._identity(uid, kind, asset_id, parent_id, metadata)
        suffix = Path(metadata["filename"]).suffix.lower() or ".tif"
        with self.cache.source(identity, size_bytes=metadata["size_bytes"], sha256=sha256,
                               opener=lambda: self._open(uid, kind, asset_id, parent_id, sha256), suffix=suffix, filename=metadata["filename"]) as path:
            eff_path, _tmeta, allowed_root_str = self._prepare_target(
                ["asset", identity],
                path,
                variable=variable,
                time_index=time_index,
            )
            payload = {"mode": "point", "longitude": longitude, "latitude": latitude}
            if allowed_root_str:
                payload["allowed_root"] = allowed_root_str
            result = run_raster_worker(eff_path, payload)
        try:
            return RasterPointInfo.model_validate({
                **result, "asset_id": asset_id, "filename": metadata["filename"], "sha256": sha256,
                "longitude": longitude, "latitude": latitude,
            }).model_dump(mode="json")
        except ValidationError as exc:
            raise MediaError("栅格像元响应超出支持范围", code="invalid_raster", status=422) from exc

    def zonal(self, uid, kind, asset_id, parent_id, sha256, body: RasterZonalRequest) -> dict:
        metadata = self._metadata(uid, kind, asset_id, parent_id)
        self._version(metadata, sha256)
        self._is_raster(kind, metadata)
        self._require_rasterio()
        identity = self._identity(uid, kind, asset_id, parent_id, metadata)
        suffix = Path(metadata["filename"]).suffix.lower() or ".tif"
        with self.cache.source(identity, size_bytes=metadata["size_bytes"], sha256=sha256,
                               opener=lambda: self._open(uid, kind, asset_id, parent_id, sha256), suffix=suffix, filename=metadata["filename"]) as path:
            eff_path, temporal_meta, allowed_root_str = self._prepare_target(
                ["asset", identity],
                path,
                variable=body.variable,
                time_index=body.time_index,
            )
            payload = {
                "mode": "zonal",
                "geometry": body.geometry,
                "all_touched": body.all_touched,
            }
            if body.bands is not None:
                payload["bands"] = body.bands
            if allowed_root_str:
                payload["allowed_root"] = allowed_root_str
            result = run_raster_worker(eff_path, payload)
        try:
            return RasterZonalResult.model_validate({
                **result,
                "asset_id": asset_id,
                "filename": metadata["filename"],
                "sha256": sha256,
                "variable": temporal_meta["selected_variable"] if temporal_meta else None,
                "time_label": temporal_meta["selected_time_label"] if temporal_meta else None,
            }).model_dump(mode="json")
        except ValidationError as exc:
            raise MediaError("区域统计响应超出支持范围", code="invalid_raster", status=422) from exc

    def _project_root(self, project_id: str) -> Path:
        from .project_files import ProjectFiles
        now = time.monotonic()
        with self._hash_lock:
            cached = self._project_roots.get(project_id)
            if cached is not None:
                ts, cached_root = cached
                if now - ts <= self._PROJECT_ROOT_TTL_S and cached_root.is_dir():
                    self._project_roots.move_to_end(project_id)
                    return cached_root
                self._project_roots.pop(project_id, None)
        _, root = ProjectFiles._project_root(project_id)
        with self._hash_lock:
            self._project_roots[project_id] = (time.monotonic(), root)
            if len(self._project_roots) > 64:
                self._project_roots.popitem(last=False)
        return root

    def _project_stat_and_fingerprint(self, project_id: str, rel_path: str):
        from .project_files import ProjectFiles
        root = self._project_root(project_id)
        meta = ProjectFiles.stat_raw_in_root(root, rel_path)
        self._is_raster("project", meta)
        fp = (
            project_id,
            meta["path"],
            meta["st_dev"],
            meta["st_ino"],
            meta["size_bytes"],
            meta["st_mtime_ns"],
        )
        return root, meta, fp

    def _resolve_project_sha(self, project_id: str, meta: dict, fp: tuple[str, str, int, int, int, int]) -> str:
        from .project_files import ProjectFiles
        with self._hash_lock:
            cached = self._project_hashes.get(fp)
            if cached is not None:
                self._project_hashes.move_to_end(fp)
                return cached
        sha256 = ProjectFiles.raster_version_digest(project_id, meta)
        with self._hash_lock:
            self._project_hashes[fp] = sha256
            if len(self._project_hashes) > 256:
                self._project_hashes.popitem(last=False)
        return sha256

    def project_info(self, project_id: str, rel_path: str, *, variable: str | None = None, time_index: int = 0) -> dict:
        self._require_rasterio()
        root, meta, fp = self._project_stat_and_fingerprint(project_id, rel_path)
        sha256 = self._resolve_project_sha(project_id, meta, fp)
        eff_path, temporal_meta, allowed_root_str = self._prepare_target(
            ["project", list(fp)],
            meta["target"],
            allowed_root=root,
            variable=variable,
            time_index=time_index,
        )
        # Read validated local project rasters in-place (zero-copy) so multi-GB rasters open immediately.
        payload = {"mode": "info"}
        if allowed_root_str:
            payload["allowed_root"] = allowed_root_str
        result = run_raster_worker(eff_path, payload)
        if temporal_meta is not None:
            result["driver"] = temporal_meta["driver"]
            result["temporal"] = dict(temporal_meta)
        if result.get("pixel_count", 0) > 4_000_000 and temporal_meta is None:
            self.cache.ensure_overview(
                ["project", list(fp)],
                eff_path,
                pixels=result["pixel_count"],
                sync=result["pixel_count"] <= 32_000_000,
            )
        try:
            return RasterInfo.model_validate({
                **result, "asset_id": project_id, "filename": meta["filename"], "sha256": sha256,
            }).model_dump(mode="json")
        except ValidationError as exc:
            raise MediaError("栅格元数据超出支持范围", code="invalid_raster", status=422) from exc

    def project_tile(self, project_id: str, rel_path: str, z: int, x: int, y: int, *,
                     mode, band=None, vmin=None, vmax=None, palette=None, bands=None, display=None, datum="wgs84",
                     variable: str | None = None, time_index: int = 0, stretch=None, clip=None) -> bytes:
        self._validate_tile_coords(z, x, y)
        if datum not in {"wgs84", "gcj02"}:
            raise MediaError("瓦片坐标系基准无效", code="invalid_raster_render", status=400)
        rendering = self._rendering(mode, band=band, vmin=vmin, vmax=vmax, palette=palette, bands=bands, display=display, stretch=stretch, clip=clip)
        self._require_rasterio()
        root, meta, fp = self._project_stat_and_fingerprint(project_id, rel_path)
        is_temporal = meta["target"].suffix.lower() in TEMPORAL_RASTER_SUFFIXES
        ovr_path = None if is_temporal else self.cache.get_overview(["project", list(fp)])
        stat_tile_key = hashlib.sha256(
            json.dumps(
                ["project_stat", list(fp), z, x, y, rendering, datum, bool(ovr_path), variable or "" if is_temporal else "", int(time_index) if is_temporal else 0],
                sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode()
        ).hexdigest()
        cached = self.cache.tile(stat_tile_key)
        if cached is not None:
            return cached
        eff_path, _tmeta, allowed_root_str = self._prepare_target(
            ["project", list(fp)],
            meta["target"],
            allowed_root=root,
            variable=variable,
            time_index=time_index,
        )
        payload = {"mode": "tile", "z": z, "x": x, "y": y, "rendering": rendering}
        if datum != "wgs84":
            payload["datum"] = datum
        if ovr_path is not None:
            payload["overview_path"] = str(ovr_path)
        if allowed_root_str:
            payload["allowed_root"] = allowed_root_str
        result = run_raster_worker(eff_path, payload)
        image = self._decode_tile_png(result)
        self.cache.save_tile(stat_tile_key, image)
        if not is_temporal and ovr_path is None:
            self.cache.ensure_overview(["project", list(fp)], eff_path, pixels=5_000_000, sync=False)
        return image

    def project_overview_status(self, project_id: str, rel_path: str) -> dict[str, bool]:
        self._require_rasterio()
        _root, meta, fp = self._project_stat_and_fingerprint(project_id, rel_path)
        if meta["target"].suffix.lower() in TEMPORAL_RASTER_SUFFIXES:
            return {"building": False, "ready": True}
        return self.cache.overview_status(["project", list(fp)])

    def overview_status(self, uid: int, kind: str, asset_id: str, parent_id: str | None, sha256: str) -> dict[str, bool]:
        metadata = self._metadata(uid, kind, asset_id, parent_id)
        self._version(metadata, sha256)
        self._is_raster(kind, metadata)
        self._require_rasterio()
        suffix = Path(metadata["filename"]).suffix.lower()
        if suffix in TEMPORAL_RASTER_SUFFIXES:
            return {"building": False, "ready": True}
        identity = self._identity(uid, kind, asset_id, parent_id, metadata)
        return self.cache.overview_status(["asset", identity])

    def project_point(self, project_id: str, rel_path: str, longitude: float, latitude: float, *, variable: str | None = None, time_index: int = 0) -> dict:
        self._require_rasterio()
        root, meta, fp = self._project_stat_and_fingerprint(project_id, rel_path)
        sha256 = self._resolve_project_sha(project_id, meta, fp)
        eff_path, _tmeta, allowed_root_str = self._prepare_target(
            ["project", list(fp)],
            meta["target"],
            allowed_root=root,
            variable=variable,
            time_index=time_index,
        )
        payload = {"mode": "point", "longitude": longitude, "latitude": latitude}
        if allowed_root_str:
            payload["allowed_root"] = allowed_root_str
        result = run_raster_worker(eff_path, payload)
        try:
            return RasterPointInfo.model_validate({
                **result, "asset_id": project_id, "filename": meta["filename"], "sha256": sha256,
                "longitude": longitude, "latitude": latitude,
            }).model_dump(mode="json")
        except ValidationError as exc:
            raise MediaError("栅格像元响应超出支持范围", code="invalid_raster", status=422) from exc

    def project_zonal(self, project_id: str, rel_path: str, body: RasterZonalRequest) -> dict:
        self._require_rasterio()
        root, meta, fp = self._project_stat_and_fingerprint(project_id, rel_path)
        sha256 = self._resolve_project_sha(project_id, meta, fp)
        eff_path, temporal_meta, allowed_root_str = self._prepare_target(
            ["project", list(fp)],
            meta["target"],
            allowed_root=root,
            variable=body.variable,
            time_index=body.time_index,
        )
        payload = {
            "mode": "zonal",
            "geometry": body.geometry,
            "all_touched": body.all_touched,
        }
        if body.bands is not None:
            payload["bands"] = body.bands
        if allowed_root_str:
            payload["allowed_root"] = allowed_root_str
        result = run_raster_worker(eff_path, payload)
        try:
            return RasterZonalResult.model_validate({
                **result,
                "asset_id": project_id,
                "filename": meta["filename"],
                "sha256": sha256,
                "variable": temporal_meta["selected_variable"] if temporal_meta else None,
                "time_label": temporal_meta["selected_time_label"] if temporal_meta else None,
            }).model_dump(mode="json")
        except ValidationError as exc:
            raise MediaError("区域统计响应超出支持范围", code="invalid_raster", status=422) from exc
