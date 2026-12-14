"""Typed previews of owned immutable versions; no arbitrary filesystem/URL input."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from jjkingcode.web.file_responses import download_file, stream_media_range
from jjkingcode.web.gis_constants import MAX_MAP_ZOOM, MAX_TILE_AXIS
from jjkingcode.web.workspace import Workspace
from jjkingcode.web.artifact_protocol import PreviewResponse
from jjkingcode.web.artifact_preview import PREVIEW_BYTES, describe, static_report
from jjkingcode.web.platform_routes import _HTML_CSP
from jjkingcode.web.preview_service import IMAGE_PREVIEW_BYTES, PreviewService
from jjkingcode.web.raster_protocol import (
    RasterInfo,
    RasterPointInfo,
    RasterZonalRequest,
    RasterZonalResult,
)
from jjkingcode.web.vector_tile_protocol import VectorTileInfo
from jjkingcode.web.security import require_user
from jjkingcode.web.uploads import UploadService

router = APIRouter(tags=["previews"])
AssetId = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
Version = Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")]
Page = Annotated[int, Query(ge=1, le=500)]
PdfDpi = Annotated[int, Query(ge=72, le=220)]
Sheet = Annotated[str, Query(min_length=1, max_length=100)]
TileZoom = Annotated[int, Path(ge=0, le=MAX_MAP_ZOOM)]
TileAxis = Annotated[int, Path(ge=0, le=MAX_TILE_AXIS)]
TileMode = Annotated[Literal["singleband", "rgb", "fixed"], Query()]
TileDisplay = Annotated[str | None, Query(max_length=7500)]
TileBand = Annotated[int | None, Query(ge=1, le=64)]
TileValue = Annotated[float | None, Query()]
TilePalette = Annotated[str | None, Query(max_length=16)]
TileBands = Annotated[str | None, Query(max_length=16)]
TileDatum = Annotated[Literal["wgs84", "gcj02"], Query()]
TileVariable = Annotated[str | None, Query(max_length=128)]
TileTimeIndex = Annotated[int, Query(ge=0, le=10000)]
TileStretch = Annotated[Literal["native", "per_channel", "shared", "fixed"] | None, Query()]
TileClip = Annotated[str | None, Query(max_length=16)]
Longitude = Annotated[float, Query(ge=-180, le=180)]
Latitude = Annotated[float, Query(ge=-90, le=90)]


@router.get("/api/artifacts/{aid}/preview", response_model=PreviewResponse)
def artifact_preview(aid: AssetId, request: Request, sha256: Version | None = None, page: Page = 1,
                     sheet: Sheet | None = None, uid: int = Depends(require_user)):
    return PreviewService().artifact(
        uid, aid, sha256=sha256, page=page, sheet=sheet,
        vector_tiles=getattr(request.app.state, "vector_tiles", None),
    )


@router.get("/api/data-assets/{aid}/preview", response_model=PreviewResponse)
def data_preview(aid: AssetId, sha256: Version, request: Request, page: Page = 1,
                 sheet: Sheet | None = None, uid: int = Depends(require_user)):
    return PreviewService().data(
        uid, aid, sha256=sha256, page=page, sheet=sheet,
        vector_tiles=getattr(request.app.state, "vector_tiles", None),
    )


@router.get("/api/artifacts/{aid}/vector-info", response_model=VectorTileInfo)
def artifact_vector_info(aid: AssetId, sha256: Version, request: Request,
                         layer: str | None = Query(default=None, min_length=1, max_length=200),
                         crs: str | None = Query(default=None, max_length=64),
                         override_crs: bool = False,
                         encoding: str = Query(default="UTF-8", max_length=32),
                         uid: int = Depends(require_user)):
    return request.app.state.vector_tiles.asset_info(
        uid, "artifact", aid, sha256, layer=layer, crs=crs, override_crs=override_crs, encoding=encoding,
    )


@router.get("/api/data-assets/{aid}/vector-info", response_model=VectorTileInfo)
def data_vector_info(aid: AssetId, sha256: Version, request: Request,
                     layer: str | None = Query(default=None, min_length=1, max_length=200),
                     crs: str | None = Query(default=None, max_length=64),
                     override_crs: bool = False,
                     encoding: str = Query(default="UTF-8", max_length=32),
                     uid: int = Depends(require_user)):
    return request.app.state.vector_tiles.asset_info(
        uid, "data", aid, sha256, layer=layer, crs=crs, override_crs=override_crs, encoding=encoding,
    )


@router.get("/api/artifacts/{aid}/pdf-page")
def artifact_pdf_page(aid: AssetId, sha256: Version | None = None, page: Page = 1,
                      dpi: PdfDpi = 150, uid: int = Depends(require_user)):
    png = PreviewService().artifact_pdf_page(uid, aid, sha256=sha256, page=page, dpi=dpi)
    return _tile_response(png)


@router.get("/api/data-assets/{aid}/pdf-page")
def data_pdf_page(aid: AssetId, sha256: Version, page: Page = 1,
                  dpi: PdfDpi = 150, uid: int = Depends(require_user)):
    png = PreviewService().data_pdf_page(uid, aid, sha256=sha256, page=page, dpi=dpi)
    return _tile_response(png)


@router.get("/api/artifacts/{aid}/media")
def artifact_media(aid: AssetId, request: Request, sha256: Version | None = None,
                   uid: int = Depends(require_user)):
    meta, source = PreviewService().open_audio_artifact(uid, aid, sha256=sha256)
    return stream_media_range(
        source,
        size_bytes=meta["size_bytes"],
        media_type=meta["media_type"],
        sha256=meta["sha256"],
        range_header=request.headers.get("range"),
    )


@router.get("/api/data-assets/{aid}/media")
def data_media(aid: AssetId, request: Request, sha256: Version | None = None,
               uid: int = Depends(require_user)):
    meta, source = PreviewService().open_audio_data(uid, aid, sha256=sha256)
    return stream_media_range(
        source,
        size_bytes=meta["size_bytes"],
        media_type=meta["media_type"],
        sha256=meta["sha256"],
        range_header=request.headers.get("range"),
    )


@router.get("/api/artifacts/{aid}/raster-info", response_model=RasterInfo)
def artifact_raster_info(aid: AssetId, sha256: Version, request: Request,
                         variable: TileVariable = None, time_index: TileTimeIndex = 0,
                         uid: int = Depends(require_user)):
    return request.app.state.raster.artifact(uid, aid, sha256, variable=variable, time_index=time_index)


@router.get("/api/artifacts/{aid}/resources/{resource_id}/raster-info", response_model=RasterInfo)
def resource_raster_info(aid: AssetId, resource_id: AssetId, sha256: Version, request: Request,
                         variable: TileVariable = None, time_index: TileTimeIndex = 0,
                         uid: int = Depends(require_user)):
    return request.app.state.raster.resource(uid, aid, resource_id, sha256, variable=variable, time_index=time_index)


@router.get("/api/data-assets/{aid}/raster-info", response_model=RasterInfo)
def data_raster_info(aid: AssetId, sha256: Version, request: Request,
                     variable: TileVariable = None, time_index: TileTimeIndex = 0,
                     uid: int = Depends(require_user)):
    return request.app.state.raster.data(uid, aid, sha256, variable=variable, time_index=time_index)


def _tile_response(data: bytes):
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


def _tile(request, uid, kind, asset_id, parent_id, sha256, z, x, y, mode, band, vmin, vmax, palette, bands, display, datum="wgs84", variable=None, time_index=0, stretch=None, clip=None):
    return request.app.state.raster.tile(uid, kind, asset_id, parent_id, sha256, z, x, y,
        mode=mode, band=band, vmin=vmin, vmax=vmax, palette=palette, bands=bands, display=display, datum=datum,
        variable=variable, time_index=time_index, stretch=stretch, clip=clip)


@router.get("/api/artifacts/{aid}/raster-tiles/{z}/{x}/{y}.png")
def artifact_raster_tile(aid: AssetId, z: TileZoom, x: TileAxis, y: TileAxis, sha256: Version, request: Request,
                         mode: TileMode, band: TileBand = None, vmin: TileValue = None, vmax: TileValue = None,
                         palette: TilePalette = None, bands: TileBands = None, uid: int = Depends(require_user),
                         display: TileDisplay = None, datum: TileDatum = "wgs84",
                         variable: TileVariable = None, time_index: TileTimeIndex = 0,
                         stretch: TileStretch = None, clip: TileClip = None):
    return _tile_response(_tile(request, uid, "artifact", aid, None, sha256, z, x, y, mode, band, vmin, vmax, palette, bands, display, datum, variable, time_index, stretch, clip))


@router.get("/api/artifacts/{aid}/resources/{resource_id}/raster-tiles/{z}/{x}/{y}.png")
def resource_raster_tile(aid: AssetId, resource_id: AssetId, z: TileZoom, x: TileAxis, y: TileAxis, sha256: Version,
                         request: Request, mode: TileMode, band: TileBand = None, vmin: TileValue = None,
                         vmax: TileValue = None, palette: TilePalette = None, bands: TileBands = None,
                         uid: int = Depends(require_user), display: TileDisplay = None, datum: TileDatum = "wgs84",
                         variable: TileVariable = None, time_index: TileTimeIndex = 0,
                         stretch: TileStretch = None, clip: TileClip = None):
    return _tile_response(_tile(request, uid, "resource", resource_id, aid, sha256, z, x, y, mode, band, vmin, vmax, palette, bands, display, datum, variable, time_index, stretch, clip))


@router.get("/api/data-assets/{aid}/raster-tiles/{z}/{x}/{y}.png")
def data_raster_tile(aid: AssetId, z: TileZoom, x: TileAxis, y: TileAxis, sha256: Version, request: Request,
                     mode: TileMode, band: TileBand = None, vmin: TileValue = None, vmax: TileValue = None,
                     palette: TilePalette = None, bands: TileBands = None, uid: int = Depends(require_user),
                     display: TileDisplay = None, datum: TileDatum = "wgs84",
                     variable: TileVariable = None, time_index: TileTimeIndex = 0,
                     stretch: TileStretch = None, clip: TileClip = None):
    return _tile_response(_tile(request, uid, "data", aid, None, sha256, z, x, y, mode, band, vmin, vmax, palette, bands, display, datum, variable, time_index, stretch, clip))


@router.get("/api/artifacts/{aid}/raster-overview-status")
def artifact_raster_overview_status(aid: AssetId, sha256: Version, request: Request, uid: int = Depends(require_user)):
    return request.app.state.raster.overview_status(uid, "artifact", aid, None, sha256)


@router.get("/api/artifacts/{aid}/resources/{resource_id}/raster-overview-status")
def resource_raster_overview_status(aid: AssetId, resource_id: AssetId, sha256: Version, request: Request, uid: int = Depends(require_user)):
    return request.app.state.raster.overview_status(uid, "resource", resource_id, aid, sha256)


@router.get("/api/data-assets/{aid}/raster-overview-status")
def data_raster_overview_status(aid: AssetId, sha256: Version, request: Request, uid: int = Depends(require_user)):
    return request.app.state.raster.overview_status(uid, "data", aid, None, sha256)


@router.get("/api/artifacts/{aid}/raster-point", response_model=RasterPointInfo)
def artifact_raster_point(aid: AssetId, sha256: Version, longitude: Longitude, latitude: Latitude,
                          request: Request, variable: TileVariable = None, time_index: TileTimeIndex = 0,
                          uid: int = Depends(require_user)):
    return request.app.state.raster.point(uid, "artifact", aid, None, sha256, longitude, latitude,
                                          variable=variable, time_index=time_index)


@router.get("/api/artifacts/{aid}/resources/{resource_id}/raster-point", response_model=RasterPointInfo)
def resource_raster_point(aid: AssetId, resource_id: AssetId, sha256: Version, longitude: Longitude, latitude: Latitude,
                          request: Request, variable: TileVariable = None, time_index: TileTimeIndex = 0,
                          uid: int = Depends(require_user)):
    return request.app.state.raster.point(uid, "resource", resource_id, aid, sha256, longitude, latitude,
                                          variable=variable, time_index=time_index)


@router.get("/api/data-assets/{aid}/raster-point", response_model=RasterPointInfo)
def data_raster_point(aid: AssetId, sha256: Version, longitude: Longitude, latitude: Latitude,
                      request: Request, variable: TileVariable = None, time_index: TileTimeIndex = 0,
                      uid: int = Depends(require_user)):
    return request.app.state.raster.point(uid, "data", aid, None, sha256, longitude, latitude,
                                          variable=variable, time_index=time_index)


@router.post("/api/artifacts/{aid}/raster-zonal", response_model=RasterZonalResult)
def artifact_raster_zonal(aid: AssetId, sha256: Version, body: RasterZonalRequest,
                          request: Request, uid: int = Depends(require_user)):
    return request.app.state.raster.zonal(uid, "artifact", aid, None, sha256, body)


@router.post("/api/artifacts/{aid}/resources/{resource_id}/raster-zonal", response_model=RasterZonalResult)
def resource_raster_zonal(aid: AssetId, resource_id: AssetId, sha256: Version, body: RasterZonalRequest,
                          request: Request, uid: int = Depends(require_user)):
    return request.app.state.raster.zonal(uid, "resource", resource_id, aid, sha256, body)


@router.post("/api/data-assets/{aid}/raster-zonal", response_model=RasterZonalResult)
def data_raster_zonal(aid: AssetId, sha256: Version, body: RasterZonalRequest,
                      request: Request, uid: int = Depends(require_user)):
    return request.app.state.raster.zonal(uid, "data", aid, None, sha256, body)


@router.get("/api/artifacts/{aid}/resources/{resource_id}/preview", response_model=PreviewResponse)
def resource_preview(aid: AssetId, resource_id: AssetId, sha256: Version, uid: int = Depends(require_user)):
    return PreviewService().resource(uid, aid, resource_id, sha256=sha256)


@router.get("/api/artifacts/{aid}/resources/{resource_id}/download")
def resource_download(aid: AssetId, resource_id: AssetId, sha256: Version, uid: int = Depends(require_user)):
    metadata, source = Workspace().open_resource(uid, aid, resource_id)
    try:
        PreviewService._version(metadata["sha256"], sha256)
        return download_file(source, metadata["filename"], metadata["size_bytes"], metadata["sha256"])
    except Exception:
        source.close()
        raise


@router.get("/api/artifacts/{aid}/manifest")
def artifact_manifest(aid: AssetId, uid: int = Depends(require_user)):
    preview = PreviewService().artifact(uid, aid)
    if preview["kind"] != "viz":
        raise HTTPException(415, "仅声明式可视化提供依赖清单")
    return {key: preview[key] for key in ("asset", "data", "resources", "bundle_sha256")}


@router.get("/api/data-assets/{aid}/content")
def data_content(aid: AssetId, sha256: Version, uid: int = Depends(require_user)):
    metadata, source = UploadService().open_asset(uid, aid)
    with source:
        PreviewService._version(metadata.sha256, sha256)
        if metadata.size_bytes > IMAGE_PREVIEW_BYTES:
            raise HTTPException(413, "文件超过安全内容预览上限")
        data = source.read(IMAGE_PREVIEW_BYTES + 1)
    _, kind, _ = describe(metadata.filename, data)
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if kind == "image":
        from jjkingcode.tools.file import normalize_image
        return Response(normalize_image(data), media_type="image/png", headers=headers)
    if kind == "html" and len(data) <= PREVIEW_BYTES:
        return Response(static_report(data), media_type="text/html", headers={**headers, "Content-Security-Policy": _HTML_CSP})
    raise HTTPException(415, "此类型不提供内嵌内容，请使用预览或下载")
