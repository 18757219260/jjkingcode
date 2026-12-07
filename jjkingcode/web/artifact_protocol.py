"""Owned, bounded preview responses shared by the API and the workbench."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, JsonValue, TypeAdapter, field_validator, model_serializer, model_validator

from .protocol import Identifier, PublicModel
from .vector_tile_protocol import VectorTileInfo
from .viz_protocol import Digest, VizChartData, VizDocument

ArtifactKind = Literal["chart", "geojson", "table", "text", "json", "html", "image", "audio", "download", "document", "workbook", "raster", "viz", "vector_tiles"]
PublicationAction = Literal["preview", "download"]


def _publication_path(value: str) -> str:
    from pathlib import PureWindowsPath
    from jjkingcode.common.media import MediaError
    from .run_requests import relative_path
    if PureWindowsPath(value).drive:
        raise MediaError('请使用当前任务内的相对文件路径', code="workspace_path_denied", status=403)
    if value.startswith("./"):
        value = value[2:]
    return relative_path(value)


ScopeKey = Annotated[str, Field(min_length=1, max_length=160, pattern=r'^[A-Za-z0-9][A-Za-z0-9_.:-]*$')]
Label = Annotated[str, Field(min_length=1, max_length=120, pattern=r'^[^\x00-\x1f\x7f/\\?#=@]+$')]


class PublicationProvenance(PublicModel):
    """Public labels/versions and processing parameters, never credentials or private URLs."""
    model_config = ConfigDict(allow_inf_nan=False)
    inputs: list[Label] = Field(default_factory=list, max_length=20)
    input_versions: list[Label] = Field(default_factory=list, max_length=20)
    parameters: dict[Label, Label | int | float | bool] = Field(default_factory=dict, max_length=20)


class PublicationScope(PublicModel):
    scope_key: ScopeKey | None = None
    provenance: PublicationProvenance | None = None

    def publish_options(self):
        return self.model_dump(include={'scope_key', 'provenance'}, exclude_none=True, exclude_unset=True)


class PublicationItem(PublicationScope):
    file_path: str = Field(min_length=1, max_length=1024)
    title: str = Field(default='', max_length=200)
    group: str = Field(default='', max_length=120)
    actions: list[PublicationAction] | None = Field(default=None, min_length=1, max_length=2)

    @field_validator('file_path')
    @classmethod
    def local_path(cls, value):
        return _publication_path(value)

    @model_validator(mode='after')
    def unique_actions(self):
        if self.actions is not None and len(set(self.actions)) != len(self.actions):
            raise ValueError('请使用互不重复的展示动作')
        return self


class PublicationRequest(PublicationScope):
    file_path: str | None = Field(default=None, min_length=1, max_length=1024)
    title: str = Field(default='', max_length=200)
    items: list[PublicationItem] | None = Field(default=None, min_length=1, max_length=20)

    @field_validator('file_path')
    @classmethod
    def local_path(cls, value):
        return _publication_path(value) if value is not None else None

    @model_validator(mode='after')
    def one_mode(self):
        if (self.file_path is None) == (self.items is None):
            raise ValueError('请提供单个file_path或批量items中的一种')
        return self


class PublicationReceipt(PublicModel):
    index: int = Field(ge=0, le=19)
    id: Identifier
    actions: list[PublicationAction] = Field(min_length=1, max_length=2)


class PublicationFailure(PublicModel):
    index: int = Field(ge=0, le=19)
    code: str = Field(min_length=1, max_length=64, pattern=r'^[a-z][a-z0-9_]*$')


class ArtifactPublication(PublicModel):
    version: Literal[1] = 1
    status: Literal['published', 'partial', 'error']
    artifacts: list[PublicationReceipt] = Field(default_factory=list, max_length=20)
    errors: list[PublicationFailure] = Field(default_factory=list, max_length=20)

    @model_validator(mode='after')
    def consistent(self):
        indices = [item.index for item in [*self.artifacts, *self.errors]]
        if not indices or len(indices) > 20 or len(set(indices)) != len(indices):
            raise ValueError('每个发布条目须有唯一的结果')
        status = 'partial' if self.artifacts and self.errors else 'published' if self.artifacts else 'error'
        if self.status != status:
            raise ValueError('发布状态须与逐项结果一致')
        return self


class ArtifactRecord(PublicModel):
    # Unscoped records from legacy clients and databases remain valid.
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    scope_key: ScopeKey | None = None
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
    kind: Literal["html", "image", "audio", "download"]


class DocumentPreview(PreviewBase):
    model_config = ConfigDict(json_schema_serialization_defaults_required=False)
    kind: Literal["document"]
    page: int = Field(ge=1, le=500)
    page_count: int = Field(ge=0, le=500)
    text: str
    status: Literal["text_extracted", "needs_ocr", "empty_document"]
    renderable: bool = False


class WorkbookPreview(PreviewBase):
    kind: Literal["workbook"]
    sheets: list[str] = Field(max_length=10)
    sheet: str
    columns: list[str] = Field(max_length=32)
    rows: list[list[str]] = Field(max_length=200)


class RasterPreview(PreviewBase):
    kind: Literal["raster"]
    reason: str = "TIFF签名已识别；空间元数据、瓦片与像元查询由可选栅格服务核验，未定义CRS时不会猜测位置。"


class VectorTilesPreview(PreviewBase):
    kind: Literal["vector_tiles"]
    info: VectorTileInfo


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
    DocumentPreview | WorkbookPreview | RasterPreview | VectorTilesPreview | VizPreview, Field(discriminator="kind")]
PREVIEW_RESPONSE = TypeAdapter(PreviewResponse)
ARTIFACT_RECORD = TypeAdapter(ArtifactRecord)
