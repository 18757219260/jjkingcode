"""Public launch information for an explicitly authorized official AMap SDK."""
from typing import Literal

from pydantic import Field, TypeAdapter

from .protocol import PublicModel


class AmapLaunch(PublicModel):
    session_id: str
    provider: Literal["amap-vector", "amap-imagery"]
    revision: str = Field(pattern=r"^[a-f0-9]{32}$")
    public_key: str = Field(min_length=8, max_length=256)
    service_host: str
    expires_at: float = Field(allow_inf_nan=False)


AMAP_LAUNCH = TypeAdapter(AmapLaunch)
