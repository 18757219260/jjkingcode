"""Verified metadata returned for an immutable GeoTIFF asset."""
from __future__ import annotations

from typing import Annotated

from pydantic import Field

from .protocol import Identifier, PublicModel
from .viz_protocol import Digest, Finite


class RasterBandInfo(PublicModel):
    index: int = Field(ge=1, le=64)
    dtype: Annotated[str, Field(min_length=1, max_length=32)]
    color_interpretation: Annotated[str, Field(min_length=1, max_length=32)]
    unit: Annotated[str, Field(max_length=80)] | None = None
    scale: Finite
    offset: Finite
    nodata: Finite | None = None
    nodata_is_nan: bool = False


class RasterInfo(PublicModel):
    asset_id: Identifier
    filename: Annotated[str, Field(min_length=1, max_length=255)]
    sha256: Digest
    driver: str = "GTiff"
    width: int = Field(ge=1, le=1_000_000)
    height: int = Field(ge=1, le=1_000_000)
    pixel_count: int = Field(ge=1, le=250_000_000)
    crs: Annotated[str, Field(max_length=256)] | None = None
    bounds: list[Finite] = Field(min_length=4, max_length=4)
    bounds_wgs84: list[Finite] | None = Field(default=None, min_length=4, max_length=4)
    transform: list[Finite] = Field(min_length=6, max_length=6)
    bands: list[RasterBandInfo] = Field(min_length=1, max_length=64)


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
