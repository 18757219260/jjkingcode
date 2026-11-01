"""Owned, bounded preview responses shared by the API and the workbench."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, JsonValue, TypeAdapter, model_serializer

from .protocol import Identifier, PublicModel
from .viz_protocol import Digest, VizChartData, VizDocument

ArtifactKind = Literal["chart", "geojson", "table", "text", "json", "html", "image", "download", "document", "workbook", "raster", "viz"]


class ArtifactRecord(PublicModel):
    id: Identifier
    run_id: Identifier
    session_id: Identifier
    skill_name: str | None = None
    filename: str
    content_type: str
    kind: ArtifactKind
    size_bytes: int = Field(ge=0)
    sha256: Digest
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
    created_at: float


class PreviewAsset(PublicModel):
    source: Literal["artifact", "data"]
    id: Identifier
    run_id: Identifier | None = None
    session_id: Identifier
    filename: str
    content_type: str
    kind: ArtifactKind
    size_bytes: int = Field(ge=0)
    sha256: Digest
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class PreviewBase(PublicModel):
    asset: PreviewAsset
    # Keep the original artifact projection for existing API consumers.
    artifact: ArtifactRecord | None = None
    truncated: bool = False
    reason: str = ""


class PreviewChartData(VizChartData):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)

    @model_serializer(mode="wrap")
    def preserve_optional_labels(self, handler):
        result = handler(self)
        for key in ("title", "x_label", "y_label"):
            if key not in self.model_fields_set:
                result.pop(key, None)
        return result


class ChartPreview(PreviewBase):
    kind: Literal["chart"]
    data: PreviewChartData


class GeoJsonPreview(PreviewBase):
    kind: Literal["geojson"]
    data: dict[str, JsonValue]
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class TablePreview(PreviewBase):
    kind: Literal["table"]
    columns: list[str] = Field(max_length=32)
    rows: list[list[str]] = Field(max_length=200)


class TextPreview(PreviewBase):
    kind: Literal["text"]
    text: str


class ContentPreview(PreviewBase):
    kind: Literal["html", "image", "download"]


class DocumentPreview(PreviewBase):
    kind: Literal["document"]
    page: int = Field(ge=1, le=50)
    page_count: int = Field(ge=0, le=50)
    text: str
    status: Literal["text_extracted", "needs_ocr"]


class WorkbookPreview(PreviewBase):
    kind: Literal["workbook"]
    sheets: list[str] = Field(max_length=10)
    sheet: str
    columns: list[str] = Field(max_length=32)
    rows: list[list[str]] = Field(max_length=200)


class RasterPreview(PreviewBase):
    kind: Literal["raster"]
    reason: str = "TIFF签名已识别；空间元数据、瓦片与像元查询由可选栅格服务核验，未定义CRS时不会猜测位置。"


class VizResource(PublicModel):
    asset_id: Identifier
    filename: str
    sha256: Digest
    size_bytes: int = Field(ge=1)
    content_type: str
    kind: ArtifactKind


class VizPreview(PreviewBase):
    kind: Literal["viz"]
    data: VizDocument
    resources: list[VizResource] = Field(default_factory=list, max_length=20)
    bundle_sha256: Digest | None = None


PreviewResponse = Annotated[ChartPreview | GeoJsonPreview | TablePreview | TextPreview | ContentPreview |
    DocumentPreview | WorkbookPreview | RasterPreview | VizPreview, Field(discriminator="kind")]
PREVIEW_RESPONSE = TypeAdapter(PreviewResponse)
ARTIFACT_RECORD = TypeAdapter(ArtifactRecord)
