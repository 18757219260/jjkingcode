"""Owner-scoped vector tile rendering, feature identification, and large-vector tiled import routes."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query, Request, Response

from jjkingcode.web.gis_constants import MAX_MAP_ZOOM, MAX_TILE_AXIS
from jjkingcode.web.vector_protocol import VectorImportRequest
from jjkingcode.web.vector_tile_protocol import (
    VectorFieldStats,
    VectorPointInfo,
    VectorSearchResult,
    VectorTileInfo,
)
from .context import owned_chat

router = APIRouter(tags=["vector-tiles"])

SessionId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,160}$")]
TileId = Annotated[str, Path(pattern=r"^[a-f0-9]{16,64}$")]
TileZoom = Annotated[int, Path(ge=0, le=MAX_MAP_ZOOM)]
TileAxis = Annotated[int, Path(ge=0, le=MAX_TILE_AXIS)]
TileDatum = Annotated[Literal["wgs84", "gcj02"], Query()]
Longitude = Annotated[float, Query(ge=-180, le=180)]
Latitude = Annotated[float, Query(ge=-90, le=90)]


@router.get("/api/vector-tiles/{tile_id}/info", response_model=VectorTileInfo)
def vector_tile_info(tile_id: TileId, request: Request):
    return request.app.state.vector_tiles.info(tile_id)


@router.get("/api/vector-tiles/{tile_id}/{z}/{x}/{y}.png")
def vector_tile_png(
    tile_id: TileId,
    z: TileZoom,
    x: TileAxis,
    y: TileAxis,
    request: Request,
    color: str = Query(default="#2563eb", max_length=16),
    style_field: str | None = Query(default=None, max_length=128),
    filter_field: str | None = Query(default=None, max_length=128),
    filter_value: str | None = Query(default=None, max_length=256),
    label_field: str | None = Query(default=None, max_length=128),
    label_min_zoom: int = Query(default=13, ge=10, le=22),
    datum: TileDatum = "wgs84",
):
    data = request.app.state.vector_tiles.render_tile(
        tile_id,
        z,
        x,
        y,
        color=color,
        style_field=style_field,
        filter_field=filter_field,
        filter_value=filter_value,
        label_field=label_field,
        label_min_zoom=label_min_zoom,
        datum=datum,
    )
    return Response(
        data,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/api/vector-tiles/{tile_id}/point", response_model=VectorPointInfo)
def vector_tile_point(
    tile_id: TileId,
    longitude: Longitude,
    latitude: Latitude,
    request: Request,
    zoom: int = Query(default=14, ge=0, le=MAX_MAP_ZOOM),
    filter_field: str | None = Query(default=None, max_length=128),
    filter_value: str | None = Query(default=None, max_length=256),
):
    return request.app.state.vector_tiles.identify_point(
        tile_id,
        longitude,
        latitude,
        zoom=zoom,
        filter_field=filter_field,
        filter_value=filter_value,
    )


@router.get("/api/vector-tiles/{tile_id}/stats", response_model=VectorFieldStats)
def vector_tile_stats(
    tile_id: TileId,
    request: Request,
    field: str = Query(min_length=1, max_length=128),
):
    return request.app.state.vector_tiles.field_stats(tile_id, field)


@router.get("/api/vector-tiles/{tile_id}/search", response_model=VectorSearchResult)
def vector_tile_search(
    tile_id: TileId,
    request: Request,
    q: str = Query(min_length=1, max_length=128),
    field: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=20, ge=1, le=50),
):
    return request.app.state.vector_tiles.search_features(tile_id, q, field=field, limit=limit)


from pydantic import BaseModel, Field


class ExtractToPlanRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=160)
    plot_id: str = Field(min_length=1, max_length=160)
    season_id: str | None = Field(default=None, max_length=160)
    filter_field: str | None = Field(default=None, max_length=128)
    filter_value: str | None = Field(default=None, max_length=256)
    fids: list[int] | None = Field(default=None, max_length=5000)
    default_status: Literal["candidate", "confirmed", "excluded"] = "candidate"
    coord_source_grade: Literal[
        "survey_wgs84", "external_wgs84_edit", "web_wgs84_edit", "gcj02_approx_edit", "gcj02_approx_sketch"
    ] = "survey_wgs84"


@router.post("/api/map-imports/{sid}/tiled", response_model=VectorTileInfo)
def import_tiled_vectors(
    sid: SessionId,
    body: VectorImportRequest,
    request: Request,
):
    owned_chat(sid, request)
    return request.app.state.vector_tiles.import_tiled_assets(
        body.sources,
        layer=body.layer,
        crs=body.crs,
        override_crs=body.override_crs,
        encoding=body.encoding,
    )


@router.post("/api/vector-tiles/{tile_id}/extract-to-plan")
def extract_vector_tile_to_parcel_plan(
    tile_id: TileId,
    body: ExtractToPlanRequest,
    request: Request,
):
    from jjkingcode.common.media import MediaError
    from jjkingcode.domains.agri_structed.db import AgriStorageError
    from jjkingcode.domains.agri_structed.drafts import DraftStore
    from jjkingcode.domains.agri_structed.storage import SQLiteStore
    from jjkingcode.domains.agri_structed.validation import RecordError

    owned_chat(body.session_id, request)
    raw_items = request.app.state.vector_tiles.extract_raw_features(
        tile_id,
        filter_field=body.filter_field,
        filter_value=body.filter_value,
        fids=body.fids,
    )
    store = SQLiteStore()
    try:
        plan = store.spatial.build_import_plan(
            session_id=body.session_id,
            plot_id=body.plot_id,
            season_id=body.season_id,
            raw_features=raw_items,
            source_name=f"vector_tile:{tile_id}",
            default_status=body.default_status,
            coord_source_grade=body.coord_source_grade,
        )
        saved_plan = DraftStore(store).save_spatial_plan(body.session_id, plan)
    except (AgriStorageError, RecordError) as exc:
        raise MediaError(str(exc), code=getattr(exc, "code", "spatial_plan_error"), status=getattr(exc, "status", 400)) from exc

    # Return lightweight summary (omit bulky base64 WKB operations array over HTTP)
    return {
        k: v for k, v in saved_plan.items()
        if k != "operations"
    }
