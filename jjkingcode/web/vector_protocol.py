"""Explicit local vector imports; asset IDs and hashes replace host paths."""
from typing import Literal

from pydantic import Field, JsonValue, TypeAdapter, model_validator

from .protocol import FileReference, PublicModel


class VectorImportRequest(PublicModel):
    sources: list[FileReference] = Field(min_length=1, max_length=10)
    crs: str | None = Field(default=None, pattern=r"^EPSG:[0-9]{4,6}$")
    override_crs: bool = False
    encoding: Literal["UTF-8", "GBK", "CP1252", "LATIN1"] = "UTF-8"

    @model_validator(mode="after")
    def unique_sources(self):
        if len({(value.kind, value.id) for value in self.sources}) != len(self.sources):
            raise ValueError("导入原件不得重复")
        if self.override_crs and self.crs is None:
            raise ValueError("覆盖CRS须明确选择已知EPSG")
        return self


class VectorImportResult(PublicModel):
    data: dict[str, JsonValue]
    format: Literal["geojson", "kml", "gpx", "shapefile"]
    source_crs: str = Field(pattern=r"^EPSG:[0-9]{4,6}$")
    target_crs: Literal["EPSG:4326"]
    crs_source: Literal["user_override", "user", "file_or_format"]
    transformed: bool
    topology_checked: bool
    warnings: list[str] = Field(max_length=20)
    source_refs: list[FileReference] = Field(min_length=1, max_length=10)
    feature_count: int = Field(ge=0, le=1000)
    vertex_count: int = Field(ge=0, le=20000)


VECTOR_IMPORT_REQUEST = TypeAdapter(VectorImportRequest)
VECTOR_IMPORT_RESULT = TypeAdapter(VectorImportResult)
