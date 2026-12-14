"""Shared GIS limits, file suffix rules, and error hints across web modules."""
from __future__ import annotations

MAX_MAP_ZOOM = 26
MAX_TILE_AXIS = (1 << MAX_MAP_ZOOM) - 1
MAX_TILE_PNG_BYTES = 512 * 1024

MAX_RASTER_CACHE_BYTES = 4 * 1024 * 1024 * 1024
MAX_RASTER_TILE_CACHE_BYTES = 128 * 1024 * 1024
MAX_RASTER_SOURCE_BYTES = 16 * 1024 * 1024 * 1024
MAX_RASTER_PIXELS = 4_000_000_000
MAX_RASTER_REQUEST_BYTES = 512 * 1024
MAX_ASCII_DEM_BYTES = 256 * 1024 * 1024

FAST_FILE_HASH_THRESHOLD = 64 * 1024 * 1024

DIRECT_RASTER_SUFFIXES = frozenset({".tif", ".tiff", ".geotiff", ".dem", ".hgt", ".asc", ".jp2", ".vrt"})
TEMPORAL_RASTER_SUFFIXES = frozenset({".nc", ".h5", ".hdf"})
RASTER_SUFFIXES = DIRECT_RASTER_SUFFIXES | TEMPORAL_RASTER_SUFFIXES
SHP_SIDECAR_SUFFIXES = frozenset({".shx", ".dbf", ".prj", ".cpg"})
SHP_ALL_SUFFIXES = frozenset({".shp"}) | SHP_SIDECAR_SUFFIXES
VECTOR_PREVIEW_SUFFIXES = frozenset({".geojson", ".shp", ".kml", ".gpx", ".gpkg", ".geoparquet"})
VECTOR_DOWNLOAD_SUFFIXES = frozenset({".shp", ".kml", ".gpx", ".gpkg", ".zip", ".geoparquet"})

CRS_IMPORT_HINT = "（可在地图页上传导入失败提示中点击「指定坐标系 / 编码重导」手动指定 EPSG 或属性表编码）"
