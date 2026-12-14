"""Lightweight raster header sniffers shared across web previews, workers, and Read tool."""
from __future__ import annotations

import math
from pathlib import Path
import re

TIFF_MAGICS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
JP2_MAGICS = (b"\x00\x00\x00\x0cjP  \r\n\x87\n", b"\xff\x4f\xff\x51")
SRTM_HGT_SIZES = frozenset({
    1201 * 1201 * 2,
    3601 * 3601 * 2,
    1201 * 601 * 2,
    3601 * 1801 * 2,
})
SRTM_HGT_NAME_RE = re.compile(r"^[NSns]\d{2}[EWew]\d{3}\.hgt$")
DEM_DRIVERS = frozenset({"USGSDEM", "SRTMHGT", "AAIGrid"})

_AAIGRID_HEADER_KEYS = frozenset({
    "ncols",
    "nrows",
    "xllcorner",
    "xllcenter",
    "yllcorner",
    "yllcenter",
    "cellsize",
    "dx",
    "dy",
    "nodata_value",
})


def has_tiff_magic(head: bytes) -> bool:
    return len(head) >= 4 and head[:4] in TIFF_MAGICS


def has_jp2_magic(head: bytes) -> bool:
    return any(head.startswith(magic) for magic in JP2_MAGICS)


def _parse_usgs_int(field: str, *, allow_blank: bool = False) -> int | None:
    stripped = field.strip()
    if not stripped:
        if allow_blank:
            return None
        raise ValueError("empty USGS DEM field")
    return int(stripped)


def is_usgs_dem_header(head: bytes) -> bool:
    """Validate the 1024-byte USGS DEM Type A ASCII record."""
    if len(head) < 1024:
        return False
    block = head[:1024]
    if b"\x00" in block:
        return False
    try:
        text = block.decode("ascii")
    except UnicodeDecodeError:
        return False
    if any(ord(ch) < 32 and ch not in "\r\n\t" for ch in text):
        return False
    try:
        level = _parse_usgs_int(text[144:150], allow_blank=True)
        if level is not None and level not in (1, 2, 3):
            return False
        pattern = _parse_usgs_int(text[150:156], allow_blank=True)
        if pattern is not None and pattern not in (1, 2):
            return False
        planimetric = _parse_usgs_int(text[156:162])
        if planimetric not in (0, 1, 2, 3):
            return False
        ground_units = _parse_usgs_int(text[528:534])
        if ground_units not in (0, 1, 2, 3):
            return False
        elev_units = _parse_usgs_int(text[534:540])
        if elev_units not in (1, 2):
            return False
        poly_sides = _parse_usgs_int(text[540:546])
        if poly_sides != 4:
            return False
        rows = _parse_usgs_int(text[852:858])
        cols = _parse_usgs_int(text[858:864])
        return rows is not None and cols is not None and rows >= 1 and cols >= 1
    except ValueError:
        return False


def is_aaigrid_header(head: bytes) -> bool:
    """Validate an Esri ASCII Grid header containing ncols, nrows, xll/yll, and cellsize (or dx/dy)."""
    if not head:
        return False
    chunk = head[:1024]
    if b"\x00" in chunk:
        return False
    try:
        text = chunk.decode("utf-8")
    except UnicodeDecodeError:
        return False

    parsed: dict[str, float] = {}
    scanned = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        scanned += 1
        if scanned > 12:
            break
        parts = line.split()
        if len(parts) != 2:
            break
        key = parts[0].lower()
        if key not in _AAIGRID_HEADER_KEYS:
            break
        try:
            val = float(parts[1])
        except ValueError:
            return False
        if not math.isfinite(val):
            return False
        if key in {"ncols", "nrows"}:
            try:
                ival = int(parts[1])
            except ValueError:
                return False
            if ival < 1:
                return False
            parsed[key] = float(ival)
        else:
            parsed[key] = val

    if "ncols" not in parsed or "nrows" not in parsed:
        return False
    if "xllcorner" not in parsed and "xllcenter" not in parsed:
        return False
    if "yllcorner" not in parsed and "yllcenter" not in parsed:
        return False
    has_cellsize = "cellsize" in parsed and parsed["cellsize"] > 0
    has_dxdy = "dx" in parsed and "dy" in parsed and parsed["dx"] > 0 and parsed["dy"] > 0
    return has_cellsize or has_dxdy


def is_srtm_hgt_meta(filename: str, size_bytes: int | None = None) -> bool:
    name = Path(filename).name
    if not SRTM_HGT_NAME_RE.fullmatch(name):
        return False
    if size_bytes is not None and size_bytes not in SRTM_HGT_SIZES:
        return False
    return True


def normalize_srtm_hgt_name(filename: str) -> str:
    stem = Path(filename).stem.upper()
    return f"{stem}.hgt"


def classify_direct_raster_head(filename: str, head: bytes, *, size_bytes: int | None = None) -> str | None:
    suffix = Path(filename).suffix.lower()
    if suffix in {".tif", ".tiff", ".geotiff"}:
        return "GTiff" if has_tiff_magic(head) else None
    if suffix == ".jp2":
        return "JP2OpenJPEG" if has_jp2_magic(head) else None
    if suffix == ".dem":
        if has_tiff_magic(head):
            return "GTiff"
        if is_usgs_dem_header(head):
            return "USGSDEM"
        if is_aaigrid_header(head):
            return "AAIGrid"
        return None
    if suffix == ".hgt":
        return "SRTMHGT" if is_srtm_hgt_meta(filename, size_bytes) else None
    if suffix == ".asc":
        return "AAIGrid" if is_aaigrid_header(head) else None
    if suffix == ".vrt":
        return "VRT"
    return None
