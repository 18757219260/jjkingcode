"""Trusted provider registry, not a user-controlled URL or authorization list."""
from dataclasses import dataclass
import os
import re
from typing import get_args
from urllib.parse import urlencode

from jjkingcode.common.media import MediaError
from .map_types import BasemapId

TILE_MAX_BYTES = 512 * 1024


@dataclass(frozen=True)
class Provider:
    title: str
    renderer: str
    attribution: str
    terms_url: str
    max_zoom: int
    layers: tuple[str, ...]
    requires_key: bool = False


PROVIDERS = {
    "amap-vector": Provider("高德矢量", "amap", "© 高德地图", "https://lbs.amap.com/faq/advisory/authorization/43168", 18, (), True),
    "amap-imagery": Provider("高德卫星", "amap", "© 高德地图", "https://lbs.amap.com/faq/advisory/authorization/43168", 18, (), True),
    "osm": Provider("OpenStreetMap", "leaflet", "© OpenStreetMap contributors", "https://operations.osmfoundation.org/policies/tiles/", 19, ("map",)),
    "tianditu-vector": Provider("天地图矢量", "leaflet", "© 天地图", "https://lbs.tianditu.gov.cn/", 18, ("vec_w", "cva_w"), True),
    "tianditu-imagery": Provider("天地图影像", "leaflet", "© 天地图", "https://lbs.tianditu.gov.cn/", 18, ("img_w", "cia_w"), True),
    "mapbox-imagery": Provider("Mapbox 卫星影像", "leaflet", "© Mapbox", "https://www.mapbox.com/", 18, ("map",)),
    "google-imagery": Provider("Google 卫星影像", "leaflet", "© Google", "https://maps.google.com/", 20, ("map",)),
    "esri-imagery": Provider("Esri 卫星影像", "leaflet", "Tiles © Esri — Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community", "https://www.esri.com/en-us/legal/terms/full-master-agreement", 18, ("map",)),
}
assert set(PROVIDERS) == set(get_args(BasemapId)) - {"none"}


def provider_spec(provider):
    if provider not in PROVIDERS:
        raise MediaError("未知或未注册的底图来源", code="gis_provider_invalid", status=400)
    return PROVIDERS[provider]


def validate_contact(contact):
    if not contact:
        return ""
    if not isinstance(contact, str) or not re.fullmatch(r"(?:https://|mailto:)[A-Za-z0-9@:/?._%+~#=\-]{3,190}", contact):
        raise MediaError("服务联系信息须为无空格的HTTPS网址或mailto:邮箱，不接受换行/任意请求头", code="gis_contact_invalid", status=400)
    return contact


def tile_target(job):
    """Only trusted templates can produce an upstream host/path, including in worker."""
    provider, layer = job.get("provider"), job.get("layer")
    spec = provider_spec(provider)
    z, x, y = job.get("z"), job.get("x"), job.get("y")
    if spec.renderer != "leaflet" or layer not in spec.layers or any(type(value) is not int for value in (z, x, y)) \
            or not 0 <= z <= spec.max_zoom or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
        raise MediaError("底图图层或瓦片坐标无效", code="gis_tile_invalid", status=400)
    contact = validate_contact(job.get("contact", ""))
    if provider == "osm":
        if not contact:
            contact = os.environ.get("JJKINGCODE_OSM_CONTACT") or os.environ.get("OSM_CONTACT") or "https://jjkingcode.local"
        return "tile.openstreetmap.org", f"/{z}/{x}/{y}.png"
    if provider == "esri-imagery":
        return "services.arcgisonline.com", f"/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
    if provider == "google-imagery":
        return "mt1.google.com", f"/vt/lyrs=s&x={x}&y={y}&z={z}"
    if provider == "mapbox-imagery":
        token = os.environ.get("JJKINGCODE_MAPBOX_TOKEN") or os.environ.get("MAPBOX_TOKEN") or os.environ.get("MAPBOX_KEY") or ""
        if token:
            return "api.mapbox.com", f"/v4/mapbox.satellite/{z}/{x}/{y}.png?access_token={token}"
        return "services.arcgisonline.com", f"/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
    key = job.get("key", "")
    if not key:
        key = os.environ.get("JJKINGCODE_TIANDITU_KEY") or os.environ.get("TIANDITU_KEY") or os.environ.get("TIANDITU_TK") or ""
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", key):
        raise MediaError("天地图专用Key未配置或格式无效", code="gis_key_required", status=400)
    query = urlencode({"SERVICE": "WMTS", "REQUEST": "GetTile", "VERSION": "1.0.0", "LAYER": layer[:-2],
        "STYLE": "default", "TILEMATRIXSET": "w", "FORMAT": "tiles", "TILEMATRIX": z, "TILEROW": y, "TILECOL": x, "tk": key})
    return "t0.tianditu.gov.cn", f"/{layer}/wmts?{query}"
