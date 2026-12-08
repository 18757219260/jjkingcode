"""Owner-scoped vector tile rendering, feature identification, and large-vector tiled import routes."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from jjkingcode.web.gis_constants import MAX_MAP_ZOOM, MAX_TILE_AXIS
from jjkingcode.web.security import require_user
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
def vector_tile_info(tile_id: TileId, request: Request, uid: int = Depends(require_user)):
    return request.app.state.vector_tiles.info(uid, tile_id)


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
    uid: int = Depends(require_user),
):
    data = request.app.state.vector_tiles.render_tile(
        uid,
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
    uid: int = Depends(require_user),
):
    return request.app.state.vector_tiles.identify_point(
        uid,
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
    uid: int = Depends(require_user),
):
    return request.app.state.vector_tiles.field_stats(uid, tile_id, field)


@router.get("/api/vector-tiles/{tile_id}/search", response_model=VectorSearchResult)
def vector_tile_search(
    tile_id: TileId,
    request: Request,
    q: str = Query(min_length=1, max_length=128),
    field: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=20, ge=1, le=50),
    uid: int = Depends(require_user),
):
    return request.app.state.vector_tiles.search_features(uid, tile_id, q, field=field, limit=limit)


@router.post("/api/map-imports/{sid}/tiled", response_model=VectorTileInfo)
def import_tiled_vectors(
    sid: SessionId,
    body: VectorImportRequest,
    request: Request,
    uid: int = Depends(require_user),
):
    owned_chat(sid, uid, request)
    return request.app.state.vector_tiles.import_tiled_assets(
        uid,
        body.sources,
        layer=body.layer,
        crs=body.crs,
        override_crs=body.override_crs,
        encoding=body.encoding,
    )
