"""Explicit local vector imports; asset IDs and hashes replace host paths."""
from typing import Literal

from pydantic import ConfigDict, Field, JsonValue, TypeAdapter, model_validator

from .protocol import FileReference, PublicModel


def _optional_extensions(schema: dict) -> None:
    # Additive multi-layer fields remain optional for clients and legacy vector imports.
    schema["required"] = [key for key in schema.get("required", [])
                          if key not in ("layers", "selected_layer")]


class VectorImportRequest(PublicModel):
    sources: list[FileReference] = Field(min_length=1, max_length=10)
    crs: str | None = Field(default=None, pattern=r"^EPSG:[0-9]{4,6}$")
    override_crs: bool = False
    encoding: Literal["UTF-8", "GBK", "CP1252", "LATIN1"] = "UTF-8"
    layer: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_sources(self):
        if len({(value.kind, value.id) for value in self.sources}) != len(self.sources):
            raise ValueError("导入原件不得重复")
        if self.override_crs and self.crs is None:
            raise ValueError("覆盖CRS须明确选择已知EPSG")
        return self


class VectorImportResult(PublicModel):
    model_config = ConfigDict(json_schema_extra=_optional_extensions)
    data: dict[str, JsonValue]
    format: Literal["geojson", "kml", "gpx", "shapefile", "gpkg"]
    source_crs: str = Field(pattern=r"^EPSG:[0-9]{4,6}$")
    target_crs: Literal["EPSG:4326"]
    crs_source: Literal["user_override", "user", "file_or_format"]
    transformed: bool
    topology_checked: bool
    warnings: list[str] = Field(max_length=20)
    source_refs: list[FileReference] = Field(min_length=1, max_length=10)
    feature_count: int = Field(ge=0, le=1000)
    vertex_count: int = Field(ge=0, le=20000)
    layers: list[str] | None = Field(default=None, max_length=128)
    selected_layer: str | None = Field(default=None, max_length=200)


VECTOR_IMPORT_REQUEST = TypeAdapter(VectorImportRequest)
VECTOR_IMPORT_RESULT = TypeAdapter(VectorImportResult)
