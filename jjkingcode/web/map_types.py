"""Shared provider identities; these identifiers never authorize network access."""
from typing import Literal

BasemapId = Literal[
    "none",
    "amap-vector",
    "amap-imagery",
    "osm",
    "tianditu-vector",
    "tianditu-imagery",
    "mapbox-imagery",
    "google-imagery",
    "esri-imagery",
]
