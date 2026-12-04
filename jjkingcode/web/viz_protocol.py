"""Declarative visualization data, not executable map/chart library options."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, field_validator, model_validator

from .gis_constants import MAX_MAP_ZOOM
from .map_types import BasemapId
from .protocol import Identifier, PublicModel

Finite = Annotated[float, Field(allow_inf_nan=False)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Label = Annotated[str, Field(max_length=200)]
ProviderId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]


class VizChartSeries(PublicModel):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    values: list[Finite | None] = Field(max_length=5000)


class VizChartData(PublicModel):
    type: Literal["chart"]
    chart_type: Literal["line", "bar", "scatter"]
    title: Label = ""
    x_label: Label = ""
    y_label: Label = ""
    x: list[str | Finite] = Field(min_length=1, max_length=5000)
    series: list[VizChartSeries] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def validate_content(self):
        from .artifact_preview import validate_chart
        validate_chart(self.model_dump())
        return self


class InlineVector(PublicModel):
    type: Literal["inline"]
    data: dict[str, JsonValue]

    @field_validator("data")
    @classmethod
    def validate_geometry(cls, value):
        from .artifact_preview import validate_geojson
        validate_geojson(value)
        return value


class LocalVizFile(PublicModel):
    type: Literal["file"]
    file_path: Annotated[str, Field(min_length=1, max_length=1024)]

    @field_validator("file_path")
    @classmethod
    def validate_path(cls, value):
        from pathlib import PureWindowsPath
        from jjkingcode.common.media import MediaError
        from .run_requests import relative_path
        if PureWindowsPath(value).drive:
            raise ValueError("host drive paths are not visualization sources")
        try:
            return relative_path(value)
        except MediaError as exc:
            raise ValueError(exc.message) from exc


class ArtifactVizFile(PublicModel):
    type: Literal["artifact"]
    asset_id: Identifier
    sha256: Digest


class FrozenVizFile(PublicModel):
    type: Literal["resource"]
    asset_id: Identifier
    sha256: Digest


FileSource = Annotated[LocalVizFile | ArtifactVizFile | FrozenVizFile, Field(discriminator="type")]
VectorSource = Annotated[InlineVector | LocalVizFile | ArtifactVizFile | FrozenVizFile, Field(discriminator="type")]


class VectorStyle(PublicModel):
    color: str = Field(default="#2a78d6", pattern=r"^#[0-9a-fA-F]{6}$")
    fill_color: str = Field(default="#2a78d6", pattern=r"^#[0-9a-fA-F]{6}$")
    weight: Finite = Field(default=2, ge=0, le=8)
    radius: Finite = Field(default=6, ge=2, le=20)
    fill_opacity: Finite = Field(default=0.12, ge=0, le=1)


class LayerBase(PublicModel):
    id: Identifier
    title: Label = ""
    visible: bool = True
    opacity: Finite = Field(default=1, ge=0, le=1)


class VectorLayer(LayerBase):
    type: Literal["vector"]
    source: VectorSource
    style: VectorStyle = Field(default_factory=VectorStyle)
    popup_fields: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=50)


class SingleBand(PublicModel):
    mode: Literal["singleband"]
    band: int = Field(ge=1, le=64)
    range: list[Finite] = Field(min_length=2, max_length=2)
    palette: Literal["viridis", "RdYlGn", "terrain", "hot", "gray"] = "viridis"
    unit: Annotated[str, Field(max_length=80)] = ""

    @field_validator("range")
    @classmethod
    def increasing(cls, value):
        if value[0] >= value[1]:
            raise ValueError("range must be finite and strictly increasing")
        return value


class RgbBands(PublicModel):
    mode: Literal["rgb"]
    bands: list[Annotated[int, Field(ge=1, le=64)]] = Field(min_length=3, max_length=3)

    @field_validator("bands")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != 3:
            raise ValueError("RGB requires three distinct bands")
        return value


class RawQualityMask(PublicModel):
    band: Annotated[int, Field(strict=True, ge=1, le=64)]
    valid_values: list[Finite] = Field(min_length=1, max_length=256)


class FixedRasterDisplay(PublicModel):
    """Resolved display recipe, reusable across tiles and the Read thumbnail."""
    mode: Literal["fixed"]
    bands: list[Annotated[int, Field(strict=True, ge=1, le=64)]] = Field(min_length=1, max_length=3)
    range: list[Finite] = Field(min_length=2, max_length=2)
    gamma: Annotated[Finite, Field(gt=0)] = 1.0
    calibration: Literal["metadata", "none"] = "metadata"
    mask: RawQualityMask | None = None

    @model_validator(mode="after")
    def valid_display(self):
        if len(self.bands) not in (1, 3) or len(set(self.bands)) != len(self.bands):
            raise ValueError("fixed display needs one gray band or three distinct RGB bands")
        if self.range[0] >= self.range[1]:
            raise ValueError("range must be finite and strictly increasing")
        return self


class RasterLayer(LayerBase):
    type: Literal["raster"]
    source: FileSource
    rendering: Annotated[SingleBand | RgbBands | FixedRasterDisplay, Field(discriminator="mode")]


class XyzLayer(LayerBase):
    type: Literal["xyz"]
    provider_id: ProviderId


class WmsLayer(LayerBase):
    type: Literal["wms"]
    provider_id: ProviderId
    layers: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(min_length=1, max_length=10)
    version: Literal["1.1.1", "1.3.0"] = "1.3.0"


VizLayer = Annotated[VectorLayer | RasterLayer | XyzLayer | WmsLayer, Field(discriminator="type")]


class MapView(PublicModel):
    center: list[Finite] | None = Field(default=None, min_length=2, max_length=2)
    zoom: Finite = Field(default=2, ge=0, le=MAX_MAP_ZOOM)
    bounds: list[Finite] | None = Field(default=None, min_length=4, max_length=4)

    @model_validator(mode="after")
    def coordinate_ranges(self):
        if self.center and not (-180 <= self.center[0] <= 180 and -90 <= self.center[1] <= 90):
            raise ValueError("center must be WGS84 longitude/latitude")
        if self.bounds:
            west, south, east, north = self.bounds
            if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
                raise ValueError("bounds must be increasing WGS84 west/south/east/north")
        return self


class Basemap(PublicModel):
    provider: BasemapId = "none"


class MapOptions(PublicModel):
    fit_bounds: bool = True
    show_scale: bool = True
    show_properties: bool = True


class MapAnnotation(PublicModel):
    id: Identifier
    label: Label = ""
    geometry: dict[str, JsonValue]

    @field_validator("geometry")
    @classmethod
    def valid_geometry(cls, value):
        from .artifact_preview import validate_geojson
        validate_geojson(value)
        if value.get("type") in {"Feature", "FeatureCollection"}:
            raise ValueError("annotation requires a geometry, not a feature collection")
        return value


class MapPayload(PublicModel):
    title: Label = ""
    basemap: Basemap = Field(default_factory=Basemap)
    view: MapView = Field(default_factory=MapView)
    layers: list[VizLayer] = Field(default_factory=list, max_length=20)
    options: MapOptions = Field(default_factory=MapOptions)
    annotations: list[MapAnnotation] = Field(default_factory=list, max_length=50)

    @field_validator("basemap", mode="before")
    @classmethod
    def _coerce_basemap(cls, value):
        if value is None:
            return Basemap(provider="none")
        return value

    @model_validator(mode="after")
    def unique_ids(self):
        identifiers = [item.id for item in self.layers] + [item.id for item in self.annotations]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("layer and annotation IDs must be unique")
        return self


class ChartViz(PublicModel):
    kind: Literal["viz.chart"]
    version: Literal[1]
    payload: VizChartData


class MapViz(PublicModel):
    kind: Literal["viz.gis.map"]
    version: Literal[1]
    payload: MapPayload


class VectorViz(PublicModel):
    kind: Literal["viz.gis.vector"]
    version: Literal[1]
    payload: VectorLayer


class RasterViz(PublicModel):
    kind: Literal["viz.gis.raster"]
    version: Literal[1]
    payload: RasterLayer


VizDocument = Annotated[ChartViz | MapViz | VectorViz | RasterViz, Field(discriminator="kind")]
VIZ_DOCUMENT = TypeAdapter(VizDocument)
