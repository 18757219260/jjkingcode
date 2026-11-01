"""Shared provider identities; these identifiers never authorize network access."""
from typing import Literal

BasemapId = Literal["none", "tianditu-vector", "tianditu-imagery", "amap-vector", "amap-imagery", "osm", "esri-imagery"]
