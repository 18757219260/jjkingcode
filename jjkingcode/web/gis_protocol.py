"""Explicit online-map consent; response models never contain credentials."""
from typing import Literal

from pydantic import Field, SecretStr, TypeAdapter, model_validator

from .gis_constants import MAX_MAP_ZOOM
from .map_types import BasemapId
from .protocol import PublicModel


class GisProviderConfig(PublicModel):
    enabled: bool = False
    network_consent: bool = False
    license_confirmed: bool = False
    key: SecretStr | None = Field(default=None, max_length=256)
    security_key: SecretStr | None = Field(default=None, max_length=256)
    clear_credentials: bool = False
    public_web_key_allowed: bool = False
    contact: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def explicit_consent(self):
        if self.enabled and not (self.network_consent and self.license_confirmed):
            raise ValueError("启用底图须明确同意联网并确认服务使用资格")
        if self.clear_credentials and (self.key is not None or self.security_key is not None):
            raise ValueError("清除凭据不能同时提供新凭据")
        return self


class GisProviderInfo(PublicModel):
    provider: BasemapId
    title: str
    renderer: Literal["leaflet", "amap"]
    implemented: bool
    attribution: str
    terms_url: str
    max_zoom: int = Field(ge=0, le=MAX_MAP_ZOOM)
    layers: list[str]
    requires_key: bool
    key_configured: bool
    security_key_configured: bool
    enabled: bool
    status: Literal["disabled", "missing_key", "license_required", "adapter_pending", "ready_unverified", "error", "rate_limited"]
    message: str
    revision: str | None
    expires_at: float | None
    contact: str
    network_consent: bool
    license_confirmed: bool
    public_web_key_allowed: bool


class GisProviderList(PublicModel):
    session_id: str
    providers: list[GisProviderInfo]
    cache_max_bytes: int
    tile_max_bytes: int


GIS_CONFIG = TypeAdapter(GisProviderConfig)
GIS_PROVIDERS = TypeAdapter(GisProviderList)
