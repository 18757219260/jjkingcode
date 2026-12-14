"""Owner-scoped map quote endpoints; creation does not call a model/provider."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response

from jjkingcode.web import db
from jjkingcode.web.gis_constants import MAX_MAP_ZOOM, MAX_TILE_AXIS
from jjkingcode.web.gis_runtime import gis_dependencies
from jjkingcode.web.gis_protocol import GisProviderConfig, GisProviderList
from jjkingcode.web.amap_protocol import AmapLaunch
from jjkingcode.web.search_protocol import MapSearchInfo, MapSearchRequest, MapSearchResult
from jjkingcode.web.map_types import BasemapId
from jjkingcode.web.map_packets import MapPackets
from jjkingcode.web.map_protocol import MapCapabilities, MapPacketCreate, MapPacketDetail, MapPacketInfo
from jjkingcode.web.vector_import import import_vector_assets
from jjkingcode.web.vector_protocol import VectorImportRequest, VectorImportResult
from jjkingcode.web.protocol import MapContextRef
from jjkingcode.web.security import require_user
from .context import owned_chat

router = APIRouter(tags=["maps"])
SessionId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,160}$")]
PacketId = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
Key = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{8,128}$")]
Digest = Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")]


@router.get("/api/map-capabilities/{sid}", response_model=MapCapabilities)
def capabilities(sid: SessionId, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    providers = request.app.state.gis.list(uid, sid)
    return MapCapabilities(dependencies=gis_dependencies(), vector_import_available=True,
        online_providers_available=any(item.status == "ready_unverified" for item in providers.providers))


@router.get("/api/map-providers/{sid}", response_model=GisProviderList)
def providers(sid: SessionId, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return request.app.state.gis.list(uid, sid)


@router.put("/api/map-providers/{sid}/{provider}", response_model=GisProviderList)
def configure_provider(sid: SessionId, provider: BasemapId, body: GisProviderConfig, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return request.app.state.gis.configure(uid, sid, provider, body)


@router.get("/api/map-tiles/{sid}/{provider}/{revision}/{layer}/{z}/{x}/{y}")
def tile(sid: SessionId, provider: BasemapId, revision: PacketId,
         layer: Annotated[str, Path(pattern=r"^[a-z_]{1,16}$")],
         z: Annotated[int, Path(ge=0, le=MAX_MAP_ZOOM)], x: Annotated[int, Path(ge=0, le=MAX_TILE_AXIS)],
         y: Annotated[int, Path(ge=0, le=MAX_TILE_AXIS)], request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    data, mime = request.app.state.gis.tile(uid, sid, provider, revision, layer, z, x, y)
    return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/api/map-amap/{sid}/{provider}/{revision}/launch", response_model=AmapLaunch)
def amap_launch(sid: SessionId, provider: BasemapId, revision: PacketId, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return request.app.state.gis.amap_launch(uid, sid, provider, revision)


@router.get("/api/map-amap/{sid}/{provider}/{revision}/_AMapService/{path:path}")
def amap_service(sid: SessionId, provider: BasemapId, revision: PacketId, path: str, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    data, mime = request.app.state.gis.amap_proxy(uid, sid, provider, revision, path, list(request.query_params.multi_items()))
    return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})


@router.get("/api/map-search/{sid}", response_model=MapSearchInfo)
def search_info(sid: SessionId, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return request.app.state.gis.search.info(sid)


@router.post("/api/map-search/{sid}", response_model=MapSearchResult)
def search_places(sid: SessionId, body: MapSearchRequest, request: Request, response: Response, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    response.headers["Cache-Control"] = "private, no-store"
    return request.app.state.gis.search.search(uid, sid, body)


@router.get("/api/map-search/{sid}/suggest")
def search_suggest(sid: SessionId, q: str = "", request: Request = None, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    results = request.app.state.gis.search.suggest(q, uid=uid, sid=sid)
    return {"results": results}


@router.post("/api/map-imports/{sid}", response_model=VectorImportResult)
def import_vectors(sid: SessionId, body: VectorImportRequest, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return import_vector_assets(uid, body)


@router.post("/api/map-packets/{sid}", response_model=MapPacketInfo)
def create_packet(sid: SessionId, body: MapPacketCreate, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return MapPackets().create(uid, sid, body)


@router.get("/api/map-packets/{sid}/requests/{key}", response_model=MapPacketInfo)
def packet_request(sid: SessionId, key: Key, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    service = MapPackets()
    row = db.repo.find_map_packet_request(uid, sid, key)
    if row is None:
        raise HTTPException(404, "地图快照创建结果尚未找到；这不表示仍在处理的请求已取消")
    return service.read(uid, sid, service.info(row).reference).packet


@router.get("/api/map-packets/{sid}/{packet_id}", response_model=MapPacketDetail)
def packet_detail(sid: SessionId, packet_id: PacketId, sha256: Digest, request: Request, uid: int = Depends(require_user)):
    owned_chat(sid, uid, request)
    return MapPackets().read(uid, sid, MapContextRef(packet_id=packet_id, sha256=sha256))
