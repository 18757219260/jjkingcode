"""Verified metadata returned for an immutable GeoTIFF asset."""
from __future__ import annotations

from typing import Annotated

from pydantic import ConfigDict, Field, JsonValue

from .gis_constants import MAX_RASTER_PIXELS
from .protocol import Identifier, PublicModel
from .viz_protocol import Digest, Finite


def _optional_band_stats(schema: dict) -> None:
    schema["required"] = [
        key for key in schema.get("required", [])
        if key not in {"description", "min_value", "max_value", "p2", "p98", "valid_pixels"}
    ]


class RasterBandInfo(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_band_stats)
    index: int = Field(ge=1, le=64)
    dtype: Annotated[str, Field(min_length=1, max_length=32)]
    color_interpretation: Annotated[str, Field(min_length=1, max_length=32)]
    unit: Annotated[str, Field(max_length=80)] | None = None
    scale: Finite
    offset: Finite
    nodata: Finite | None = None
    nodata_is_nan: bool = False
    description: Annotated[str, Field(max_length=120)] | None = None
    min_value: Finite | None = None
    max_value: Finite | None = None
    p2: Finite | None = None
    p98: Finite | None = None
    valid_pixels: int | None = Field(default=None, ge=0)


class RasterTemporalVariable(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    name: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=200)
    unit: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=120)
    dims: list[str] = Field(default_factory=list)
    shape: list[int] = Field(default_factory=list)
    time_count: int = Field(default=1, ge=1)
    time_labels: list[str] = Field(default_factory=list)


class RasterTemporalMeta(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    driver: str = "netCDF"
    variables: list[RasterTemporalVariable] = Field(default_factory=list)
    selected_variable: str = Field(min_length=1, max_length=128)
    time_index: int = Field(default=0, ge=0)
    time_count: int = Field(default=1, ge=1)
    time_labels: list[str] = Field(default_factory=list)
    selected_time_label: str = ""


class RasterInfo(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    asset_id: Identifier
    filename: Annotated[str, Field(min_length=1, max_length=255)]
    sha256: Digest
    driver: str = "GTiff"
    width: int = Field(ge=1, le=1_000_000)
    height: int = Field(ge=1, le=1_000_000)
    pixel_count: int = Field(ge=1, le=MAX_RASTER_PIXELS)
    crs: Annotated[str, Field(max_length=256)] | None = None
    bounds: list[Finite] = Field(min_length=4, max_length=4)
    bounds_wgs84: list[Finite] | None = Field(default=None, min_length=4, max_length=4)
    transform: list[Finite] = Field(min_length=6, max_length=6)
    bands: list[RasterBandInfo] = Field(min_length=1, max_length=64)
    temporal: RasterTemporalMeta | None = None


class RasterBandValue(PublicModel):
    band: int = Field(ge=1, le=64)
    raw_value: Finite | int | None = None
    physical_value: Finite | None = None
    unit: Annotated[str, Field(max_length=80)] | None = None
    is_nodata: bool


class RasterPointInfo(PublicModel):
    asset_id: Identifier
    filename: Annotated[str, Field(min_length=1, max_length=255)]
    sha256: Digest
    longitude: Finite
    latitude: Finite
    crs: Annotated[str, Field(max_length=256)] | None = None
    inside: bool
    column: int | None = None
    row: int | None = None
    bands: list[RasterBandValue] = Field(max_length=64)


class RasterZonalRequest(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    geometry: dict[str, JsonValue]
    bands: list[int] | None = Field(default=None, max_length=16)
    all_touched: bool = False
    variable: str | None = Field(default=None, max_length=128)
    time_index: int = Field(default=0, ge=0, le=10000)


class RasterZonalBandStats(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    band: int = Field(ge=1, le=64)
    description: str | None = Field(default=None, max_length=120)
    unit: str | None = Field(default=None, max_length=80)
    total_pixels: int = Field(ge=0)
    valid_pixels: int = Field(ge=0)
    valid_ratio: Finite
    min: Finite | None = None
    max: Finite | None = None
    mean: Finite | None = None
    std: Finite | None = None
    sum: Finite | None = None
    p10: Finite | None = None
    p25: Finite | None = None
    p50: Finite | None = None
    p75: Finite | None = None
    p90: Finite | None = None


class RasterZonalResult(PublicModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    asset_id: Identifier
    filename: Annotated[str, Field(min_length=1, max_length=255)]
    sha256: Digest
    crs: Annotated[str, Field(max_length=256)] | None = None
    intersects: bool
    sampled: bool = False
    all_touched_used: bool = False
    variable: str | None = None
    time_label: str | None = None
    bands: list[RasterZonalBandStats] = Field(default_factory=list, max_length=16)
