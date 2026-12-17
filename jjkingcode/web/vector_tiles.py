"""Owner-scoped SQLite R-Tree vector tile & feature-identify service for large vector datasets."""
from __future__ import annotations

from collections import Counter, OrderedDict
from contextlib import closing
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import zipfile

from jjkingcode.common.media import MediaError
from .gis_constants import CRS_IMPORT_HINT, SHP_ALL_SUFFIXES
from .raster_worker import _gcj_to_wgs_np, _wgs_to_gcj_np
from .tile_cache import ByteLruCache
from .vector_tile_protocol import (
    VectorFieldStats,
    VectorFieldStatsItem,
    VectorPointInfo,
    VectorSearchItem,
    VectorSearchResult,
    VectorTileInfo,
)

MAX_TILED_VECTOR_BYTES = 256 * 1024 * 1024
MAX_TILED_VECTOR_FEATURES = 500_000
OUTLINE_MIN_ZOOM = 13
LABEL_MIN_ZOOM = 13
MAX_CACHED_INDEXES = 48
MAX_CACHE_DISK_BYTES = 2 * 1024 * 1024 * 1024
MAX_TILE_CACHE_BYTES = 128 * 1024 * 1024
VECTOR_INDEX_SCHEMA_VERSION = 2
_SSAA_SCALE = 2
_DENSE_TILE_THRESHOLD = 15_000
_MACRO_DRAW_LIMIT = 12_000
_MICRO_BATCH_SIZE = 20_000
_BATCH_SIZE = 5000
_MERCATOR_LAT_LIMIT = 85.05112877980659
_FONT_CACHE_LOCK = threading.Lock()
_FONT_CACHE_MAX = 64
_FONT_CACHE: dict[int, object] = {}

_ALLOWED_VECTOR_SUFFIXES = frozenset({
    ".geojson", ".json", ".shp", ".shx", ".dbf", ".prj", ".cpg", ".kml", ".gpx", ".gpkg",
    ".parquet", ".geoparquet",
})
_GDB_INTERNAL_SUFFIXES = frozenset({
    ".gdbtable", ".gdbtablx", ".gdbindexes", ".atx", ".freelist", ".horizon", ".spx",
})
_GDB_INTERNAL_NAMES = frozenset({"gdb", "timestamps"})
_PRIMARY_VECTOR_PRIORITY = (".shp", ".gpkg", ".geoparquet", ".parquet", ".geojson", ".kml", ".gpx", ".json")
_LABEL_FIELD_CANDIDATES = (
    "name", "Name", "NAME", "plot_name", "PLOT_NAME",
    "MC", "DKMC", "DKBM", "label", "TITLE", "title", "id", "ID",
)

CATEGORICAL_PALETTE = (
    "#2563eb", "#059669", "#d97706", "#7c3aed", "#db2777", "#0891b2",
    "#65a30d", "#ea580c", "#4f46e5", "#0d9488", "#e11d48", "#0284c7",
)
NUMERIC_RAMP = ("#bae6fd", "#60a5fa", "#2563eb", "#1d4ed8", "#1e3a8a")

_EMPTY_PNG_CACHE: bytes | None = None


def _empty_tile_png() -> bytes:
    global _EMPTY_PNG_CACHE
    if _EMPTY_PNG_CACHE is None:
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGBA", (256, 256), (0, 0, 0, 0)).save(buf, format="PNG", optimize=True)
        _EMPTY_PNG_CACHE = buf.getvalue()
    return _EMPTY_PNG_CACHE


def _parse_hex_rgb(color: str) -> tuple[int, int, int]:
    clean = (color or "").strip().lstrip("#")
    if len(clean) != 6:
        return (37, 99, 235)
    try:
        return (int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))
    except ValueError:
        return (37, 99, 235)


def _normalize_prop_value(val):
    if val is None:
        return None
    if hasattr(val, "item"):
        try:
            val = val.item()
        except Exception:
            pass
    if val is None:
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    if hasattr(val, "isoformat"):
        try:
            text = val.isoformat()
            return None if text == "NaT" else text
        except Exception:
            pass
    if isinstance(val, (str, int, float, bool)):
        return val
    return str(val)


def _tile_bounds_wgs84(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = float(1 << z)
    lon_left = x / n * 360.0 - 180.0
    lon_right = (x + 1) / n * 360.0 - 180.0
    lat_top = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    lat_bottom = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return lon_left, lat_bottom, lon_right, lat_top


def _lonlat_to_tile_px(lon_arr, lat_arr, *, z: int, x: int, y: int, datum: str):
    import numpy as np

    if datum == "gcj02":
        lon_arr, lat_arr = _wgs_to_gcj_np(lon_arr, lat_arr)
    n = float(1 << z)
    px = ((lon_arr + 180.0) / 360.0 * n - x) * 256.0
    clamped = np.clip(lat_arr, -_MERCATOR_LAT_LIMIT, _MERCATOR_LAT_LIMIT)
    sin_y = np.sin(np.radians(clamped))
    merc_y = 0.5 - np.log((1.0 + sin_y) / (1.0 - sin_y)) / (4.0 * math.pi)
    py = (merc_y * n - y) * 256.0
    return px, py


def _pick_feature_label(props: dict, fid: int) -> str:
    for key in _LABEL_FIELD_CANDIDATES:
        val = props.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()[:120]
    return f"要素 #{fid}"


def _get_label_font(size: int = 11):
    with _FONT_CACHE_LOCK:
        cached = _FONT_CACHE.get(size)
        if cached is not None:
            return cached
    from PIL import ImageFont

    candidates: list[str] = []
    env_font = os.environ.get("JJKINGCODE_LABEL_FONT", "").strip()
    if env_font:
        candidates.append(env_font)
    candidates.extend([
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "/mnt/c/Windows/Fonts/msyh.ttc",
        "/mnt/c/Windows/Fonts/Deng.ttf",
        "/mnt/c/Windows/Fonts/simhei.ttf",
        "/mnt/c/Windows/Fonts/simsun.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
    ])
    loaded = None
    for candidate in candidates:
        p = Path(candidate)
        if p.is_file():
            try:
                loaded = ImageFont.truetype(str(p), size=size)
                break
            except Exception:
                continue
    if loaded is None:
        loaded = ImageFont.load_default()
    with _FONT_CACHE_LOCK:
        _FONT_CACHE.pop(size, None)
        _FONT_CACHE[size] = loaded
        while len(_FONT_CACHE) > _FONT_CACHE_MAX:
            _FONT_CACHE.pop(next(iter(_FONT_CACHE)))
        return loaded


def _pick_default_label_field(raw_fields: list[str], nonnull_counts: dict[str, int]) -> str | None:
    lower_map = {f.casefold(): f for f in raw_fields if nonnull_counts.get(f, 0) > 0}
    for cand in _LABEL_FIELD_CANDIDATES:
        hit = lower_map.get(cand.casefold())
        if hit:
            return hit
    for f in raw_fields:
        if nonnull_counts.get(f, 0) > 0:
            return f
    return None


def inspect_geoparquet_meta(path: Path) -> dict | None:
    """Return GeoParquet 'geo' metadata dict if Parquet file contains WKB geometry, else None."""
    try:
        import pyarrow.parquet as pq
        meta = pq.ParquetFile(str(path)).schema_arrow.metadata or {}
        raw_geo = meta.get(b"geo")
        if not raw_geo:
            return None
        parsed = json.loads(raw_geo.decode("utf-8"))
        if not isinstance(parsed, dict) or not parsed.get("primary_column"):
            return None
        cols = parsed.get("columns")
        if not isinstance(cols, dict) or parsed["primary_column"] not in cols:
            return None
        return parsed
    except Exception:
        return None


def _resolve_vector_entry_in_dir(directory: Path) -> Path:
    gdb_dirs = sorted(p for p in directory.rglob("*.gdb") if p.is_dir())
    if gdb_dirs:
        return gdb_dirs[0]
    files = [p for p in directory.rglob("*") if p.is_file()]
    if not files:
        raise MediaError("压缩包或目录中未找到有效矢量文件", code="invalid_vector", status=422)
    for ext in _PRIMARY_VECTOR_PRIORITY:
        matches = sorted(p for p in files if p.suffix.lower() == ext)
        if ext == ".parquet":
            matches = [m for m in matches if inspect_geoparquet_meta(m) is not None]
        if matches:
            return matches[0]
    raise MediaError("未找到可识别的矢量主文件（.shp / .gpkg / .gdb / .geoparquet / .geojson / .kml / .gpx）", code="invalid_vector", status=422)


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    total_size = 0
    with zipfile.ZipFile(zip_path, "r") as archive:
        entries = archive.infolist()
        if len(entries) > 1024 or sum(i.file_size for i in entries) > MAX_TILED_VECTOR_BYTES * 2:
            raise MediaError("矢量 ZIP 压缩包条目过多或解压体积超限", code="vector_too_large", status=413)
        for item in entries:
            name = item.filename
            path = PurePosixPath(name)
            parts = name.rstrip("/").split("/")
            mode = item.external_attr >> 16
            if (
                path.is_absolute()
                or PureWindowsPath(name).drive
                or "\\" in name
                or len(name) > 1024
                or len(parts) > 8
                or any(part in {"", ".", ".."} for part in parts)
                or (item.flag_bits & 1)
            ):
                raise MediaError("ZIP 包含非法路径、盘符或加密条目", code="invalid_vector", status=422)
            if stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}:
                raise MediaError("ZIP 不允许符号链接或特殊文件", code="invalid_vector", status=422)
            if item.is_dir():
                continue
            in_gdb = any(seg.casefold().endswith(".gdb") for seg in parts[:-1])
            ext_lower = path.suffix.lower()
            name_lower = path.name.lower()
            allowed_gdb = in_gdb and (ext_lower in _GDB_INTERNAL_SUFFIXES or name_lower in _GDB_INTERNAL_NAMES)
            if not allowed_gdb and ext_lower not in _ALLOWED_VECTOR_SUFFIXES:
                raise MediaError("ZIP 仅支持矢量数据文件，不接受脚本或嵌套压缩包", code="invalid_vector", status=422)
            target = (dest_dir / Path(*parts)).resolve()
            if dest_dir.resolve() not in target.parents:
                raise MediaError("ZIP 路径越界", code="invalid_vector", status=422)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as src, target.open("wb") as dst:
                while chunk := src.read(256 * 1024):
                    total_size += len(chunk)
                    if total_size > MAX_TILED_VECTOR_BYTES * 2:
                        raise MediaError("ZIP 实际解压内容超过安全上限", code="vector_too_large", status=413)
                    dst.write(chunk)
    return _resolve_vector_entry_in_dir(dest_dir)


class VectorTileService:
    """Thread-safe persistent owner-scoped vector R-Tree cache and XYZ PNG renderer."""

    def __init__(
        self,
        *,
        cache_dir: Path | None = None,
        max_indexes: int = MAX_CACHED_INDEXES,
        max_cache_bytes: int = MAX_CACHE_DISK_BYTES,
        max_tile_bytes: int = MAX_TILE_CACHE_BYTES,
    ):
        self._temporary: tempfile.TemporaryDirectory | None = None
        if cache_dir is not None:
            self.root = Path(cache_dir)
            self.root.mkdir(parents=True, exist_ok=True)
            os.chmod(self.root, 0o700)
        else:
            from . import db
            if getattr(db, "_engine", None) is not None:
                self.root = db.repo.data_directory() / "cache" / "vector_tiles"
                self.root.mkdir(parents=True, exist_ok=True)
                os.chmod(self.root, 0o700)
            else:
                self._temporary = tempfile.TemporaryDirectory(prefix="jjkingcode-vector-tile-cache-")
                self.root = Path(self._temporary.name)
                os.chmod(self.root, 0o700)
        self.max_indexes = max_indexes
        self.max_cache_bytes = max_cache_bytes
        self.max_tile_bytes = max_tile_bytes
        self._lock = threading.RLock()
        self._conn_lock = threading.Lock()
        self._conn_local = threading.local()
        self._all_conns: set[tuple[str, sqlite3.Connection]] = set()
        self._indexes: OrderedDict[str, dict] = OrderedDict()
        self._tile_cache = ByteLruCache(max_tile_bytes)

    def _ro_conn(self, tile_id: str, db_path: Path) -> sqlite3.Connection:
        cache: OrderedDict | None = getattr(self._conn_local, "conns", None)
        if cache is None:
            cache = OrderedDict()
            self._conn_local.conns = cache
        key = (tile_id, str(db_path))
        conn = cache.get(key)
        if conn is not None:
            try:
                conn.execute("SELECT 1")
                cache.move_to_end(key)
                return conn
            except sqlite3.Error:
                cache.pop(key, None)
                with self._conn_lock:
                    self._all_conns.discard((tile_id, conn))
                try:
                    conn.close()
                except Exception:
                    pass
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True, check_same_thread=False)
        conn.execute("PRAGMA mmap_size=67108864")
        conn.execute("PRAGMA cache_size=-16384")
        while len(cache) >= 8:
            (ev_tid, _), ev_conn = cache.popitem(last=False)
            with self._conn_lock:
                self._all_conns.discard((ev_tid, ev_conn))
            try:
                ev_conn.close()
            except Exception:
                pass
        cache[key] = conn
        with self._conn_lock:
            self._all_conns.add((tile_id, conn))
        return conn

    def _close_tile_conns(self, tile_id: str) -> None:
        local_cache: OrderedDict | None = getattr(self._conn_local, "conns", None)
        if local_cache is not None:
            for k in [k for k in local_cache if k[0] == tile_id]:
                local_cache.pop(k, None)
        with self._conn_lock:
            to_close = [item for item in self._all_conns if item[0] == tile_id]
            for item in to_close:
                self._all_conns.discard(item)
        for _, conn in to_close:
            try:
                conn.close()
            except Exception:
                pass

    def close(self):
        with self._lock:
            with self._conn_lock:
                conns = list(self._all_conns)
                self._all_conns.clear()
            for _, conn in conns:
                try:
                    conn.close()
                except Exception:
                    pass
            local_cache = getattr(self._conn_local, "conns", None)
            if local_cache is not None:
                local_cache.clear()
            self._indexes.clear()
            self._tile_cache.clear()
            if self._temporary is not None:
                try:
                    self._temporary.cleanup()
                except Exception:
                    pass

    @staticmethod
    def _serialize_fields_lookup(fields_lookup: dict) -> dict:
        serialized: dict = {}
        for fname, spec in fields_lookup.items():
            if spec["kind"] == "categorical":
                serialized[fname] = {
                    "kind": "categorical",
                    "map": {k: list(v) for k, v in spec["map"].items()},
                }
            elif spec["kind"] == "numeric":
                serialized[fname] = {
                    "kind": "numeric",
                    "breaks": [[lo, hi, list(rgb)] for lo, hi, rgb in spec["breaks"]],
                }
        return serialized

    @staticmethod
    def _deserialize_fields_lookup(raw: dict) -> dict:
        restored: dict = {}
        for fname, spec in raw.items():
            if spec.get("kind") == "categorical":
                restored[fname] = {
                    "kind": "categorical",
                    "map": {k: tuple(v) for k, v in spec.get("map", {}).items()},
                }
            elif spec.get("kind") == "numeric":
                restored[fname] = {
                    "kind": "numeric",
                    "breaks": [(float(lo), float(hi), tuple(rgb)) for lo, hi, rgb in spec.get("breaks", [])],
                }
        return restored

    def _write_disk_meta(self, entry: dict) -> None:
        meta_path: Path = entry["work_dir"] / "meta.json"
        payload = {
            "schema_version": VECTOR_INDEX_SCHEMA_VERSION,
            "tile_id": entry["tile_id"],
            "info": entry["info"],
            "fields_lookup": self._serialize_fields_lookup(entry["fields_lookup"]),
            "indexed_fields": sorted(entry["indexed_fields"]),
            "created_at": entry.get("created_at", time.time()),
            "last_accessed_at": entry.get("last_accessed_at", time.time()),
            "db_size_bytes": entry.get("db_size_bytes", 0),
        }
        tmp = entry["work_dir"] / f".meta.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, meta_path)

    def _load_disk_entry(self, tile_id: str) -> dict | None:
        index_dir = self.root / tile_id
        meta_path = index_dir / "meta.json"
        db_path = index_dir / "index.sqlite3"
        if not meta_path.is_file() or not db_path.is_file():
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if meta.get("schema_version") != VECTOR_INDEX_SCHEMA_VERSION or meta.get("tile_id") != tile_id:
            return None
        now_wall = time.time()
        entry = {
            "tile_id": tile_id,
            "db_path": db_path,
            "work_dir": index_dir,
            "info": meta["info"],
            "fields_lookup": self._deserialize_fields_lookup(meta.get("fields_lookup", {})),
            "indexed_fields": set(meta.get("indexed_fields", [])),
            "stats_cache": {},
            "created_at": float(meta.get("created_at", now_wall)),
            "last_accessed_at": now_wall,
            "db_size_bytes": int(meta.get("db_size_bytes", db_path.stat().st_size)),
            "last": time.monotonic(),
        }
        if now_wall - float(meta.get("last_accessed_at", 0.0)) >= 60.0:
            try:
                self._write_disk_meta(entry)
            except Exception:
                pass
        return entry

    def _evict_indexes_if_needed(self):
        while len(self._indexes) >= self.max_indexes:
            old_id, _entry = self._indexes.popitem(last=False)
            self._close_tile_conns(old_id)
            self._tile_cache.delete_where(lambda key, oid=old_id: key[0] == oid)

    def _evict_disk_if_needed(self) -> None:
        if not self.root.is_dir():
            return
        disk_entries: list[tuple[float, str, Path, int]] = []
        total_bytes = 0
        for child in self.root.iterdir():
            if not child.is_dir() or child.name.startswith("."):
                continue
            meta_file = child / "meta.json"
            db_file = child / "index.sqlite3"
            if not meta_file.is_file() or not db_file.is_file():
                continue
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                size_b = int(meta.get("db_size_bytes") or db_file.stat().st_size)
                last_at = float(meta.get("last_accessed_at") or meta_file.stat().st_mtime)
            except Exception:
                size_b = db_file.stat().st_size if db_file.exists() else 0
                last_at = 0.0
            total_bytes += size_b
            disk_entries.append((last_at, child.name, child, size_b))

        disk_entries.sort(key=lambda item: item[0])
        count = len(disk_entries)
        for _last_at, old_id, old_dir, size_b in disk_entries:
            if count <= self.max_indexes and total_bytes <= self.max_cache_bytes:
                break
            self._indexes.pop(old_id, None)
            self._close_tile_conns(old_id)
            self._tile_cache.delete_where(lambda key, oid=old_id: key[0] == oid)
            shutil.rmtree(old_dir, ignore_errors=True)
            count -= 1
            total_bytes -= size_b

    def _get_index(self, tile_id: str) -> dict:
        with self._lock:
            entry = self._indexes.get(tile_id)
            if entry is None:
                disk_entry = self._load_disk_entry(tile_id)
                if disk_entry is not None:
                    self._evict_indexes_if_needed()
                    self._indexes[tile_id] = disk_entry
                    entry = disk_entry
            if entry is None or not entry["db_path"].is_file():
                raise MediaError("矢量瓦片索引不存在或已过期，请重新打开文件", code="vector_tile_not_found", status=404)
            entry["last"] = time.monotonic()
            self._indexes.move_to_end(tile_id)
            return entry

    @staticmethod
    def _resolve_crs_transformer(
        declared_crs_raw,
        *,
        suffix: str,
        crs: str | None,
        override_crs: bool,
        warnings: list[str],
    ):
        from pyproj import CRS, Transformer

        src_crs: CRS | None = None
        if override_crs and crs:
            try:
                src_crs = CRS.from_user_input(crs)
            except Exception as exc:
                raise MediaError(f"指定的坐标系 '{crs}' 无法识别", code="invalid_crs", status=400) from exc
        elif declared_crs_raw:
            try:
                src_crs = CRS.from_json_dict(declared_crs_raw) if isinstance(declared_crs_raw, dict) else CRS.from_user_input(declared_crs_raw)
            except Exception:
                src_crs = None
        if src_crs is None and crs:
            try:
                src_crs = CRS.from_user_input(crs)
            except Exception as exc:
                raise MediaError(f"指定的坐标系 '{crs}' 无法识别", code="invalid_crs", status=400) from exc
        if src_crs is None:
            if suffix in {".geojson", ".json", ".kml", ".gpx", ".parquet", ".geoparquet"}:
                src_crs = CRS.from_epsg(4326)
                warnings.append("源数据未声明 CRS，已按 WGS84 (EPSG:4326) 经纬度渲染。")
            else:
                raise MediaError(f"矢量文件缺少坐标系定义（.prj / CRS）。{CRS_IMPORT_HINT}", code="missing_crs", status=422)

        wgs84 = CRS.from_epsg(4326)
        transformer = Transformer.from_crs(src_crs, wgs84, always_xy=True) if src_crs != wgs84 else None
        auth = src_crs.to_authority()
        source_crs_label = ":".join(auth) if auth else (src_crs.name or str(src_crs))
        return transformer, source_crs_label

    def _build_index_from_geoparquet(
        self,
        *,
        tile_id: str,
        display_name: str,
        source_path: Path,
        work_dir: Path,
        fmt: str,
        crs: str | None = None,
        override_crs: bool = False,
    ) -> dict:
        import pyarrow.parquet as pq

        geo_meta = inspect_geoparquet_meta(source_path)
        if geo_meta is None:
            raise MediaError("Parquet 文件不包含有效的 GeoParquet 空间列元数据", code="invalid_vector", status=422)
        geom_col = str(geo_meta["primary_column"])
        col_meta = geo_meta["columns"].get(geom_col, {})
        encoding_name = str(col_meta.get("encoding") or "WKB").upper()
        if encoding_name != "WKB":
            raise MediaError(f"暂仅支持 WKB 编码的 GeoParquet（当前为 {encoding_name}）", code="invalid_vector", status=422)

        pf = pq.ParquetFile(str(source_path))
        arrow_names = list(pf.schema_arrow.names)
        if geom_col not in arrow_names:
            raise MediaError("GeoParquet 缺少声明的几何列", code="invalid_vector", status=422)
        raw_fields = [name for name in arrow_names if name != geom_col][:64]
        read_cols = [geom_col, *raw_fields]

        warnings: list[str] = []
        transformer, source_crs_label = self._resolve_crs_transformer(
            col_meta.get("crs"),
            suffix=source_path.suffix.lower(),
            crs=crs,
            override_crs=override_crs,
            warnings=warnings,
        )

        def _parquet_batches():
            for batch in pf.iter_batches(batch_size=_BATCH_SIZE, columns=read_cols):
                wkbs = batch.column(0).to_pylist()
                col_arrays = [batch.column(i + 1).to_pylist() for i in range(len(raw_fields))]
                yield wkbs, col_arrays

        return self._ingest_feature_batches(
            tile_id=tile_id,
            display_name=display_name,
            work_dir=work_dir,
            fmt=fmt,
            layer_names=[geom_col],
            selected_layer=geom_col,
            raw_fields=raw_fields,
            batch_iter=_parquet_batches(),
            transformer=transformer,
            source_crs_label=source_crs_label,
            warnings=warnings,
        )

    def _build_index(
        self,
        *,
        tile_id: str,
        display_name: str,
        source_path: Path,
        work_dir: Path,
        fmt: str,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        if source_path.suffix.lower() in {".parquet", ".geoparquet"}:
            return self._build_index_from_geoparquet(
                tile_id=tile_id,
                display_name=display_name,
                source_path=source_path,
                work_dir=work_dir,
                fmt=fmt,
                crs=crs,
                override_crs=override_crs,
            )

        import pyogrio
        import pyogrio.raw

        warnings: list[str] = []
        raw_layers = pyogrio.list_layers(source_path)
        layer_names = [str(name) for name, geom in raw_layers if geom is not None]
        if not layer_names:
            layer_names = [str(name) for name, _ in raw_layers]
        if not layer_names:
            raise MediaError("矢量数据集不包含可渲染图层", code="invalid_vector", status=422)

        selected_layer = layer
        if selected_layer is not None:
            if selected_layer not in layer_names:
                raise MediaError(f"图层 '{selected_layer}' 不存在", code="invalid_vector", status=400)
        elif source_path.suffix.lower() == ".gpx":
            selected_layer = layer_names[0]
            for cand in ("tracks", "routes", "waypoints"):
                if cand in layer_names:
                    _, fids, _, _ = pyogrio.raw.read(
                        source_path, layer=cand, columns=[], max_features=1,
                        read_geometry=False, return_fids=True,
                    )
                    if fids is not None and len(fids) > 0:
                        selected_layer = cand
                        break
        else:
            selected_layer = layer_names[0]
            if len(layer_names) > 1:
                warnings.append(f"数据集包含 {len(layer_names)} 个图层，当前显示「{selected_layer}」。")

        read_kwargs = {}
        if source_path.suffix.lower() == ".shp" and encoding:
            read_kwargs["encoding"] = encoding

        try:
            meta = pyogrio.read_info(source_path, layer=selected_layer, **read_kwargs)
        except TypeError:
            meta = pyogrio.read_info(source_path, layer=selected_layer)

        transformer, source_crs_label = self._resolve_crs_transformer(
            meta.get("crs"),
            suffix=source_path.suffix.lower(),
            crs=crs,
            override_crs=override_crs,
            warnings=warnings,
        )
        raw_fields = [str(f) for f in (meta.get("fields") if meta.get("fields") is not None else [])][:64]

        def _pyogrio_batches():
            offset = 0
            fetched = 0
            while True:
                if fetched >= MAX_TILED_VECTOR_FEATURES:
                    break
                batch_limit = min(_BATCH_SIZE, MAX_TILED_VECTOR_FEATURES - fetched)
                try:
                    _, _, wkbs, col_arrays = pyogrio.raw.read(
                        source_path,
                        layer=selected_layer,
                        columns=raw_fields,
                        skip_features=offset,
                        max_features=batch_limit,
                        read_geometry=True,
                        **read_kwargs,
                    )
                except TypeError:
                    _, _, wkbs, col_arrays = pyogrio.raw.read(
                        source_path,
                        layer=selected_layer,
                        columns=raw_fields,
                        skip_features=offset,
                        max_features=batch_limit,
                        read_geometry=True,
                    )
                except UnicodeDecodeError as exc:
                    raise MediaError(
                        f"属性表文字编码解码失败（可指定 GBK 编码重导）。{CRS_IMPORT_HINT}",
                        code="vector_encoding_error",
                        status=422,
                    ) from exc
                n_rows = len(wkbs)
                if n_rows == 0:
                    break
                yield wkbs, col_arrays
                offset += n_rows
                fetched += n_rows
                if n_rows < batch_limit:
                    break

        return self._ingest_feature_batches(
            tile_id=tile_id,
            display_name=display_name,
            work_dir=work_dir,
            fmt=fmt,
            layer_names=layer_names,
            selected_layer=selected_layer,
            raw_fields=raw_fields,
            batch_iter=_pyogrio_batches(),
            transformer=transformer,
            source_crs_label=source_crs_label,
            warnings=warnings,
        )

    def _ingest_feature_batches(
        self,
        *,
        tile_id: str,
        display_name: str,
        work_dir: Path,
        fmt: str,
        layer_names: list[str],
        selected_layer: str | None,
        raw_fields: list[str],
        batch_iter,
        transformer,
        source_crs_label: str,
        warnings: list[str],
    ) -> dict:
        import numpy as np
        import shapely

        db_path = work_dir / "index.sqlite3"
        conn = sqlite3.connect(str(db_path))
        feature_count = 0
        vertex_count = 0
        geom_types: Counter[str] = Counter()
        minx = math.inf
        miny = math.inf
        maxx = -math.inf
        maxy = -math.inf

        cat_counts: dict[str, Counter[str]] = {name: Counter() for name in raw_fields[:40]}
        cat_overflow: set[str] = set()
        num_samples: dict[str, list[float]] = {name: [] for name in raw_fields[:40]}
        total_nonnull: dict[str, int] = {name: 0 for name in raw_fields[:40]}
        numeric_count: dict[str, int] = {name: 0 for name in raw_fields[:40]}
        attr_buffer: list[tuple[str, int, str | None, float | None]] = []

        try:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute(
                "CREATE TABLE features ("
                "fid INTEGER PRIMARY KEY, "
                "minx REAL NOT NULL, miny REAL NOT NULL, maxx REAL NOT NULL, maxy REAL NOT NULL, "
                "cx REAL NOT NULL, cy REAL NOT NULL, bbox_span REAL NOT NULL, "
                "geom_type TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', area_mu REAL, "
                "wkb BLOB NOT NULL, wkb_coarse BLOB, props_json TEXT NOT NULL)"
            )
            conn.execute("CREATE VIRTUAL TABLE features_rtree USING rtree(id, minx, maxx, miny, maxy)")
            conn.execute(
                "CREATE TABLE feature_attrs ("
                "field_name TEXT NOT NULL, fid INTEGER NOT NULL, "
                "str_val TEXT, num_val REAL, "
                "PRIMARY KEY (field_name, fid)) WITHOUT ROWID"
            )

            for wkbs, col_arrays in batch_iter:
                if feature_count >= MAX_TILED_VECTOR_FEATURES:
                    warnings.append(f"要素数量超过 {MAX_TILED_VECTOR_FEATURES:,} 上限，已截取前段。")
                    break

                n_rows = len(wkbs)
                if n_rows == 0:
                    continue

                feat_rows: list[tuple] = []
                rtree_rows: list[tuple] = []

                valid_indices: list[int] = []
                geoms: list[object] = []
                for i in range(n_rows):
                    if feature_count + len(valid_indices) >= MAX_TILED_VECTOR_FEATURES:
                        warnings.append(f"要素数量超过 {MAX_TILED_VECTOR_FEATURES:,} 上限，已截取前段。")
                        break
                    raw_wkb = wkbs[i]
                    if raw_wkb is None:
                        continue
                    try:
                        geom = shapely.from_wkb(bytes(raw_wkb))
                    except Exception:
                        continue
                    if geom is None or geom.is_empty:
                        continue
                    geom = shapely.force_2d(geom)
                    valid_indices.append(i)
                    geoms.append(geom)

                if geoms:
                    geom_arr = np.array(geoms, dtype=object)
                    if transformer is not None:
                        def _reproj(coords):
                            tx, ty = transformer.transform(coords[:, 0], coords[:, 1])
                            return np.column_stack((tx, ty))
                        geom_arr = shapely.transform(geom_arr, _reproj)

                    bounds_arr = shapely.bounds(geom_arr)
                    wkb_arr = shapely.to_wkb(geom_arr)
                    coord_counts = shapely.get_num_coordinates(geom_arr)
                    surface_pts = shapely.point_on_surface(geom_arr)
                    cx_arr = shapely.get_x(surface_pts)
                    cy_arr = shapely.get_y(surface_pts)

                    for pos, orig_idx in enumerate(valid_indices):
                        gx0, gy0, gx1, gy1 = (float(v) for v in bounds_arr[pos])
                        if not all(math.isfinite(v) for v in (gx0, gy0, gx1, gy1)):
                            continue
                        if gx0 < -180.001 or gx1 > 180.001 or gy0 < -90.001 or gy1 > 90.001:
                            continue
                        gx0 = max(-180.0, gx0)
                        gx1 = min(180.0, gx1)
                        gy0 = max(-90.0, gy0)
                        gy1 = min(90.0, gy1)
                        cx_val = float(cx_arr[pos]) if math.isfinite(float(cx_arr[pos])) else (gx0 + gx1) * 0.5
                        cy_val = float(cy_arr[pos]) if math.isfinite(float(cy_arr[pos])) else (gy0 + gy1) * 0.5
                        cx_val = max(-180.0, min(180.0, cx_val))
                        cy_val = max(-90.0, min(90.0, cy_val))
                        bbox_span = max(gx1 - gx0, gy1 - gy0)

                        fid = feature_count + 1
                        feature_count = fid
                        n_coords = int(coord_counts[pos])
                        vertex_count += n_coords
                        props: dict = {}
                        for j, fname in enumerate(raw_fields):
                            val = _normalize_prop_value(col_arrays[j][orig_idx] if j < len(col_arrays) else None)
                            if val is None:
                                continue
                            props[fname] = val
                            if j < 40 and fname in total_nonnull:
                                total_nonnull[fname] += 1
                                num_v: float | None = None
                                if isinstance(val, (int, float)) and not isinstance(val, bool):
                                    numeric_count[fname] += 1
                                    num_v = float(val)
                                    if len(num_samples[fname]) < 10_000:
                                        num_samples[fname].append(num_v)
                                str_v = str(val).strip()
                                if str_v:
                                    attr_buffer.append((fname, fid, str_v[:240], num_v))
                                    if fname not in cat_overflow:
                                        cat_counts[fname][str_v] += 1
                                        if len(cat_counts[fname]) > 12:
                                            cat_overflow.add(fname)
                                elif num_v is not None:
                                    attr_buffer.append((fname, fid, None, num_v))

                        gobj = geom_arr[pos]
                        gtype = str(gobj.geom_type)
                        geom_types[gtype] += 1
                        minx = min(minx, gx0)
                        miny = min(miny, gy0)
                        maxx = max(maxx, gx1)
                        maxy = max(maxy, gy1)
                        feat_label = _pick_feature_label(props, fid)
                        feat_area_mu: float | None = None
                        if gtype in {"Polygon", "MultiPolygon"}:
                            mid_lat = (gy0 + gy1) * 0.5
                            feat_area_mu = round(
                                abs(float(gobj.area))
                                * (111319.9 * math.cos(math.radians(mid_lat)))
                                * 111132.9
                                / (2000.0 / 3.0),
                                4,
                            )
                        wkb_coarse_val: bytes | None = None
                        if n_coords > 16 and gtype in {"Polygon", "MultiPolygon", "LineString", "MultiLineString"}:
                            try:
                                simp = gobj.simplify(0.0005, preserve_topology=False)
                                if not simp.is_empty:
                                    wkb_coarse_val = bytes(shapely.to_wkb(simp))
                            except Exception:
                                wkb_coarse_val = None

                        feat_rows.append((
                            fid, gx0, gy0, gx1, gy1, cx_val, cy_val, bbox_span, gtype,
                            feat_label, feat_area_mu, bytes(wkb_arr[pos]), wkb_coarse_val,
                            json.dumps(props, ensure_ascii=False, separators=(",", ":")),
                        ))
                        rtree_rows.append((fid, gx0, gx1, gy0, gy1))

                if feat_rows:
                    conn.executemany(
                        "INSERT INTO features(fid, minx, miny, maxx, maxy, cx, cy, bbox_span, geom_type, label, area_mu, wkb, wkb_coarse, props_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        feat_rows,
                    )
                    conn.executemany(
                        "INSERT INTO features_rtree(id, minx, maxx, miny, maxy) VALUES (?, ?, ?, ?, ?)",
                        rtree_rows,
                    )
                    if len(attr_buffer) >= 20_000:
                        conn.executemany(
                            "INSERT OR IGNORE INTO feature_attrs(field_name, fid, str_val, num_val) VALUES (?, ?, ?, ?)",
                            attr_buffer,
                        )
                        attr_buffer.clear()
                    conn.commit()

            if attr_buffer:
                conn.executemany(
                    "INSERT OR IGNORE INTO feature_attrs(field_name, fid, str_val, num_val) VALUES (?, ?, ?, ?)",
                    attr_buffer,
                )
                attr_buffer.clear()
            conn.execute("CREATE INDEX idx_features_bbox_span ON features(bbox_span DESC)")
            conn.execute("CREATE INDEX idx_feature_attrs_field_str ON feature_attrs(field_name, str_val, fid)")
            conn.commit()
        except MediaError:
            conn.close()
            raise
        except Exception as exc:
            conn.close()
            raise MediaError(f"无法建立矢量瓦片索引：{type(exc).__name__}: {exc}", code="invalid_vector", status=422) from exc
        finally:
            conn.close()

        if feature_count == 0 or not all(math.isfinite(v) for v in (minx, miny, maxx, maxy)):
            raise MediaError("矢量数据中没有有效 WGS84 范围内几何要素（请检查坐标系或内容）", code="invalid_vector", status=422)

        fields_info: list[dict] = []
        fields_lookup: dict[str, dict] = {}
        for fname in raw_fields[:40]:
            nn = total_nonnull.get(fname, 0)
            if nn == 0:
                continue
            nums = num_samples.get(fname, [])
            is_numeric = numeric_count.get(fname, 0) >= max(1, int(nn * 0.8)) and len(nums) >= 2
            cat_counter = cat_counts.get(fname, Counter())
            if fname not in cat_overflow and 1 <= len(cat_counter) <= 12 and not (is_numeric and len(cat_counter) > 6):
                ordered = cat_counter.most_common(12)
                legend = []
                cat_map = {}
                for idx, (label, cnt) in enumerate(ordered):
                    color = CATEGORICAL_PALETTE[idx % len(CATEGORICAL_PALETTE)]
                    legend.append({"label": label, "color": color, "count": cnt})
                    cat_map[label] = _parse_hex_rgb(color)
                finfo = {
                    "name": fname,
                    "kind": "categorical",
                    "distinct_count": len(ordered),
                    "legend": legend,
                }
                fields_info.append(finfo)
                fields_lookup[fname] = {"kind": "categorical", "map": cat_map}
            elif is_numeric:
                arr_v = np.array(nums, dtype=np.float64)
                vmin = float(arr_v.min())
                vmax = float(arr_v.max())
                if vmax > vmin:
                    qs = np.quantile(arr_v, [0.0, 0.2, 0.4, 0.6, 0.8, 1.0])
                    breaks = []
                    legend = []
                    for b_idx in range(len(NUMERIC_RAMP)):
                        lo = float(qs[b_idx])
                        hi = float(qs[b_idx + 1])
                        color = NUMERIC_RAMP[b_idx]
                        breaks.append((lo, hi, _parse_hex_rgb(color)))
                        legend.append({
                            "label": f"{lo:.4g} ~ {hi:.4g}",
                            "color": color,
                            "min_value": lo,
                            "max_value": hi,
                        })
                    finfo = {
                        "name": fname,
                        "kind": "numeric",
                        "distinct_count": len(cat_counter) if fname not in cat_overflow else 13,
                        "legend": legend,
                    }
                    fields_info.append(finfo)
                    fields_lookup[fname] = {"kind": "numeric", "breaks": breaks}
                    continue
                fields_info.append({"name": fname, "kind": "text", "distinct_count": len(cat_counter), "legend": []})
            else:
                fields_info.append({
                    "name": fname,
                    "kind": "text",
                    "distinct_count": len(cat_counter) if fname not in cat_overflow else 13,
                    "legend": [],
                })

        default_label_field = _pick_default_label_field(raw_fields[:40], total_nonnull)
        indexed_fields = {f["name"] for f in fields_info}
        info = VectorTileInfo.model_validate({
            "tile_id": tile_id,
            "filename": display_name,
            "format": fmt,
            "source_crs": source_crs_label,
            "bounds_wgs84": [minx, miny, maxx, maxy],
            "feature_count": feature_count,
            "vertex_count": vertex_count,
            "geometry_types": [gt for gt, _ in geom_types.most_common(10)],
            "layers": layer_names,
            "selected_layer": selected_layer,
            "fields": fields_info,
            "outline_min_zoom": OUTLINE_MIN_ZOOM,
            "default_label_field": default_label_field,
            "label_min_zoom": LABEL_MIN_ZOOM,
            "tile_url": f"/api/vector-tiles/{tile_id}/{{z}}/{{x}}/{{y}}.png",
            "point_url": f"/api/vector-tiles/{tile_id}/point",
            "warnings": warnings,
        }).model_dump(mode="json")

        now_wall = time.time()
        return {
            "tile_id": tile_id,
            "db_path": db_path,
            "work_dir": work_dir,
            "info": info,
            "fields_lookup": fields_lookup,
            "indexed_fields": indexed_fields,
            "stats_cache": {},
            "created_at": now_wall,
            "last_accessed_at": now_wall,
            "db_size_bytes": db_path.stat().st_size if db_path.exists() else 0,
            "last": time.monotonic(),
        }

    def _get_or_build(
        self,
        *,
        identity_key: list,
        display_name: str,
        stage_fn,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        import uuid as _uuid

        tile_id = hashlib.sha256(
            json.dumps(
                [identity_key, layer, crs, bool(override_crs), encoding],
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()[:32]

        with self._lock:
            existing = self._indexes.get(tile_id)
            if existing is not None and existing["db_path"].is_file():
                existing["last"] = time.monotonic()
                self._indexes.move_to_end(tile_id)
                return existing["info"]
            disk_entry = self._load_disk_entry(tile_id)
            if disk_entry is not None:
                self._evict_indexes_if_needed()
                self._indexes[tile_id] = disk_entry
                return disk_entry["info"]

        staging_dir = self.root / f".{tile_id}.{_uuid.uuid4().hex[:8]}.building"
        staged_src_dir = staging_dir / "staged_src"
        staged_src_dir.mkdir(parents=True, exist_ok=True)
        final_dir = self.root / tile_id
        try:
            source_path, fmt = stage_fn(staged_src_dir)
            entry = self._build_index(
                tile_id=tile_id,
                display_name=display_name,
                source_path=source_path,
                work_dir=staging_dir,
                fmt=fmt,
                layer=layer,
                crs=crs,
                override_crs=override_crs,
                encoding=encoding,
            )
            shutil.rmtree(staged_src_dir, ignore_errors=True)
            entry["work_dir"] = final_dir
            entry["db_path"] = final_dir / "index.sqlite3"
            meta_entry = {**entry, "work_dir": staging_dir}
            self._write_disk_meta(meta_entry)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        with self._lock:
            existing = self._indexes.get(tile_id)
            if existing is not None:
                shutil.rmtree(staging_dir, ignore_errors=True)
                existing["last"] = time.monotonic()
                self._indexes.move_to_end(tile_id)
                return existing["info"]
            if final_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
                disk_entry = self._load_disk_entry(tile_id)
                if disk_entry is not None:
                    self._evict_indexes_if_needed()
                    self._indexes[tile_id] = disk_entry
                    return disk_entry["info"]
            os.replace(staging_dir, final_dir)
            self._evict_indexes_if_needed()
            self._indexes[tile_id] = entry
            self._evict_disk_if_needed()
            return entry["info"]

    def project_info(
        self,
        project_id: str,
        rel_path: str,
        *,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        from .project_files import ProjectFiles

        _, root = ProjectFiles._project_root(project_id)
        rel, target = ProjectFiles._safe_target(root, rel_path)
        suffix = target.suffix.lower()

        if target.is_dir() and suffix == ".gdb":
            file_stats: list[tuple[str, int, int]] = []
            total_size = 0
            for root_dir, dirnames, filenames in os.walk(target, followlinks=False):
                rp = Path(root_dir)
                for dname in dirnames:
                    if (rp / dname).is_symlink():
                        raise MediaError("GDB 目录中不允许符号链接", code="invalid_vector", status=422)
                for fname in filenames:
                    fp_item = rp / fname
                    if fp_item.is_symlink():
                        raise MediaError("GDB 目录中不允许符号链接", code="invalid_vector", status=422)
                    st_i = fp_item.stat(follow_symlinks=False)
                    if not stat.S_ISREG(st_i.st_mode):
                        continue
                    total_size += st_i.st_size
                    if len(file_stats) >= 2048 or total_size > MAX_TILED_VECTOR_BYTES:
                        raise MediaError("FileGDB 目录文件过多或超过 256 MiB 安全限制", code="vector_too_large", status=413)
                    file_stats.append((str(fp_item.relative_to(target)), st_i.st_size, st_i.st_mtime_ns))
            if not file_stats:
                raise MediaError("FileGDB 目录为空", code="invalid_vector", status=422)
            file_stats.sort()
            fp_digest = hashlib.sha256(json.dumps(file_stats, separators=(",", ":")).encode("utf-8")).hexdigest()
            return self._get_or_build(
                identity_key=["project-gdb", project_id, rel, fp_digest],
                display_name=target.name,
                stage_fn=lambda _wd: (target, "gdb"),
                layer=layer,
                crs=crs,
                override_crs=override_crs,
                encoding=encoding,
            )

        if not target.is_file():
            raise MediaError("矢量文件不存在", code="file_not_found", status=404)
        st = target.stat()
        if st.st_size <= 0 or st.st_size > MAX_TILED_VECTOR_BYTES:
            raise MediaError("矢量文件为空或超过 256 MiB 安全限制", code="vector_too_large", status=413)
        if suffix in {".parquet", ".geoparquet"} and inspect_geoparquet_meta(target) is None:
            raise MediaError("Parquet 文件缺少 GeoParquet 空间元数据", code="invalid_vector", status=422)

        def stage(work_dir: Path) -> tuple[Path, str]:
            if suffix == ".zip":
                extracted = _safe_extract_zip(target, work_dir / "unzipped")
                return extracted, "zip"
            if suffix == ".shp":
                stem_cf = target.stem.casefold()
                parent_rel = str(Path(rel).parent) if "/" in rel else ""
                found_exts: set[str] = set()
                staged_shp: Path | None = None
                with os.scandir(target.parent) as it:
                    for item in it:
                        ext = Path(item.name).suffix.casefold()
                        if ext not in SHP_ALL_SUFFIXES or ext in found_exts:
                            continue
                        if Path(item.name).stem.casefold() != stem_cf:
                            continue
                        if item.is_symlink() or not item.is_file(follow_symlinks=False):
                            continue
                        cand_rel = f"{parent_rel}/{item.name}" if parent_rel else item.name
                        _, safe_p = ProjectFiles._safe_target(root, cand_rel)
                        dst = work_dir / f"{target.stem}{ext}"
                        shutil.copy2(safe_p, dst)
                        found_exts.add(ext)
                        if ext == ".shp":
                            staged_shp = dst
                missing = [req for req in (".shx", ".dbf") if req not in found_exts]
                if missing or staged_shp is None:
                    raise MediaError(
                        f"Shapefile 缺少同目录配套文件（{' / '.join(missing or ['.shp'])}），请打包为 .zip 或确保配套文件齐全。",
                        code="invalid_vector",
                        status=422,
                    )
                return staged_shp, "shp"
            if suffix not in _ALLOWED_VECTOR_SUFFIXES:
                raise MediaError("不支持的矢量文件格式", code="invalid_vector", status=415)
            dst = work_dir / target.name
            shutil.copy2(target, dst)
            return dst, suffix.lstrip(".")

        fp = ["project", project_id, rel, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
        return self._get_or_build(
            identity_key=fp,
            display_name=target.name,
            stage_fn=stage,
            layer=layer,
            crs=crs,
            override_crs=override_crs,
            encoding=encoding,
        )

    def asset_info(
        self,
        source_kind: str,
        asset_id: str,
        sha256: str,
        *,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        from .session_files import SessionFiles
        from .protocol import FileReference

        ref = FileReference(kind="artifact" if source_kind == "artifact" else "data", id=asset_id, sha256=sha256)
        service = SessionFiles()
        selected = service.references([ref], max_bytes=MAX_TILED_VECTOR_BYTES)
        _, expected = selected[0]
        filename = expected["filename"]
        return self._build_from_references(
            refs=[ref],
            display_name=filename,
            layer=layer,
            crs=crs,
            override_crs=override_crs,
            encoding=encoding,
        )

    def import_tiled_assets(
        self,
        sources: list,
        *,
        layer: str | None = None,
        crs: str | None = None,
        override_crs: bool = False,
        encoding: str = "UTF-8",
    ) -> dict:
        from .session_files import SessionFiles

        service = SessionFiles()
        selected = service.references(sources, max_bytes=MAX_TILED_VECTOR_BYTES)
        display_name = next(
            (
                meta["filename"]
                for _, meta in selected
                if Path(meta["filename"]).suffix.lower()
                in {".shp", ".gpkg", ".geojson", ".kml", ".gpx", ".zip", ".json", ".parquet", ".geoparquet"}
            ),
            selected[0][1]["filename"],
        )
        return self._build_from_references(
            refs=[ref for ref, _ in selected],
            display_name=display_name,
            layer=layer,
            crs=crs,
            override_crs=override_crs,
            encoding=encoding,
        )

    def _build_from_references(
        self,
        *,
        refs: list,
        display_name: str,
        layer: str | None,
        crs: str | None,
        override_crs: bool,
        encoding: str,
    ) -> dict:
        from .session_files import SessionFiles

        service = SessionFiles()
        identity = ["assets", [(r.kind, r.id, r.sha256) for r in refs]]

        def stage(work_dir: Path) -> tuple[Path, str]:
            staged_files: list[Path] = []
            for ref in refs:
                with service.open_reference(ref) as (meta, src):
                    safe_name = Path(meta["filename"]).name
                    ext = Path(safe_name).suffix.lower()
                    if ext != ".zip" and ext not in _ALLOWED_VECTOR_SUFFIXES:
                        raise MediaError("仅支持 GeoJSON/KML/GPX/GPKG/SHP/GeoParquet/ZIP 矢量数据集", code="invalid_vector", status=415)
                    dst = work_dir / safe_name
                    total = 0
                    with dst.open("wb") as out:
                        while chunk := src.read(512 * 1024):
                            total += len(chunk)
                            if total > MAX_TILED_VECTOR_BYTES:
                                raise MediaError("矢量原件超过 256 MiB 安全限制", code="vector_too_large", status=413)
                            out.write(chunk)
                    staged_files.append(dst)

            if len(staged_files) == 1 and staged_files[0].suffix.lower() == ".zip":
                extracted = _safe_extract_zip(staged_files[0], work_dir / "unzipped")
                return extracted, "zip"

            primary = _resolve_vector_entry_in_dir(work_dir)
            if primary.suffix.lower() == ".shp":
                stem_cf = primary.stem.casefold()
                existing_exts = {p.suffix.casefold() for p in staged_files if p.stem.casefold() == stem_cf}
                missing = [req for req in (".shx", ".dbf") if req not in existing_exts]
                if missing:
                    raise MediaError(
                        "Shapefile 缺少同名的 .shx / .dbf 配套文件，无法单独切片预览；请打包为 .zip 或在地图页同时多选 .shp/.shx/.dbf/.prj 上传。",
                        code="invalid_vector",
                        status=422,
                    )
            if primary.suffix.lower() in {".parquet", ".geoparquet"} and inspect_geoparquet_meta(primary) is None:
                raise MediaError("Parquet 文件缺少 GeoParquet 空间元数据", code="invalid_vector", status=422)
            return primary, primary.suffix.lower().lstrip(".")

        return self._get_or_build(
            identity_key=identity,
            display_name=display_name,
            stage_fn=stage,
            layer=layer,
            crs=crs,
            override_crs=override_crs,
            encoding=encoding,
        )

    def info(self, tile_id: str) -> dict:
        return self._get_index(tile_id)["info"]

    @staticmethod
    def _parse_props(props_json: str) -> dict | None:
        try:
            loaded = json.loads(props_json)
            return loaded if isinstance(loaded, dict) else None
        except Exception:
            return None

    @classmethod
    def _matches_filter(
        cls,
        props: dict | None,
        filter_field: str | None,
        filter_value: str | None,
    ) -> bool:
        if not filter_field or filter_value is None:
            return True
        if props is None:
            return False
        raw = props.get(filter_field)
        if raw is None:
            return filter_value == "未分类"
        return str(raw).strip() == filter_value.strip()

    @staticmethod
    def _resolve_field_rgb(
        props: dict | None,
        style_field: str | None,
        fields_lookup: dict,
        default_rgb: tuple[int, int, int],
    ) -> tuple[int, int, int]:
        if not style_field or style_field not in fields_lookup:
            return default_rgb
        spec = fields_lookup[style_field]
        if props is None:
            return default_rgb
        val = props.get(style_field)
        if val is None:
            return (148, 163, 184)
        if spec["kind"] == "categorical":
            return spec["map"].get(str(val).strip(), (148, 163, 184))
        if spec["kind"] == "numeric":
            try:
                num = float(val)
            except (TypeError, ValueError):
                return (148, 163, 184)
            breaks = spec["breaks"]
            for idx, (lo, hi, rgb) in enumerate(breaks):
                if (idx == len(breaks) - 1 and num <= hi) or (lo <= num <= hi):
                    return rgb
            return breaks[-1][2] if num > breaks[-1][1] else breaks[0][2]
        return default_rgb

    @staticmethod
    def _resolve_indexed_rgb(
        str_val: str | None,
        num_val: float | None,
        style_field: str | None,
        fields_lookup: dict,
        default_rgb: tuple[int, int, int],
    ) -> tuple[int, int, int]:
        if not style_field or style_field not in fields_lookup:
            return default_rgb
        spec = fields_lookup[style_field]
        if str_val is None and num_val is None:
            return (148, 163, 184)
        if spec["kind"] == "categorical":
            return spec["map"].get(str_val.strip() if str_val is not None else "", (148, 163, 184))
        if spec["kind"] == "numeric":
            if num_val is None:
                try:
                    num = float(str_val) if str_val is not None else math.nan
                except (TypeError, ValueError):
                    return (148, 163, 184)
                if not math.isfinite(num):
                    return (148, 163, 184)
            else:
                num = float(num_val)
            breaks = spec["breaks"]
            for idx, (lo, hi, rgb) in enumerate(breaks):
                if (idx == len(breaks) - 1 and num <= hi) or (lo <= num <= hi):
                    return rgb
            return breaks[-1][2] if num > breaks[-1][1] else breaks[0][2]
        return default_rgb

    @staticmethod
    def _build_filter_sql(
        entry: dict,
        filter_field: str | None,
        filter_value: str | None,
    ) -> tuple[str, str, list, bool]:
        if not filter_field or filter_value is None or filter_value == "":
            return ("", "", [], False)
        if filter_field not in entry.get("indexed_fields", set()):
            return ("", "", [], True)
        clean_val = filter_value.strip()
        if clean_val == "未分类":
            return (
                " LEFT JOIN feature_attrs fa_flt ON fa_flt.field_name = ? AND fa_flt.fid = f.fid ",
                " AND (fa_flt.str_val IS NULL OR TRIM(fa_flt.str_val) = '') ",
                [filter_field],
                False,
            )
        return (
            " JOIN feature_attrs fa_flt ON fa_flt.field_name = ? AND fa_flt.str_val = ? AND fa_flt.fid = f.fid ",
            "",
            [filter_field, clean_val],
            False,
        )

    def render_tile(
        self,
        tile_id: str,
        z: int,
        x: int,
        y: int,
        *,
        color: str = "#2563eb",
        style_field: str | None = None,
        filter_field: str | None = None,
        filter_value: str | None = None,
        label_field: str | None = None,
        label_min_zoom: int = LABEL_MIN_ZOOM,
        datum: str = "wgs84",
    ) -> bytes:
        import numpy as np
        from PIL import Image, ImageDraw
        import shapely

        if datum not in {"wgs84", "gcj02"}:
            raise MediaError("瓦片坐标系基准无效", code="invalid_vector_render", status=400)
        entry = self._get_index(tile_id)
        active_filter = bool(filter_field and filter_value is not None and filter_value != "")
        eff_label = (label_field or "").strip() if z >= label_min_zoom else ""
        cache_key = (
            tile_id, z, x, y, color, style_field or "",
            filter_field or "" if active_filter else "",
            filter_value or "" if active_filter else "",
            eff_label,
            datum,
        )
        cached = self._tile_cache.get(cache_key)
        if cached is not None:
            return cached

        lon_left, lat_bottom, lon_right, lat_top = _tile_bounds_wgs84(z, x, y)
        if datum == "gcj02":
            qx, qy = _gcj_to_wgs_np(np.array([lon_left, lon_right]), np.array([lat_bottom, lat_top]))
            q_minx, q_maxx = float(qx.min()) - 0.015, float(qx.max()) + 0.015
            q_miny, q_maxy = float(qy.min()) - 0.015, float(qy.max()) + 0.015
        else:
            pad_x = max(1e-6, (lon_right - lon_left) * 0.04)
            pad_y = max(1e-6, (lat_top - lat_bottom) * 0.04)
            q_minx, q_maxx = lon_left - pad_x, lon_right + pad_x
            q_miny, q_maxy = lat_bottom - pad_y, lat_top + pad_y

        conn = self._ro_conn(tile_id, entry["db_path"])
        flt_join, flt_where, flt_params, need_py_filter = self._build_filter_sql(entry, filter_field, filter_value)
        bbox_params = [q_minx, q_maxx, q_miny, q_maxy]
        total_hits = conn.execute(
            f"SELECT COUNT(*) FROM features_rtree r JOIN features f ON f.fid = r.id {flt_join}"
            f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? {flt_where}",
            [*flt_params, *bbox_params],
        ).fetchone()[0]

        if not total_hits:
            png = _empty_tile_png()
            self._save_tile(cache_key, png)
            return png

        default_rgb = _parse_hex_rgb(color)
        fields_lookup = entry["fields_lookup"]
        indexed_fields = entry.get("indexed_fields", set())
        draw_outline = z >= OUTLINE_MIN_ZOOM
        fill_alpha = 155 if style_field else (95 if draw_outline else 145)
        deg_per_px = max(1e-9, (lon_right - lon_left) / 256.0)
        sim_tol = deg_per_px * 0.75

        style_active = bool(style_field and style_field in fields_lookup)
        style_sql_indexed = bool(style_active and style_field in indexed_fields)
        if style_sql_indexed:
            style_cols = ", sf.str_val, sf.num_val, '' "
            style_join = " LEFT JOIN feature_attrs sf ON sf.field_name = ? AND sf.fid = f.fid "
            style_params: list = [style_field]
        elif style_active or need_py_filter:
            style_cols = ", NULL, NULL, f.props_json "
            style_join = ""
            style_params = []
        else:
            style_cols = ", NULL, NULL, '' "
            style_join = ""
            style_params = []

        wkb_expr = "COALESCE(f.wkb_coarse, f.wkb)" if z <= 11 else "f.wkb"
        scale = _SSAA_SCALE
        canvas_dim = 256 * scale
        img = Image.new("RGBA", (canvas_dim, canvas_dim), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")

        def _coords_to_px(coords_seq) -> list[tuple[float, float]]:
            arr = np.asarray(coords_seq, dtype=np.float64)
            px, py = _lonlat_to_tile_px(arr[:, 0], arr[:, 1], z=z, x=x, y=y, datum=datum)
            return list(zip((px * scale).tolist(), (py * scale).tolist()))

        def _draw_polygon(poly, fill_rgba, outline_rgba):
            ext_pts = _coords_to_px(poly.exterior.coords)
            if len(ext_pts) < 3:
                return
            if not poly.interiors:
                draw.polygon(ext_pts, fill=fill_rgba, outline=outline_rgba if draw_outline else None, width=scale if draw_outline else 1)
                return
            mask = Image.new("L", (canvas_dim, canvas_dim), 0)
            mdraw = ImageDraw.Draw(mask)
            mdraw.polygon(ext_pts, fill=fill_rgba[3])
            ring_paths: list[list[tuple[float, float]]] = []
            for interior in poly.interiors:
                r_pts = _coords_to_px(interior.coords)
                if len(r_pts) >= 3:
                    mdraw.polygon(r_pts, fill=0)
                    ring_paths.append(r_pts)
            solid = Image.new("RGBA", (canvas_dim, canvas_dim), (*fill_rgba[:3], 255))
            solid.putalpha(mask)
            img.alpha_composite(solid)
            if draw_outline:
                draw.line([*ext_pts, ext_pts[0]], fill=outline_rgba, width=scale)
                for r_pts in ring_paths:
                    draw.line([*r_pts, r_pts[0]], fill=outline_rgba, width=scale)

        def _draw_line(line, stroke_rgba):
            pts = _coords_to_px(line.coords)
            if len(pts) >= 2:
                draw.line(pts, fill=stroke_rgba, width=(2 if draw_outline else 1) * scale)

        def _draw_point(pt, fill_rgba, outline_rgba):
            px_arr, py_arr = _lonlat_to_tile_px(
                np.array([pt.x], dtype=np.float64),
                np.array([pt.y], dtype=np.float64),
                z=z, x=x, y=y, datum=datum,
            )
            cx, cy = float(px_arr[0]) * scale, float(py_arr[0]) * scale
            r = (4.0 if draw_outline else 2.5) * scale
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill_rgba, outline=outline_rgba if draw_outline else None, width=scale if draw_outline else 1)

        def _render_geom_rows(rows_iter) -> None:
            for f_minx, f_miny, f_maxx, f_maxy, _gtype, raw_wkb, s_str, s_num, props_json in rows_iter:
                parsed_props = self._parse_props(props_json) if (need_py_filter or (style_active and not style_sql_indexed)) else None
                if need_py_filter and not self._matches_filter(parsed_props, filter_field, filter_value):
                    continue
                if style_sql_indexed:
                    rgb = self._resolve_indexed_rgb(s_str, s_num, style_field, fields_lookup, default_rgb)
                elif style_active:
                    rgb = self._resolve_field_rgb(parsed_props, style_field, fields_lookup, default_rgb)
                else:
                    rgb = default_rgb
                fill_rgba = (*rgb, fill_alpha)
                outline_rgba = (15, 23, 42, 195) if style_field else (
                    max(0, rgb[0] - 40), max(0, rgb[1] - 40), max(0, rgb[2] - 40), 215,
                )

                bbox_w_px = (f_maxx - f_minx) / deg_per_px
                bbox_h_px = (f_maxy - f_miny) / deg_per_px
                if bbox_w_px < 1.5 and bbox_h_px < 1.5:
                    cx_arr, cy_arr = _lonlat_to_tile_px(
                        np.array([(f_minx + f_maxx) * 0.5], dtype=np.float64),
                        np.array([(f_miny + f_maxy) * 0.5], dtype=np.float64),
                        z=z, x=x, y=y, datum=datum,
                    )
                    cx, cy = float(cx_arr[0]) * scale, float(cy_arr[0]) * scale
                    draw.rectangle([cx - scale, cy - scale, cx + scale, cy + scale], fill=fill_rgba)
                    continue

                geom = shapely.from_wkb(raw_wkb)
                if sim_tol > 0 and geom.geom_type in {"Polygon", "MultiPolygon", "LineString", "MultiLineString"}:
                    geom = geom.simplify(sim_tol, preserve_topology=False)
                    if geom.is_empty:
                        continue

                stack = [geom]
                while stack:
                    g = stack.pop()
                    gt = g.geom_type
                    if gt == "Polygon":
                        _draw_polygon(g, fill_rgba, outline_rgba)
                    elif gt == "LineString":
                        _draw_line(g, (*rgb, 220))
                    elif gt == "Point":
                        _draw_point(g, (*rgb, 220), outline_rgba)
                    elif hasattr(g, "geoms"):
                        stack.extend(g.geoms)

        if total_hits <= _DENSE_TILE_THRESHOLD:
            rows = conn.execute(
                f"SELECT f.minx, f.miny, f.maxx, f.maxy, f.geom_type, {wkb_expr}{style_cols}"
                f"FROM features_rtree r JOIN features f ON f.fid = r.id {flt_join}{style_join}"
                f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? {flt_where}"
                "ORDER BY f.bbox_span DESC",
                [*flt_params, *style_params, *bbox_params],
            ).fetchall()
            _render_geom_rows(rows)
        else:
            macro_span = deg_per_px * 1.5
            micro_cursor = conn.execute(
                f"SELECT f.cx, f.cy{style_cols}"
                f"FROM features_rtree r JOIN features f ON f.fid = r.id {flt_join}{style_join}"
                f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? {flt_where}"
                "AND f.bbox_span < ?",
                [*flt_params, *style_params, *bbox_params, macro_span],
            )
            micro_buf = np.zeros((canvas_dim, canvas_dim, 4), dtype=np.uint8)
            has_micro = False
            while True:
                batch = micro_cursor.fetchmany(_MICRO_BATCH_SIZE)
                if not batch:
                    break
                cxs: list[float] = []
                cys: list[float] = []
                rgbs: list[tuple[int, int, int]] = []
                for m_cx, m_cy, s_str, s_num, props_json in batch:
                    if need_py_filter:
                        p = self._parse_props(props_json)
                        if not self._matches_filter(p, filter_field, filter_value):
                            continue
                    if style_sql_indexed:
                        rgb = self._resolve_indexed_rgb(s_str, s_num, style_field, fields_lookup, default_rgb)
                    elif style_active:
                        p = self._parse_props(props_json)
                        rgb = self._resolve_field_rgb(p, style_field, fields_lookup, default_rgb)
                    else:
                        rgb = default_rgb
                    cxs.append(float(m_cx))
                    cys.append(float(m_cy))
                    rgbs.append(rgb)
                if not cxs:
                    continue
                px_arr, py_arr = _lonlat_to_tile_px(
                    np.asarray(cxs, dtype=np.float64),
                    np.asarray(cys, dtype=np.float64),
                    z=z, x=x, y=y, datum=datum,
                )
                ix_arr = np.rint(px_arr * scale).astype(np.int32)
                iy_arr = np.rint(py_arr * scale).astype(np.int32)
                in_bounds = (ix_arr >= 0) & (ix_arr < canvas_dim) & (iy_arr >= 0) & (iy_arr < canvas_dim)
                if np.any(in_bounds):
                    has_micro = True
                    vx = ix_arr[in_bounds]
                    vy = iy_arr[in_bounds]
                    if style_active:
                        v_cols = np.asarray(rgbs, dtype=np.uint8)[in_bounds]
                        rgba_pts = np.column_stack((v_cols, np.full(vx.size, fill_alpha, dtype=np.uint8)))
                        for dy in (-1, 0, 1):
                            yy = np.clip(vy + dy, 0, canvas_dim - 1)
                            for dx in (-1, 0, 1):
                                xx = np.clip(vx + dx, 0, canvas_dim - 1)
                                micro_buf[yy, xx] = rgba_pts
                    else:
                        rgba_const = np.array([*default_rgb, fill_alpha], dtype=np.uint8)
                        for dy in (-1, 0, 1):
                            yy = np.clip(vy + dy, 0, canvas_dim - 1)
                            for dx in (-1, 0, 1):
                                xx = np.clip(vx + dx, 0, canvas_dim - 1)
                                micro_buf[yy, xx] = rgba_const

            if has_micro:
                img.alpha_composite(Image.fromarray(micro_buf, mode="RGBA"))

            macro_rows = conn.execute(
                f"SELECT f.minx, f.miny, f.maxx, f.maxy, f.geom_type, {wkb_expr}{style_cols}"
                f"FROM features_rtree r JOIN features f ON f.fid = r.id {flt_join}{style_join}"
                f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? {flt_where}"
                f"AND f.bbox_span >= ? ORDER BY f.bbox_span DESC LIMIT {_MACRO_DRAW_LIMIT}",
                [*flt_params, *style_params, *bbox_params, macro_span],
            ).fetchall()
            _render_geom_rows(macro_rows)

        out_img = img.resize((256, 256), Image.Resampling.BILINEAR)

        if eff_label:
            if eff_label == "__default__":
                lbl_col = "f.label"
                lbl_join = ""
                lbl_params: list = []
                lbl_raw_json = False
            elif eff_label in indexed_fields:
                lbl_col = "la.str_val"
                lbl_join = " LEFT JOIN feature_attrs la ON la.field_name = ? AND la.fid = f.fid "
                lbl_params = [eff_label]
                lbl_raw_json = False
            elif '"' not in eff_label and "\\" not in eff_label:
                lbl_col = "json_extract(f.props_json, ?)"
                lbl_join = ""
                lbl_params = [f'$."{eff_label}"']
                lbl_raw_json = False
            else:
                lbl_col = "f.props_json"
                lbl_join = ""
                lbl_params = []
                lbl_raw_json = True

            lbl_rows = conn.execute(
                f"SELECT f.cx, f.cy, {lbl_col}, f.props_json "
                f"FROM features_rtree r JOIN features f ON f.fid = r.id {flt_join}{lbl_join}"
                f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? {flt_where}"
                "ORDER BY f.bbox_span DESC LIMIT 600",
                [*flt_params, *lbl_params, *bbox_params],
            ).fetchall()
            if lbl_rows:
                draw_1x = ImageDraw.Draw(out_img, "RGBA")
                font = _get_label_font(11)
                placed_boxes: list[tuple[float, float, float, float]] = []
                cand_pts_x: list[float] = []
                cand_pts_y: list[float] = []
                cand_texts: list[str] = []
                for l_cx, l_cy, raw_txt, p_json in lbl_rows:
                    if need_py_filter and not self._matches_filter(self._parse_props(p_json), filter_field, filter_value):
                        continue
                    if lbl_raw_json:
                        p = self._parse_props(p_json) or {}
                        val = p.get(eff_label)
                    else:
                        val = raw_txt
                    if val is None:
                        continue
                    txt = str(val).strip()
                    if not txt:
                        continue
                    if len(txt) > 14:
                        txt = txt[:13] + "…"
                    cand_pts_x.append(float(l_cx))
                    cand_pts_y.append(float(l_cy))
                    cand_texts.append(txt)

                if cand_texts:
                    px_1x, py_1x = _lonlat_to_tile_px(
                        np.asarray(cand_pts_x, dtype=np.float64),
                        np.asarray(cand_pts_y, dtype=np.float64),
                        z=z, x=x, y=y, datum=datum,
                    )
                    for idx_l, txt in enumerate(cand_texts):
                        ax, ay = float(px_1x[idx_l]), float(py_1x[idx_l])
                        tb = draw_1x.textbbox((0, 0), txt, font=font, stroke_width=2)
                        tw = tb[2] - tb[0]
                        th = tb[3] - tb[1]
                        bx0 = ax - tw * 0.5
                        by0 = ay - th * 0.5
                        bx1 = bx0 + tw
                        by1 = by0 + th
                        if bx0 < 4 or by0 < 4 or bx1 > 252 or by1 > 252:
                            continue
                        pad = 4.0
                        if any(
                            not (bx1 + pad < ox0 or bx0 - pad > ox1 or by1 + pad < oy0 or by0 - pad > oy1)
                            for ox0, oy0, ox1, oy1 in placed_boxes
                        ):
                            continue
                        draw_1x.text(
                            (bx0 - tb[0], by0 - tb[1]),
                            txt,
                            font=font,
                            fill=(15, 23, 42, 245),
                            stroke_width=2,
                            stroke_fill=(255, 255, 255, 235),
                        )
                        placed_boxes.append((bx0, by0, bx1, by1))
                        if len(placed_boxes) >= 40:
                            break

        buf = io.BytesIO()
        out_img.save(buf, format="PNG", compress_level=3)
        png = buf.getvalue()
        self._save_tile(cache_key, png)
        return png

    def _save_tile(self, key: tuple, data: bytes):
        self._tile_cache.put(key, data)

    def identify_point(
        self,
        tile_id: str,
        longitude: float,
        latitude: float,
        *,
        zoom: int = 14,
        filter_field: str | None = None,
        filter_value: str | None = None,
    ) -> dict:
        from pyproj import Geod
        import shapely
        from shapely.geometry import Point

        entry = self._get_index(tile_id)
        active_filter = bool(filter_field and filter_value is not None and filter_value != "")
        tol = max(1e-5, (360.0 / (256.0 * (1 << max(0, min(int(zoom), 22))))) * 6.0)
        row_limit = 1000 if active_filter else 200
        conn = self._ro_conn(tile_id, entry["db_path"])
        flt_join, flt_where, flt_params, need_py_filter = self._build_filter_sql(entry, filter_field, filter_value)
        rows = conn.execute(
            f"SELECT f.fid, f.wkb, f.props_json FROM features_rtree r "
            f"JOIN features f ON f.fid = r.id {flt_join}"
            f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ? {flt_where} LIMIT {row_limit}",
            [*flt_params, longitude - tol, longitude + tol, latitude - tol, latitude + tol],
        ).fetchall()

        pt = Point(longitude, latitude)
        best_poly = None
        best_poly_area = math.inf
        best_other = None
        best_other_dist = tol + 1.0

        for fid, raw_wkb, props_json in rows:
            if need_py_filter:
                parsed_props = self._parse_props(props_json)
                if not self._matches_filter(parsed_props, filter_field, filter_value):
                    continue
            try:
                geom = shapely.from_wkb(raw_wkb)
            except Exception:
                continue
            gt = geom.geom_type
            if gt in {"Polygon", "MultiPolygon"}:
                if geom.contains(pt) or geom.touches(pt):
                    area = geom.area
                    if area < best_poly_area:
                        best_poly_area = area
                        best_poly = (fid, geom, props_json)
            else:
                dist = geom.distance(pt)
                if dist <= tol and dist < best_other_dist:
                    best_other_dist = dist
                    best_other = (fid, geom, props_json)

        hit = best_poly or best_other
        if hit is None:
            return VectorPointInfo(
                tile_id=tile_id,
                found=False,
                longitude=longitude,
                latitude=latitude,
            ).model_dump(mode="json")

        fid, geom, props_json = hit
        try:
            props = json.loads(props_json)
        except Exception:
            props = {}
        area_mu: float | None = None
        if geom.geom_type in {"Polygon", "MultiPolygon"}:
            geod = Geod(ellps="WGS84")
            area_m2, _ = geod.geometry_area_perimeter(geom)
            area_mu = round(abs(area_m2) / (2000.0 / 3.0), 2)

        return VectorPointInfo(
            tile_id=tile_id,
            found=True,
            longitude=longitude,
            latitude=latitude,
            fid=int(fid),
            label=_pick_feature_label(props, int(fid)),
            area_mu=area_mu,
            geometry=json.loads(shapely.to_geojson(geom)),
            properties=props,
        ).model_dump(mode="json")

    def field_stats(self, tile_id: str, field: str) -> dict:
        entry = self._get_index(tile_id)
        field_meta = next((f for f in entry["info"].get("fields", []) if f["name"] == field), None)
        if field_meta is None or field_meta.get("kind") != "categorical":
            raise MediaError("字段不存在或不支持分类统计", code="invalid_vector_field", status=400)

        with self._lock:
            cached = entry["stats_cache"].get(field)
            if cached is not None:
                return cached

        color_map = {item["label"]: item["color"] for item in field_meta.get("legend", [])}
        counts: Counter[str] = Counter()
        areas: dict[str, float] = {}
        total_features = 0
        total_area_mu = 0.0

        conn = self._ro_conn(tile_id, entry["db_path"])
        if field in entry.get("indexed_fields", set()):
            rows = conn.execute(
                "SELECT COALESCE(NULLIF(TRIM(fa.str_val), ''), '未分类') AS k, COUNT(*), COALESCE(SUM(f.area_mu), 0.0) "
                "FROM features f LEFT JOIN feature_attrs fa ON fa.field_name = ? AND fa.fid = f.fid "
                "GROUP BY k",
                (field,),
            ).fetchall()
            for key, cnt, area_sum in rows:
                c_val = int(cnt)
                a_val = float(area_sum or 0.0)
                total_features += c_val
                total_area_mu += a_val
                counts[str(key)] += c_val
                areas[str(key)] = areas.get(str(key), 0.0) + a_val
        else:
            cursor = conn.execute("SELECT area_mu, props_json FROM features")
            for area_mu, props_json in cursor:
                total_features += 1
                area_val = float(area_mu) if area_mu is not None else 0.0
                total_area_mu += area_val
                props = self._parse_props(props_json) or {}
                raw_val = props.get(field)
                key = str(raw_val).strip() if raw_val is not None and str(raw_val).strip() else "未分类"
                counts[key] += 1
                areas[key] = areas.get(key, 0.0) + area_val

        ordered = sorted(counts.keys(), key=lambda k: (areas.get(k, 0.0), counts[k]), reverse=True)
        items: list[VectorFieldStatsItem] = []
        for idx, label in enumerate(ordered[:24]):
            cnt = counts[label]
            area = round(areas.get(label, 0.0), 2)
            share = (areas.get(label, 0.0) / total_area_mu) if total_area_mu > 0 else ((cnt / total_features) if total_features > 0 else 0.0)
            color = color_map.get(label) or ("#94a3b8" if label == "未分类" else CATEGORICAL_PALETTE[idx % len(CATEGORICAL_PALETTE)])
            items.append(
                VectorFieldStatsItem(
                    label=label[:120],
                    count=cnt,
                    area_mu=area,
                    share=round(max(0.0, min(1.0, share)), 4),
                    color=color,
                )
            )

        stats = VectorFieldStats(
            tile_id=tile_id,
            field=field,
            total_features=total_features,
            total_area_mu=round(total_area_mu, 2),
            items=items,
        ).model_dump(mode="json")
        with self._lock:
            entry["stats_cache"][field] = stats
        return stats

    def search_features(
        self,
        tile_id: str,
        query: str,
        *,
        field: str | None = None,
        limit: int = 20,
    ) -> dict:
        entry = self._get_index(tile_id)
        q_clean = query.strip()
        if not q_clean:
            return VectorSearchResult(tile_id=tile_id, query=q_clean, items=[]).model_dump(mode="json")
        capped_limit = max(1, min(int(limit), 50))
        q_lower = q_clean.casefold()
        # Index properties are scalar JSON written with ensure_ascii=False.
        # Skip parsing obvious misses when the search text needs no escaping.
        can_prefilter = json.dumps(q_lower, ensure_ascii=False)[1:-1] == q_lower

        conn = self._ro_conn(tile_id, entry["db_path"])
        items: list[VectorSearchItem] = []
        # LIKE before LIMIT dropped real matches when another field matched first
        # and did not implement Unicode case folding. Stream to the result cap.
        with closing(conn.execute(
            "SELECT fid, minx, miny, maxx, maxy, label, area_mu, props_json FROM features ORDER BY fid"
        )) as rows:
            for fid, minx, miny, maxx, maxy, label, area_mu, props_json in rows:
                label_matched = not field and q_lower in label.casefold()
                if not label_matched and can_prefilter and q_lower not in props_json.casefold():
                    continue
                props = self._parse_props(props_json) or {}
                values = (props.get(field),) if field else props.values()
                if not label_matched and not any(
                    value is not None and q_lower in str(value).casefold() for value in values
                ):
                    continue
                items.append(
                    VectorSearchItem(
                        fid=int(fid),
                        label=label or _pick_feature_label(props, int(fid)),
                        area_mu=round(float(area_mu), 2) if area_mu is not None else None,
                        bounds_wgs84=[float(minx), float(miny), float(maxx), float(maxy)],
                        properties=props,
                    )
                )
                if len(items) >= capped_limit:
                    break

        return VectorSearchResult(tile_id=tile_id, query=q_clean, items=items).model_dump(mode="json")

    def extract_raw_features(
        self,
        tile_id: str,
        *,
        filter_field: str | None = None,
        filter_value: str | None = None,
        fids: list[int] | None = None,
        max_features: int = 5000,
    ) -> list[dict]:
        """
        Extract full-precision unclipped/unsimplified WGS-84 geometries (features.wkb) for server-side parcel plans.
        Never degrades an unindexed filter_field into an unfiltered full-table import.
        """
        entry = self._get_index(tile_id)
        cap = min(max(int(max_features), 1), 5000)
        conn = self._ro_conn(tile_id, entry["db_path"])

        clean_field = filter_field.strip() if isinstance(filter_field, str) and filter_field.strip() else None
        clean_val = filter_value.strip() if isinstance(filter_value, str) and filter_value.strip() else None

        if clean_field and not clean_val and filter_value != "未分类":
            raise MediaError("按字段提取时必须提供非空筛选值", code="invalid_filter_value", status=400)
        if not clean_field and clean_val:
            raise MediaError("提供筛选值时必须指定筛选字段 filter_field", code="invalid_filter_field", status=400)

        known_fields = set(entry.get("fields") or [])
        if clean_field and known_fields and clean_field not in known_fields:
            raise MediaError(f"底图不存在属性字段 {clean_field!r}", code="invalid_filter_field", status=400)

        if not clean_field and not fids and int(entry.get("feature_count") or 0) > cap:
            raise MediaError(
                f"当前大底图共有 {entry['feature_count']:,} 个要素（超过单批上限 {cap}），请先按属性筛选后再提取入库",
                code="filter_required_for_large_tile",
                status=400,
            )

        extracted: list[dict] = []
        if fids:
            clean_fids = sorted({int(x) for x in fids})
            if len(clean_fids) > cap:
                raise MediaError(f"单次最多提取 {cap} 个要素", code="extract_too_many_features", status=413)
            ph = ",".join("?" for _ in clean_fids)
            with closing(conn.execute(
                f"SELECT f.fid, f.wkb, f.props_json FROM features f WHERE f.fid IN ({ph}) ORDER BY f.fid",
                clean_fids,
            )) as rows:
                for fid, raw_wkb, props_json in rows:
                    props = self._parse_props(props_json) or {}
                    if clean_field and not self._matches_filter(props, clean_field, clean_val):
                        continue
                    extracted.append({
                        "geometry": bytes(raw_wkb),
                        "_source_fid": str(fid),
                        **props,
                    })
            return extracted

        if clean_field:
            join_sql, where_sql, params, unindexed = self._build_filter_sql(entry, clean_field, clean_val)
            if not unindexed:
                sql = f"SELECT f.fid, f.wkb, f.props_json FROM features f {join_sql} WHERE 1=1 {where_sql} ORDER BY f.fid LIMIT ?"
                with closing(conn.execute(sql, [*params, cap + 1])) as rows:
                    for fid, raw_wkb, props_json in rows:
                        if len(extracted) >= cap:
                            raise MediaError(
                                f"筛选命中要素超过 {cap} 个上限，请进一步缩小筛选条件",
                                code="extract_too_many_features",
                                status=413,
                            )
                        props = self._parse_props(props_json) or {}
                        extracted.append({"geometry": bytes(raw_wkb), "_source_fid": str(fid), **props})
                return extracted

            # Unindexed field: strictly stream & exact-match in Python (NEVER fallback to full import!)
            with closing(conn.execute("SELECT f.fid, f.wkb, f.props_json FROM features f ORDER BY f.fid")) as rows:
                for fid, raw_wkb, props_json in rows:
                    props = self._parse_props(props_json)
                    if not self._matches_filter(props, clean_field, clean_val):
                        continue
                    if len(extracted) >= cap:
                        raise MediaError(
                            f"筛选命中要素超过 {cap} 个上限，请进一步缩小筛选条件",
                            code="extract_too_many_features",
                            status=413,
                        )
                    extracted.append({"geometry": bytes(raw_wkb), "_source_fid": str(fid), **(props or {})})
            return extracted

        # Unfiltered small tile dataset (<= cap)
        with closing(conn.execute("SELECT f.fid, f.wkb, f.props_json FROM features f ORDER BY f.fid LIMIT ?", (cap + 1,))) as rows:
            for fid, raw_wkb, props_json in rows:
                if len(extracted) >= cap:
                    raise MediaError(f"提取要素超过 {cap} 个上限", code="extract_too_many_features", status=413)
                props = self._parse_props(props_json) or {}
                extracted.append({"geometry": bytes(raw_wkb), "_source_fid": str(fid), **props})
        return extracted
