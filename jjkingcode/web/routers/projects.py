"""Local project workspace registry and directory picker endpoints."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path as ApiPath, Query, Request, Response
from pydantic import Field

from jjkingcode.web import api, db
from jjkingcode.web.file_responses import download_file, stream_media_range
from jjkingcode.web.project_files import ProjectFiles
from jjkingcode.web.protocol import PublicModel
from jjkingcode.web.raster_protocol import (
    RasterInfo,
    RasterPointInfo,
    RasterZonalRequest,
    RasterZonalResult,
)
from jjkingcode.web.vector_tile_protocol import VectorTileInfo

router = APIRouter(tags=["projects"])
ProjectId = Annotated[str, ApiPath(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class ProjectCreateReq(PublicModel):
    path: str = Field(min_length=1, max_length=1024)
    name: str | None = Field(default=None, max_length=120)
    create_if_missing: bool = False


class ProjectRenameReq(PublicModel):
    name: str = Field(min_length=1, max_length=120)


class ProjectFileSaveReq(PublicModel):
    path: str = Field(min_length=1, max_length=1024)
    text: str
    expected_sha256: str | None = None
    create_parents: bool = False


@router.get("/api/projects")
def list_projects():
    projects = db.repo.list_projects()
    if not projects:
        projects = [db.repo.ensure_default_project()]
    enriched = []
    for item in projects:
        active = api.active_project_runs(item["id"])
        enriched.append({**item, "active_run_count": len(active)})
    return {
        "projects": enriched,
        "default_project_id": enriched[0]["id"] if enriched else None,
    }


@router.get("/api/projects/browse")
def browse_directories(
    path: str | None = Query(default=None, max_length=1024),
    include_hidden: bool = False,
):
    if path and path.strip():
        target = Path(path.strip()).expanduser()
    else:
        target = Path.home()
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise HTTPException(400, f"无法解析目录：{exc}") from exc
    if not resolved.exists() or not resolved.is_dir():
        raise HTTPException(404, "目录不存在")

    entries = []
    try:
        with os.scandir(resolved) as it:
            for entry in it:
                if not include_hidden and entry.name.startswith("."):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=True):
                        continue
                    child_resolved = Path(entry.path).resolve()
                    if db.is_blocked_project_path(child_resolved):
                        continue
                    entries.append({
                        "name": entry.name,
                        "path": str(child_resolved),
                    })
                except OSError:
                    continue
    except PermissionError as exc:
        raise HTTPException(403, "无权读取该目录") from exc

    entries.sort(key=lambda item: item["name"].lower())
    parent = str(resolved.parent) if resolved.parent != resolved else None
    return {
        "path": str(resolved),
        "parent": parent,
        "entries": entries[:500],
    }


@router.post("/api/projects")
def create_or_open_project(body: ProjectCreateReq):
    raw = body.path.strip()
    if not raw:
        raise HTTPException(400, "项目路径不能为空")
    try:
        target = Path(raw).expanduser().resolve()
    except OSError as exc:
        raise HTTPException(400, f"无效路径：{exc}") from exc

    if db.is_blocked_project_path(target):
        raise HTTPException(403, "不能将系统根目录或操作系统核心目录作为项目工作区")

    if not target.exists():
        if not body.create_if_missing:
            raise HTTPException(404, "目录不存在，可勾选“若不存在则创建”或检查路径")
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(400, f"无法创建目录：{exc}") from exc
    elif not target.is_dir():
        raise HTTPException(400, "所选路径不是文件夹")

    project = db.repo.create_or_open_project(target, name=body.name)
    active = api.active_project_runs(project["id"])
    return {"project": {**project, "active_run_count": len(active)}}


@router.patch("/api/projects/{pid}")
def rename_project(pid: ProjectId, body: ProjectRenameReq):
    clean = body.name.strip()
    if not clean:
        raise HTTPException(400, "项目名称不能为空")
    if not db.repo.rename_project(pid, clean):
        raise HTTPException(404, "项目不存在")
    return {"ok": True, "name": clean}


@router.delete("/api/projects/{pid}")
def delete_project(pid: ProjectId):
    project = db.repo.get_project(pid)
    if project is None:
        raise HTTPException(404, "项目不存在")
    if api.active_project_runs(pid):
        raise HTTPException(409, "该项目仍有正在运行的任务，请先停止后再移除")
    session_ids = db.repo.list_project_session_ids(pid)
    api.remove_project_sessions(pid)
    ok = db.repo.delete_project(pid)
    if ok and session_ids:
        try:
            from jjkingcode.web.uploads import UploadService
            UploadService().reclaim_session_assets(1, session_ids)
        except Exception:
            pass
    return {"ok": ok}


@router.get("/api/projects/{pid}/files")
def list_project_files(pid: ProjectId, path: str = ""):
    return ProjectFiles().list_dir(pid, path)


@router.get("/api/projects/{pid}/file")
def read_project_file(
    pid: ProjectId,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
    page: int = Query(default=1, ge=1, le=500),
    sheet: str | None = Query(default=None, min_length=1, max_length=100),
    layer: str | None = Query(default=None, min_length=1, max_length=200),
):
    return ProjectFiles().read_file(
        pid, path, page=page, sheet=sheet, layer=layer,
        vector_tiles=getattr(request.app.state, "vector_tiles", None),
    )


@router.get("/api/projects/{pid}/pdf-page")
def read_project_pdf_page(
    pid: ProjectId,
    path: str = Query(min_length=1, max_length=1024),
    page: int = Query(default=1, ge=1, le=500),
    dpi: int = Query(default=150, ge=72, le=220),
):
    png = ProjectFiles().render_pdf_page_png(pid, path, page=page, dpi=dpi)
    return Response(
        png,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/api/projects/{pid}/media")
def stream_project_media(
    pid: ProjectId,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
):
    meta, source = ProjectFiles().open_audio(pid, path)
    return stream_media_range(
        source,
        size_bytes=meta["size_bytes"],
        media_type=meta["media_type"],
        sha256=meta["sha256"],
        range_header=request.headers.get("range"),
    )


@router.put("/api/projects/{pid}/file")
def save_project_file(pid: ProjectId, body: ProjectFileSaveReq):
    return ProjectFiles().save_file(
        pid,
        body.path,
        body.text,
        expected_sha256=body.expected_sha256,
        create_parents=body.create_parents,
    )


@router.get("/api/projects/{pid}/content")
def read_project_content(pid: ProjectId, path: str = Query(min_length=1, max_length=1024)):
    png = ProjectFiles().read_image_png(pid, path)
    return Response(
        png,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/api/projects/{pid}/download")
def download_project_file(
    pid: ProjectId,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
):
    if request.headers.get("range"):
        raise HTTPException(416, "Range download is not supported by this endpoint")
    metadata, source = ProjectFiles().open_raw(pid, path)
    return download_file(source, metadata["filename"], metadata["size_bytes"], metadata["sha256"])


@router.get("/api/projects/{pid}/raster-info", response_model=RasterInfo)
def project_raster_info(
    pid: ProjectId,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
    variable: str | None = Query(default=None, max_length=128),
    time_index: int = Query(default=0, ge=0, le=10000),
):
    return request.app.state.raster.project_info(
        pid, path, variable=variable, time_index=time_index,
    )


@router.get("/api/projects/{pid}/raster-tiles/{z}/{x}/{y}.png")
def project_raster_tile(
    pid: ProjectId,
    z: int,
    x: int,
    y: int,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
    mode: Literal["singleband", "rgb", "fixed"] = "singleband",
    band: int | None = Query(default=None, ge=1, le=64),
    vmin: float | None = None,
    vmax: float | None = None,
    palette: str | None = Query(default=None, max_length=16),
    bands: str | None = Query(default=None, max_length=16),
    display: str | None = Query(default=None, max_length=7500),
    datum: Literal["wgs84", "gcj02"] = "wgs84",
    variable: str | None = Query(default=None, max_length=128),
    time_index: int = Query(default=0, ge=0, le=10000),
    stretch: Literal["native", "per_channel", "shared", "fixed"] | None = None,
    clip: str | None = Query(default=None, max_length=16),
):
    data = request.app.state.raster.project_tile(
        pid, path, z, x, y,
        mode=mode, band=band, vmin=vmin, vmax=vmax, palette=palette, bands=bands,
        display=display, datum=datum, variable=variable, time_index=time_index,
        stretch=stretch, clip=clip,
    )
    return Response(
        data,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/api/projects/{pid}/raster-overview-status")
def project_raster_overview_status(
    pid: ProjectId,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
):
    return request.app.state.raster.project_overview_status(pid, path)


@router.get("/api/projects/{pid}/raster-point", response_model=RasterPointInfo)
def project_raster_point(
    pid: ProjectId,
    longitude: float = Query(ge=-180, le=180),
    latitude: float = Query(ge=-90, le=90),
    request: Request = None,
    path: str = Query(min_length=1, max_length=1024),
    variable: str | None = Query(default=None, max_length=128),
    time_index: int = Query(default=0, ge=0, le=10000),
):
    return request.app.state.raster.project_point(
        pid, path, longitude, latitude, variable=variable, time_index=time_index,
    )


@router.post("/api/projects/{pid}/raster-zonal", response_model=RasterZonalResult)
def project_raster_zonal(
    pid: ProjectId,
    body: RasterZonalRequest,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
):
    return request.app.state.raster.project_zonal(pid, path, body)


@router.get("/api/projects/{pid}/vector-info", response_model=VectorTileInfo)
def project_vector_info(
    pid: ProjectId,
    request: Request,
    path: str = Query(min_length=1, max_length=1024),
    layer: str | None = Query(default=None, min_length=1, max_length=200),
    crs: str | None = Query(default=None, max_length=64),
    override_crs: bool = False,
    encoding: str = Query(default="UTF-8", max_length=32),
):
    return request.app.state.vector_tiles.project_info(
        pid, path, layer=layer, crs=crs, override_crs=override_crs, encoding=encoding,
    )
