"""Versioned map snapshots are user-selected data, not execution permissions."""
from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, field_validator, model_validator

from .artifact_preview import validate_geojson
from .gis_constants import MAX_MAP_ZOOM
from .map_types import BasemapId
from .protocol import FileReference, Identifier, MapContextRef, PublicModel, RequestKey

MAX_MAP_BYTES = 4 * 1024 * 1024
MAX_MAP_FEATURES = 1000
MAX_MAP_VERTICES = 100_000
Finite = Annotated[float, Field(allow_inf_nan=False)]


def canonical_map_json(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


class MapViewport(PublicModel):
    center: list[Finite] = Field(min_length=2, max_length=2)
    zoom: Finite = Field(ge=0, le=MAX_MAP_ZOOM)
    bounds: list[Finite] | None = Field(default=None, min_length=4, max_length=4)

    @model_validator(mode="after")
    def coordinates(self):
        if not (-180 <= self.center[0] <= 180 and -90 <= self.center[1] <= 90):
            raise ValueError("地图中心须为WGS84经度/纬度")
        if self.bounds:
            west, south, east, north = self.bounds
            if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
                raise ValueError("地图bounds须为有效WGS84西/南/东/北范围")
        return self


class MapOrigin(PublicModel):
    selection: Literal["viewport", "drawing", "features"]
    display_crs: Literal["WGS84", "GCJ02"] = "WGS84"
    approximate: bool = False
    accuracy_m: Finite | None = Field(default=None, ge=0)


class ParcelSelectionRef(PublicModel):
    plot_id: Identifier
    season_id: Identifier | None = None
    parcel_uids: list[Identifier] = Field(min_length=1, max_length=5000)
    versions_digest: str = Field(min_length=1, max_length=1024)
    total_area_mu: Finite = Field(ge=0)


class MapSnapshot(PublicModel):
    kind: Literal["map-context"] = "map-context"
    version: Literal[1] = 1
    crs: Literal["EPSG:4326"] = "EPSG:4326"
    label: str = Field(default="地图范围", min_length=1, max_length=100)
    viewport: MapViewport
    basemap: BasemapId = "none"
    origin: MapOrigin
    features: dict[str, JsonValue]
    source_refs: list[FileReference] = Field(default_factory=list, max_length=10)
    parcel_selection_ref: ParcelSelectionRef | None = None

    @field_validator("version", mode="before")
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError("地图快照版本须为整数")
        return value

    @model_validator(mode="after")
    def selected_budget(self):
        if self.features.get("type") != "FeatureCollection":
            raise ValueError("地图引用须提供FeatureCollection")
        stats = validate_geojson(self.features, max_features=MAX_MAP_FEATURES, max_vertices=MAX_MAP_VERTICES)
        if stats["feature_count"] > MAX_MAP_FEATURES or stats["vertex_count"] > MAX_MAP_VERTICES:
            raise ValueError(f"地图引用合计最多{MAX_MAP_FEATURES}个要素/{MAX_MAP_VERTICES}个顶点，请减少选择")
        if self.origin.selection == "viewport" and (stats["feature_count"] or self.source_refs or self.parcel_selection_ref):
            raise ValueError("仅视口引用不得隐式包含要素或来源文件")
        if self.origin.selection != "viewport" and not stats["vertex_count"] and self.parcel_selection_ref is None:
            raise ValueError("请明确选择要素或当前绘制；没有选区时可选择仅视口")
        if len({(item.kind, item.id) for item in self.source_refs}) != len(self.source_refs):
            raise ValueError("地图来源引用不得重复")
        try:
            data = canonical_map_json(self.model_dump(mode="python"))
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError("地图引用包含无效或非有限JSON值") from exc
        if len(data) > MAX_MAP_BYTES:
            raise ValueError(f"地图引用超过{MAX_MAP_BYTES // (1024 * 1024)}MiB，请减少选择")
        return self


class MapPacketCreate(PublicModel):
    request_key: RequestKey
    snapshot: MapSnapshot


class MapPacketInfo(PublicModel):
    reference: MapContextRef
    session_id: Identifier
    label: str
    feature_count: int = Field(ge=0, le=MAX_MAP_FEATURES)
    vertex_count: int = Field(ge=0, le=MAX_MAP_VERTICES)
    size_bytes: int = Field(ge=0, le=MAX_MAP_BYTES * 2)
    packet_file: FileReference
    aoi_file: FileReference
    created_at: float


class MapPacketDetail(PublicModel):
    packet: MapPacketInfo
    snapshot: MapSnapshot


class MapCapabilities(PublicModel):
    dependencies: dict[str, bool]
    snapshot_max_bytes: int = MAX_MAP_BYTES
    snapshot_max_features: int = MAX_MAP_FEATURES
    snapshot_max_vertices: int = MAX_MAP_VERTICES
    vector_import_available: bool = False
    online_providers_available: bool = False


MAP_PACKET_CREATE = TypeAdapter(MapPacketCreate)
MAP_PACKET_RESPONSE = TypeAdapter(MapPacketInfo | MapPacketDetail | MapCapabilities)
