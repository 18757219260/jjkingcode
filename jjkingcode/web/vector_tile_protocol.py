"""Owned, bounded metadata & point-identify schemas for tiled large vector layers."""
from __future__ import annotations

from typing import Literal

from pydantic import ConfigDict, Field, JsonValue

from .protocol import PublicModel


class VectorFieldLegendItem(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    label: str = Field(max_length=120)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    min_value: float | None = None
    max_value: float | None = None
    count: int | None = None


class VectorFieldInfo(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    name: str = Field(min_length=1, max_length=128)
    kind: Literal["categorical", "numeric", "text"]
    distinct_count: int = Field(default=0, ge=0)
    legend: list[VectorFieldLegendItem] = Field(default_factory=list, max_length=20)


class VectorTileInfo(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    tile_id: str = Field(pattern=r"^[a-f0-9]{16,64}$")
    filename: str
    format: str
    source_crs: str | None = None
    bounds_wgs84: list[float] = Field(min_length=4, max_length=4)
    feature_count: int = Field(ge=0)
    vertex_count: int = Field(ge=0)
    geometry_types: list[str] = Field(default_factory=list)
    layers: list[str] = Field(default_factory=list)
    selected_layer: str | None = None
    fields: list[VectorFieldInfo] = Field(default_factory=list, max_length=64)
    outline_min_zoom: int = 13
    default_label_field: str | None = None
    label_min_zoom: int = 13
    tile_url: str
    point_url: str
    warnings: list[str] = Field(default_factory=list)


class VectorPointInfo(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    tile_id: str = Field(pattern=r"^[a-f0-9]{16,64}$")
    found: bool
    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)
    fid: int | None = None
    label: str = ""
    area_mu: float | None = None
    geometry: dict[str, JsonValue] | None = None
    properties: dict[str, JsonValue] = Field(default_factory=dict)


class VectorFieldStatsItem(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    label: str = Field(max_length=120)
    count: int = Field(ge=0)
    area_mu: float = Field(ge=0.0)
    share: float = Field(ge=0.0, le=1.0)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")


class VectorFieldStats(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    tile_id: str = Field(pattern=r"^[a-f0-9]{16,64}$")
    field: str = Field(min_length=1, max_length=128)
    total_features: int = Field(ge=0)
    total_area_mu: float = Field(ge=0.0)
    items: list[VectorFieldStatsItem] = Field(default_factory=list)


class VectorSearchItem(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    fid: int
    label: str
    area_mu: float | None = None
    bounds_wgs84: list[float] = Field(min_length=4, max_length=4)
    properties: dict[str, JsonValue] = Field(default_factory=dict)


class VectorSearchResult(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    tile_id: str = Field(pattern=r"^[a-f0-9]{16,64}$")
    query: str
    items: list[VectorSearchItem] = Field(default_factory=list)
