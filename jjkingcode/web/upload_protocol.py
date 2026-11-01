"""Typed HTTP upload contracts; media and general data have separate limits."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter

from .protocol import Identifier, PublicModel, RequestKey

Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
UploadStatus = Literal["uploading", "finalizing", "completed", "cancelled", "expired", "failed"]
UploadKind = Literal["media", "data"]


class UploadCreate(PublicModel):
    session_id: Identifier
    request_key: RequestKey
    filename: str = Field(min_length=1, max_length=240)
    content_type: str = Field(min_length=1, max_length=160)
    size_bytes: int = Field(ge=1, le=512 * 1024 * 1024)
    kind: UploadKind = "media"
    sha256: Sha256 | None = None
    chunk_hashes: list[Sha256] = Field(default_factory=list, max_length=1024)


class UploadPartInfo(PublicModel):
    number: int = Field(ge=0, le=1023)
    size_bytes: int = Field(ge=1, le=750 * 1024)
    sha256: Sha256


class UploadInfo(PublicModel):
    id: Identifier
    session_id: Identifier
    kind: UploadKind
    filename: str
    content_type: str
    size_bytes: int
    expected_sha256: Sha256 | None
    chunk_hashes: list[Sha256] = Field(default_factory=list, max_length=1024)
    sha256: Sha256 | None
    chunk_size: int
    chunk_count: int
    asset_id: Identifier
    status: UploadStatus
    received_bytes: int
    parts: list[UploadPartInfo] = Field(default_factory=list, max_length=1024)
    created_at: float
    updated_at: float
    expires_at: float
    error: str


class UploadedAttachment(PublicModel):
    id: Identifier
    session_id: Identifier
    filename: str
    content_type: str
    size: int
    status: str
    text: str | None
    metadata: dict[str, JsonValue]


class DataAssetInfo(PublicModel):
    id: Identifier
    session_id: Identifier
    filename: str
    content_type: str
    size_bytes: int
    sha256: Sha256
    scope: Literal["upload", "input"]
    metadata: dict[str, JsonValue]
    created_at: float


class UploadReply(PublicModel):
    intent: UploadInfo
    attachment: UploadedAttachment | None = None
    asset: DataAssetInfo | None = None


class UploadIndex(PublicModel):
    uploads: list[UploadInfo]


class DataAssetIndex(PublicModel):
    assets: list[DataAssetInfo]


class UploadLimits(PublicModel):
    media_max_bytes: int
    data_max_bytes: int
    chunk_bytes: int
    active_intents: int
    queue_max_files: int = 10
    parallel_uploads: int = 2
    media_temp_bytes: int
    data_temp_bytes: int
    user_data_bytes: int
    ttl_seconds: int
    assembly_reservation_factor: int = 2


UPLOAD_RESPONSE = TypeAdapter(UploadReply | UploadIndex | DataAssetIndex | UploadLimits)
UPLOAD_CREATE = TypeAdapter(UploadCreate)
