"""User-submitted geocoding only; no autocomplete, implicit AOI or credentials."""
import unicodedata
from typing import Literal

from pydantic import Field, TypeAdapter, field_validator, model_validator

from .protocol import PublicModel


class MapSearchRequest(PublicModel):
    query: str = Field(min_length=2, max_length=200)
    service_host: str = Field(min_length=3, max_length=253)
    contact: str = Field(min_length=1, max_length=200)
    network_consent: bool = False
    license_confirmed: bool = False

    @field_validator("query")
    @classmethod
    def clean_query(cls, value):
        if any(unicodedata.category(char).startswith("C") for char in value):
            raise ValueError("地名不得包含控制字符")
        value = " ".join(value.split())
        if len(value) < 2:
            raise ValueError("请输入至少两个字符的地名")
        return value

    @model_validator(mode="after")
    def explicit_consent(self):
        if not (self.network_consent and self.license_confirmed):
            raise ValueError("地名搜索须明确同意外发查询并确认服务使用规则")
        return self


class MapSearchInfo(PublicModel):
    session_id: str
    provider: Literal["nominatim"] = "nominatim"
    service_host: str
    enabled: bool
    attribution: str = "© OpenStreetMap contributors · ODbL"
    terms_url: str = "https://operations.osmfoundation.org/policies/nominatim/"


class MapSearchPlace(PublicModel):
    name: str = Field(min_length=1, max_length=500)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


class MapSearchResult(MapSearchInfo):
    results: list[MapSearchPlace] = Field(max_length=5)
    cached: bool


MAP_SEARCH_REQUEST = TypeAdapter(MapSearchRequest)
MAP_SEARCH_RESPONSE = TypeAdapter(MapSearchInfo | MapSearchResult)
