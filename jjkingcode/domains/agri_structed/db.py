"""SQLite v7 connection manager, schema/trigger contract, and tiered WAL durability."""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Literal
import uuid

DDL_VERSION = 7
MAX_HOT_BACKUPS = 30

_CLOUD_SYNC_MARKERS = (
    "onedrive",
    "dropbox",
    "icloud",
    "googledrive",
    "google drive",
    "nutstore",
    "坚果云",
    "baidunetdisk",
    "synologydrive",
    "nextcloud",
)

_INIT_LOCK = threading.RLock()
_INITIALIZED_DBS: set[tuple[str, int, int, int]] = set()
_PATH_WRITE_LOCKS_GUARD = threading.Lock()
_PATH_WRITE_LOCKS: dict[str, threading.RLock] = {}
_PATH_GENERATIONS: dict[str, int] = {}


def compute_effective_season_area(
    policy: str | None,
    ledger_area_mu: float | None,
    confirmed_geom_area_mu: float | None,
    manual_override_mu: float | None = None,
) -> tuple[float | None, str]:
    """Single source of truth for effective season area denominator (candidate pool never participates)."""
    confirmed = float(confirmed_geom_area_mu or 0.0)
    if policy == "manual_override" and manual_override_mu and float(manual_override_mu) > 0:
        return round(float(manual_override_mu), 4), "manual_override"
    if policy == "confirmed_geom_first":
        if confirmed > 0:
            return round(confirmed, 4), "confirmed_geom"
        if ledger_area_mu and float(ledger_area_mu) > 0:
            return round(float(ledger_area_mu), 4), "ledger_fallback"
        return None, "pending"
    # ledger_first (default): candidate_pool NEVER used!
    if ledger_area_mu and float(ledger_area_mu) > 0:
        return round(float(ledger_area_mu), 4), "ledger"
    if confirmed > 0:
        return round(confirmed, 4), "confirmed_geom_fallback"
    return None, "pending"


class AgriStorageError(ValueError):
    """Domain storage error carrying HTTP-compatible code and status."""

    def __init__(self, message: str, *, code: str = "storage_error", status: int = 400, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.details = details or {}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def validate_local_db_path(db_path: Path) -> Path:
    """Reject database files located inside cloud-synced folders to prevent WAL corruption."""
    try:
        resolved = db_path.expanduser().resolve()
    except OSError:
        resolved = db_path.expanduser().absolute()
    lowered_parts = [part.lower() for part in resolved.parts]
    for part in lowered_parts:
        for marker in _CLOUD_SYNC_MARKERS:
            if marker in part:
                raise AgriStorageError(
                    f"禁止将农事生产数据库置于云同步目录中（检测到 {part!r}）：{resolved}",
                    code="unsafe_cloud_sync_path",
                    status=500,
                )
    return resolved


def _write_lock_for(resolved_path: str) -> threading.RLock:
    with _PATH_WRITE_LOCKS_GUARD:
        lock = _PATH_WRITE_LOCKS.get(resolved_path)
        if lock is None:
            lock = threading.RLock()
            _PATH_WRITE_LOCKS[resolved_path] = lock
        return lock


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def open_sqlite_connection(
    db_path: Path,
    *,
    readonly: bool = False,
    synchronous: Literal["NORMAL", "FULL"] = "NORMAL",
    mmap_bytes: int = 268_435_456,
    cache_kib: int = 64_000,
    check_same_thread: bool = True,
) -> sqlite3.Connection:
    resolved = validate_local_db_path(db_path)
    target = f"{resolved.as_uri()}?mode=ro" if readonly else str(resolved)
    conn = sqlite3.connect(
        target,
        uri=readonly,
        timeout=10.0,
        isolation_level=None,
        check_same_thread=check_same_thread,
        factory=_ClosingConnection,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        fk_on = conn.execute("PRAGMA foreign_keys").fetchone()
        if not fk_on or int(fk_on[0]) != 1:
            raise AgriStorageError("SQLite 外键约束启用失败", code="foreign_keys_unavailable", status=500)
        conn.execute("PRAGMA temp_store = MEMORY")
        if mmap_bytes > 0:
            conn.execute(f"PRAGMA mmap_size = {int(mmap_bytes)}")
        if cache_kib > 0:
            conn.execute(f"PRAGMA cache_size = -{int(cache_kib)}")
        if not readonly:
            mode_row = conn.execute("PRAGMA journal_mode = WAL").fetchone()
            if not mode_row or str(mode_row[0]).lower() != "wal":
                raise AgriStorageError(
                    f"SQLite WAL 模式启用失败（实际：{mode_row[0] if mode_row else None}）",
                    code="wal_unavailable",
                    status=500,
                )
            sync_val = "FULL" if synchronous == "FULL" else "NORMAL"
            conn.execute(f"PRAGMA synchronous = {sync_val}")
        return conn
    except BaseException:
        conn.close()
        raise


V7_DDL_SCRIPT = """
-- 0. 同库附件表（与 jjkingcode.web.attachments.AttachmentStore 共享单事务）
CREATE TABLE IF NOT EXISTS attachments (
    id               TEXT PRIMARY KEY,
    session_id       TEXT NOT NULL,
    filename         TEXT NOT NULL,
    content_type     TEXT NOT NULL,
    size             INTEGER NOT NULL,
    storage_name     TEXT NOT NULL UNIQUE,
    status           TEXT NOT NULL,
    text             TEXT,
    created_at       TEXT NOT NULL,
    metadata         TEXT NOT NULL DEFAULT '{}',
    processing_token TEXT
);

-- 1. 农场 / 管理单元（仅保存新建作季默认参考面积模板，各作季拥有独立冻结台账面积）
CREATE TABLE IF NOT EXISTS plots (
    id                     TEXT PRIMARY KEY,
    name                   TEXT NOT NULL,
    default_ledger_area_mu REAL CHECK (default_ledger_area_mu IS NULL OR default_ledger_area_mu > 0),
    status                 TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived', 'voided')),
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_plots_name_active
    ON plots(name) WHERE status = 'active';

-- 2. 作季
CREATE TABLE IF NOT EXISTS seasons (
    id                     TEXT PRIMARY KEY,
    plot_id                TEXT NOT NULL REFERENCES plots(id) ON DELETE RESTRICT,
    label                  TEXT NOT NULL,
    crop_type              TEXT CHECK (crop_type IN ('rice', 'wheat')),
    wheat_type             TEXT CHECK (wheat_type IN ('winter', 'spring')),
    crop_year              INTEGER CHECK (crop_year BETWEEN 1 AND 9999),
    season_role            TEXT,
    cropping_system        TEXT,
    variety_name           TEXT,
    parent_season_id       TEXT REFERENCES seasons(id) ON DELETE RESTRICT,
    start_date             TEXT CHECK (start_date IS NULL OR (length(start_date) = 10 AND date(start_date) IS start_date)),
    end_date               TEXT CHECK (end_date IS NULL OR (length(end_date) = 10 AND date(end_date) IS end_date)),
    ledger_area_mu         REAL CHECK (ledger_area_mu IS NULL OR ledger_area_mu > 0),
    manual_override_mu     REAL CHECK (manual_override_mu IS NULL OR manual_override_mu > 0),
    manual_override_reason TEXT,
    area_source            TEXT,
    area_basis_policy      TEXT NOT NULL DEFAULT 'ledger_first'
                           CHECK (area_basis_policy IN ('ledger_first', 'confirmed_geom_first', 'manual_override')),
    status                 TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'locked', 'archived', 'voided')),
    version                INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    locked_at              TEXT,
    active_lock_id         TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    UNIQUE (id, plot_id),
    CHECK (start_date IS NULL OR end_date IS NULL OR end_date >= start_date),
    CHECK (area_basis_policy != 'manual_override'
           OR (manual_override_mu IS NOT NULL AND length(trim(COALESCE(manual_override_reason, ''))) > 0))
);
CREATE INDEX IF NOT EXISTS idx_seasons_plot_status
    ON seasons(plot_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_seasons_plot_label_active
    ON seasons(plot_id, label) WHERE status IN ('open', 'locked');

-- 3. 作季封存完整自包含快照与解封审计表
CREATE TABLE IF NOT EXISTS season_lock_snapshots (
    lock_id         TEXT PRIMARY KEY,
    season_id       TEXT NOT NULL REFERENCES seasons(id) ON DELETE RESTRICT,
    lock_no         INTEGER NOT NULL CHECK (lock_no >= 1),
    snapshot_json   TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    boundary_digest TEXT NOT NULL,
    sources_digest  TEXT NOT NULL,
    locked_at       TEXT NOT NULL,
    lock_reason     TEXT,
    unlocked_at     TEXT,
    unlock_reason   TEXT,
    UNIQUE (season_id, lock_no),
    CHECK (unlocked_at IS NULL OR length(trim(COALESCE(unlock_reason, ''))) > 0)
);

-- 4. 提交审计批次表（含跨库 plan_id 唯一幂等索引 + 确认凭据摘要 + 轻量回滚操作号）
CREATE TABLE IF NOT EXISTS commit_batches (
    commit_id           TEXT PRIMARY KEY,
    session_id          TEXT,
    plan_id             TEXT,
    plan_digest         TEXT,
    confirmation_digest TEXT,
    kind                TEXT NOT NULL CHECK (kind IN ('agri_commit','agri_manage','spatial_sync','season_lock')),
    plot_id             TEXT REFERENCES plots(id) ON DELETE RESTRICT,
    season_id           TEXT REFERENCES seasons(id) ON DELETE RESTRICT,
    summary             TEXT,
    receipt_json        TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(receipt_json)),
    created_at          TEXT NOT NULL,
    created_ts          REAL NOT NULL,
    reverted_at         TEXT,
    reverted_by_op_id   TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_commit_batches_plan_id
    ON commit_batches(plan_id) WHERE plan_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_commit_batches_session_ts
    ON commit_batches(session_id, created_ts);
CREATE INDEX IF NOT EXISTS idx_commit_batches_season
    ON commit_batches(season_id, created_ts DESC);

-- 5. 可逆变更明细表
CREATE TABLE IF NOT EXISTS commit_mutations (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    commit_id   TEXT NOT NULL REFERENCES commit_batches(commit_id) ON DELETE RESTRICT,
    table_name  TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    op          TEXT NOT NULL CHECK (op IN ('insert','update','void','supersede_binding')),
    before_json TEXT CHECK (before_json IS NULL OR json_valid(before_json)),
    after_json  TEXT CHECK (after_json IS NULL OR json_valid(after_json))
);
CREATE INDEX IF NOT EXISTS idx_commit_mutations_commit ON commit_mutations(commit_id, seq);
CREATE INDEX IF NOT EXISTS idx_commit_mutations_entity ON commit_mutations(table_name, entity_id, seq);

-- 6. 作季剖面表
CREATE TABLE IF NOT EXISTS season_profiles (
    season_id       TEXT PRIMARY KEY REFERENCES seasons(id) ON DELETE RESTRICT,
    profile_json    TEXT NOT NULL CHECK (json_valid(profile_json)),
    field_meta_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(field_meta_json)),
    raw_inputs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(raw_inputs_json)),
    completeness    TEXT NOT NULL DEFAULT 'incomplete' CHECK (completeness IN ('complete', 'incomplete')),
    version         INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    updated_at      TEXT NOT NULL
);

-- 7. 空间同步与外部签出基线表
CREATE TABLE IF NOT EXISTS spatial_sync_batches (
    batch_id            TEXT PRIMARY KEY,
    commit_id           TEXT REFERENCES commit_batches(commit_id) ON DELETE RESTRICT,
    session_id          TEXT,
    direction           TEXT NOT NULL CHECK (direction IN (
                            'import','export_editable','checkin','web_edit','export_readonly','export_archive')),
    plot_id             TEXT NOT NULL REFERENCES plots(id) ON DELETE RESTRICT,
    season_id           TEXT REFERENCES seasons(id) ON DELETE RESTRICT,
    sync_mode           TEXT NOT NULL DEFAULT 'upsert_only' CHECK (sync_mode IN ('upsert_only','full_sync')),
    checkout_token      TEXT UNIQUE,
    checkout_scope_json TEXT CHECK (checkout_scope_json IS NULL OR json_valid(checkout_scope_json)),
    source_file_sha256  TEXT,
    diff_summary_json   TEXT NOT NULL CHECK (json_valid(diff_summary_json)),
    status              TEXT NOT NULL CHECK (status IN ('checked_out','committed','reverted')),
    created_at          TEXT NOT NULL,
    created_ts          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spatial_sync_batches_commit
    ON spatial_sync_batches(commit_id);

-- 8. 物理田块稳定身份表（几何质量与坐标来源以 current_version_id 指向的 parcel_versions 为唯一权威源）
CREATE TABLE IF NOT EXISTS parcels (
    parcel_uid             TEXT PRIMARY KEY,
    plot_id                TEXT NOT NULL REFERENCES plots(id) ON DELETE RESTRICT,
    parcel_code            TEXT,
    name                   TEXT NOT NULL,
    current_version_id     TEXT,
    base_survey_version_id TEXT,
    revision_no            INTEGER NOT NULL DEFAULT 1 CHECK (revision_no >= 1),
    default_role           TEXT NOT NULL DEFAULT 'candidate' CHECK (default_role IN ('candidate', 'excluded')),
    lifecycle_status       TEXT NOT NULL DEFAULT 'active' CHECK (lifecycle_status IN ('active','split','merged','retired')),
    source_dataset         TEXT,
    source_fid             TEXT,
    props_json             TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(props_json)),
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    UNIQUE (parcel_uid, plot_id),
    FOREIGN KEY (parcel_uid, current_version_id) REFERENCES parcel_versions(parcel_uid, version_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (parcel_uid, base_survey_version_id) REFERENCES parcel_versions(parcel_uid, version_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS idx_parcels_plot_lifecycle ON parcels(plot_id, lifecycle_status);

-- 9. 不可变几何版本表 + 原生 R-Tree
CREATE TABLE IF NOT EXISTS parcel_versions (
    rtree_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id         TEXT NOT NULL UNIQUE,
    parcel_uid         TEXT NOT NULL REFERENCES parcels(parcel_uid) ON DELETE RESTRICT,
    version_no         INTEGER NOT NULL CHECK (version_no >= 1),
    geom_wkb           BLOB NOT NULL,
    geom_sha256        TEXT NOT NULL,
    min_x              REAL NOT NULL,
    max_x              REAL NOT NULL,
    min_y              REAL NOT NULL,
    max_y              REAL NOT NULL,
    geom_area_m2       REAL NOT NULL CHECK (geom_area_m2 > 0),
    geom_area_mu       REAL GENERATED ALWAYS AS (geom_area_m2 / (2000.0 / 3.0)) STORED,
    vertex_count       INTEGER NOT NULL CHECK (vertex_count >= 4),
    coord_source_grade TEXT NOT NULL CHECK (coord_source_grade IN (
                           'survey_wgs84','external_wgs84_edit','web_wgs84_edit','gcj02_approx_edit','gcj02_approx_sketch')),
    qa_flag            TEXT NOT NULL DEFAULT 'ok' CHECK (qa_flag IN ('ok','sliver_quarantined')),
    drift_from_base_m  REAL,
    valid_from         TEXT NOT NULL,
    valid_to           TEXT,
    change_source      TEXT NOT NULL CHECK (change_source IN (
                           'import','external_checkin','web_wgs84_edit','web_amap_edit','split','merge','revert_to_survey')),
    change_reason      TEXT,
    batch_id           TEXT NOT NULL REFERENCES spatial_sync_batches(batch_id) ON DELETE RESTRICT,
    UNIQUE (parcel_uid, version_no),
    UNIQUE (parcel_uid, version_id),
    CHECK (min_x >= -180.0 AND max_x <= 180.0 AND min_y >= -90.0 AND max_y <= 90.0 AND min_x <= max_x AND min_y <= max_y),
    CHECK (qa_flag = 'sliver_quarantined' OR geom_area_m2 >= 10.0)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_pv_active ON parcel_versions(parcel_uid) WHERE valid_to IS NULL;
CREATE INDEX IF NOT EXISTS idx_pv_sha256 ON parcel_versions(parcel_uid, geom_sha256);
CREATE VIRTUAL TABLE IF NOT EXISTS rtree_parcel_versions USING rtree(id, min_x, max_x, min_y, max_y);

-- 10. 拆并血缘表
CREATE TABLE IF NOT EXISTS parcel_lineage (
    lineage_id      TEXT PRIMARY KEY,
    from_version_id TEXT NOT NULL REFERENCES parcel_versions(version_id) ON DELETE RESTRICT,
    to_version_id   TEXT NOT NULL REFERENCES parcel_versions(version_id) ON DELETE RESTRICT,
    relation_type   TEXT NOT NULL CHECK (relation_type IN ('edit','split','merge','retire','revert')),
    batch_id        TEXT NOT NULL REFERENCES spatial_sync_batches(batch_id) ON DELETE RESTRICT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_parcel_lineage_from ON parcel_lineage(from_version_id);
CREATE INDEX IF NOT EXISTS idx_parcel_lineage_to ON parcel_lineage(to_version_id);

-- 11. 作季-田块追加版本化绑定表
CREATE TABLE IF NOT EXISTS season_parcels (
    season_parcel_id  TEXT PRIMARY KEY,
    season_id         TEXT NOT NULL,
    plot_id           TEXT NOT NULL,
    parcel_uid        TEXT NOT NULL,
    parcel_version_id TEXT NOT NULL,
    binding_no        INTEGER NOT NULL DEFAULT 1 CHECK (binding_no >= 1),
    membership_role   TEXT NOT NULL CHECK (membership_role IN ('candidate','confirmed','excluded')),
    snapshot_area_mu  REAL NOT NULL CHECK (snapshot_area_mu > 0),
    effective_from    TEXT NOT NULL,
    superseded_at     TEXT,
    commit_id         TEXT NOT NULL REFERENCES commit_batches(commit_id) ON DELETE RESTRICT,
    UNIQUE (season_parcel_id, season_id),
    UNIQUE (season_id, parcel_uid, binding_no),
    FOREIGN KEY (season_id, plot_id) REFERENCES seasons(id, plot_id) ON DELETE RESTRICT,
    FOREIGN KEY (parcel_uid, plot_id) REFERENCES parcels(parcel_uid, plot_id) ON DELETE RESTRICT,
    FOREIGN KEY (parcel_uid, parcel_version_id) REFERENCES parcel_versions(parcel_uid, version_id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_season_parcels_current
    ON season_parcels(season_id, parcel_uid) WHERE superseded_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_season_parcels_role
    ON season_parcels(season_id, membership_role) WHERE superseded_at IS NULL;

-- 12. 规范化农事事件表（parcel_scope 默认 unknown，严禁缺省盲算整季）
CREATE TABLE IF NOT EXISTS agri_events (
    event_id           TEXT PRIMARY KEY,
    season_id          TEXT NOT NULL,
    plot_id            TEXT NOT NULL,
    category           TEXT NOT NULL CHECK (category IN (
                           'tillage','fertilization','irrigation','protection',
                           'observation','phenology','harvest','cost','sale')),
    event_date         TEXT,
    date_raw           TEXT,
    date_precision     TEXT NOT NULL DEFAULT 'unknown'
                       CHECK (date_precision IN ('day','relative','partial','lunar','range','month','unknown')),
    parcel_scope       TEXT NOT NULL DEFAULT 'unknown'
                       CHECK (parcel_scope IN ('whole_season','selected_parcels','partial_area','unknown')),
    primary_label      TEXT,
    quantity_value     REAL,
    quantity_unit      TEXT,
    quantity_basis     TEXT CHECK (quantity_basis IS NULL OR quantity_basis IN ('per_mu','total','unknown')),
    quantity_raw       TEXT,
    covered_area_mu    REAL CHECK (covered_area_mu IS NULL OR covered_area_mu > 0),
    frozen_area_mu     REAL CHECK (frozen_area_mu IS NULL OR frozen_area_mu > 0),
    frozen_area_source TEXT,
    frozen_area_policy TEXT,
    payload_json       TEXT NOT NULL CHECK (json_valid(payload_json)),
    field_meta_json    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(field_meta_json)),
    related_event_id   TEXT REFERENCES agri_events(event_id) ON DELETE RESTRICT,
    revision_no        INTEGER NOT NULL DEFAULT 1 CHECK (revision_no >= 1),
    is_voided          INTEGER NOT NULL DEFAULT 0 CHECK (is_voided IN (0, 1)),
    commit_id          TEXT NOT NULL REFERENCES commit_batches(commit_id) ON DELETE RESTRICT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    UNIQUE (event_id, season_id),
    FOREIGN KEY (season_id, plot_id) REFERENCES seasons(id, plot_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_agri_events_active
    ON agri_events(season_id, category, event_date) WHERE is_voided = 0;
CREATE INDEX IF NOT EXISTS idx_agri_events_commit
    ON agri_events(commit_id);

-- 13. 事件-田块关联表
CREATE TABLE IF NOT EXISTS event_parcels (
    event_id         TEXT NOT NULL,
    season_id        TEXT NOT NULL,
    season_parcel_id TEXT NOT NULL,
    PRIMARY KEY (event_id, season_parcel_id),
    FOREIGN KEY (event_id, season_id) REFERENCES agri_events(event_id, season_id) ON DELETE RESTRICT,
    FOREIGN KEY (season_parcel_id, season_id) REFERENCES season_parcels(season_parcel_id, season_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_event_parcels_season
    ON event_parcels(season_id, event_id);

-- 14. 证据溯源表
CREATE TABLE IF NOT EXISTS event_sources (
    source_id          TEXT PRIMARY KEY,
    season_id          TEXT NOT NULL REFERENCES seasons(id) ON DELETE RESTRICT,
    event_id           TEXT,
    attachment_id      TEXT REFERENCES attachments(id) ON DELETE RESTRICT,
    attachment_version TEXT,
    source_type        TEXT NOT NULL,
    quote_text         TEXT,
    metadata_json      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata_json)),
    created_at         TEXT NOT NULL,
    FOREIGN KEY (event_id, season_id) REFERENCES agri_events(event_id, season_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_event_sources_season ON event_sources(season_id, event_id);

-- 15. 归属不明暂存事件表
CREATE TABLE IF NOT EXISTS unassigned_events (
    pending_id         TEXT PRIMARY KEY,
    plan_id            TEXT NOT NULL UNIQUE,
    payload_json       TEXT NOT NULL CHECK (json_valid(payload_json)),
    sources_json       TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(sources_json)),
    raw_inputs_json    TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(raw_inputs_json)),
    is_voided          INTEGER NOT NULL DEFAULT 0 CHECK (is_voided IN (0, 1)),
    resolved_commit_id TEXT REFERENCES commit_batches(commit_id) ON DELETE RESTRICT,
    commit_id          TEXT NOT NULL REFERENCES commit_batches(commit_id) ON DELETE RESTRICT,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_unassigned_events_active
    ON unassigned_events(created_at DESC)
    WHERE is_voided = 0 AND resolved_commit_id IS NULL;

-- 16. 作季气象同步状态与站点元数据表（宿主托管参考数据）
CREATE TABLE IF NOT EXISTS season_weather_sync (
    season_id        TEXT PRIMARY KEY REFERENCES seasons(id) ON DELETE RESTRICT,
    status           TEXT NOT NULL CHECK (status IN (
                         'pending_window', 'pending_location', 'ongoing', 'complete', 'failed')),
    coord_source     TEXT CHECK (coord_source IN ('confirmed_centroid', 'candidate_centroid', 'farm_pool_centroid')),
    lon              REAL,
    lat              REAL,
    grid_lon         REAL,
    grid_lat         REAL,
    elevation_m      REAL,
    timezone         TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    window_from      TEXT,
    window_to        TEXT,
    covered_from     TEXT,
    covered_until    TEXT,
    provider         TEXT NOT NULL DEFAULT 'open_meteo_archive',
    request_url      TEXT,
    row_count        INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    content_sha256   TEXT,
    last_attempt_at  TEXT,
    last_error       TEXT,
    updated_at       TEXT NOT NULL
);

-- 17. 作季标准物理逐日气象表（模型无关 SI 单位，适配 CropGrow/APSIM/DSSAT/WOFOST）
CREATE TABLE IF NOT EXISTS season_weather_daily (
    season_id        TEXT NOT NULL REFERENCES seasons(id) ON DELETE RESTRICT,
    date             TEXT NOT NULL CHECK (length(date) = 10 AND date(date) IS date),
    tmax_c           REAL,
    tmin_c           REAL,
    tmean_c          REAL,
    precip_mm        REAL CHECK (precip_mm IS NULL OR precip_mm >= 0),
    srad_mj          REAL CHECK (srad_mj IS NULL OR srad_mj >= 0),
    sunshine_hours   REAL CHECK (sunshine_hours IS NULL OR (sunshine_hours >= 0 AND sunshine_hours <= 24.5)),
    wind_10m_ms      REAL CHECK (wind_10m_ms IS NULL OR wind_10m_ms >= 0),
    wind_10m_max_ms  REAL CHECK (wind_10m_max_ms IS NULL OR wind_10m_max_ms >= 0),
    rh_mean_pct      REAL CHECK (rh_mean_pct IS NULL OR (rh_mean_pct >= 0 AND rh_mean_pct <= 100)),
    dew_point_c      REAL,
    vap_hpa          REAL CHECK (vap_hpa IS NULL OR vap_hpa >= 0),
    et0_mm           REAL CHECK (et0_mm IS NULL OR et0_mm >= 0),
    kind             TEXT NOT NULL DEFAULT 'historical_reference'
                     CHECK (kind IN ('historical_reference', 'observed')),
    extra_json       TEXT CHECK (extra_json IS NULL OR json_valid(extra_json)),
    PRIMARY KEY (season_id, date)
) WITHOUT ROWID;

-- 18. 作季土壤参考同步状态表（与农户实测 extensions.soil_info 完全分离）
CREATE TABLE IF NOT EXISTS season_soil_sync (
    season_id        TEXT PRIMARY KEY REFERENCES seasons(id) ON DELETE RESTRICT,
    status           TEXT NOT NULL CHECK (status IN ('pending_location', 'ready', 'partial', 'failed')),
    coord_source     TEXT CHECK (coord_source IN ('confirmed_centroid', 'candidate_centroid', 'farm_pool_centroid')),
    lon              REAL,
    lat              REAL,
    sample_lon       REAL,
    sample_lat       REAL,
    offset_json      TEXT CHECK (offset_json IS NULL OR json_valid(offset_json)),
    provider         TEXT NOT NULL DEFAULT 'soilgrids_v2',
    request_url      TEXT,
    layer_count      INTEGER NOT NULL DEFAULT 0 CHECK (layer_count >= 0),
    content_sha256   TEXT,
    last_attempt_at  TEXT,
    last_error       TEXT,
    updated_at       TEXT NOT NULL
);

-- 19. 作季多层土壤物理/水力/化学剖面参考表（SoilGrids 5 层标准深度）
CREATE TABLE IF NOT EXISTS season_soil_layers (
    season_id        TEXT NOT NULL REFERENCES seasons(id) ON DELETE RESTRICT,
    depth_top_cm     INTEGER NOT NULL CHECK (depth_top_cm >= 0),
    depth_bottom_cm  INTEGER NOT NULL CHECK (depth_bottom_cm > depth_top_cm),
    depth_label      TEXT NOT NULL,
    texture_cn       TEXT,
    sand_pct         REAL CHECK (sand_pct IS NULL OR (sand_pct >= 0 AND sand_pct <= 100)),
    silt_pct         REAL CHECK (silt_pct IS NULL OR (silt_pct >= 0 AND silt_pct <= 100)),
    clay_pct         REAL CHECK (clay_pct IS NULL OR (clay_pct >= 0 AND clay_pct <= 100)),
    bd_g_cm3         REAL CHECK (bd_g_cm3 IS NULL OR bd_g_cm3 > 0),
    soc_g_kg         REAL CHECK (soc_g_kg IS NULL OR soc_g_kg >= 0),
    om_g_kg          REAL CHECK (om_g_kg IS NULL OR om_g_kg >= 0),
    ph               REAL CHECK (ph IS NULL OR (ph >= 0 AND ph <= 14)),
    total_n_g_kg     REAL CHECK (total_n_g_kg IS NULL OR total_n_g_kg >= 0),
    cec_cmol_kg      REAL CHECK (cec_cmol_kg IS NULL OR cec_cmol_kg >= 0),
    wv0010_m3_m3     REAL CHECK (wv0010_m3_m3 IS NULL OR (wv0010_m3_m3 >= 0 AND wv0010_m3_m3 <= 1)),
    wv0033_m3_m3     REAL CHECK (wv0033_m3_m3 IS NULL OR (wv0033_m3_m3 >= 0 AND wv0033_m3_m3 <= 1)),
    wv1500_m3_m3     REAL CHECK (wv1500_m3_m3 IS NULL OR (wv1500_m3_m3 >= 0 AND wv1500_m3_m3 <= 1)),
    raw_json         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(raw_json)),
    PRIMARY KEY (season_id, depth_top_cm, depth_bottom_cm)
) WITHOUT ROWID;

-- =====================================================================
-- T1: 核心业务与空间历史表严禁物理删除（即使关闭 foreign_keys 同样生效）
-- =====================================================================
CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_plots
BEFORE DELETE ON plots BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:plots');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_seasons
BEFORE DELETE ON seasons BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:seasons');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_season_lock_snapshots
BEFORE DELETE ON season_lock_snapshots BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:season_lock_snapshots');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_agri_events
BEFORE DELETE ON agri_events BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:agri_events');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_parcels
BEFORE DELETE ON parcels BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:parcels');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_parcel_versions
BEFORE DELETE ON parcel_versions BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:parcel_versions');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_season_parcels
BEFORE DELETE ON season_parcels BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:season_parcels');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_commit_batches
BEFORE DELETE ON commit_batches BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:commit_batches');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_commit_mutations
BEFORE DELETE ON commit_mutations BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:commit_mutations');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_spatial_sync_batches
BEFORE DELETE ON spatial_sync_batches BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:spatial_sync_batches');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_parcel_lineage
BEFORE DELETE ON parcel_lineage BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:parcel_lineage');
END;

CREATE TRIGGER IF NOT EXISTS trg_t1_no_delete_unassigned_events
BEFORE DELETE ON unassigned_events BEGIN
    SELECT RAISE(ABORT, 'physical_delete_forbidden:unassigned_events');
END;

-- =====================================================================
-- T2: 不可变几何版本与作季绑定仅允许单向关闭（valid_to / superseded_at）
-- =====================================================================
CREATE TRIGGER IF NOT EXISTS trg_t2_parcel_versions_immutable
BEFORE UPDATE ON parcel_versions
WHEN NOT (
    OLD.valid_to IS NULL
    AND NEW.valid_to IS NOT NULL
    AND NEW.rtree_id = OLD.rtree_id
    AND NEW.version_id = OLD.version_id
    AND NEW.parcel_uid = OLD.parcel_uid
    AND NEW.version_no = OLD.version_no
    AND NEW.geom_wkb = OLD.geom_wkb
    AND NEW.geom_sha256 = OLD.geom_sha256
    AND NEW.min_x = OLD.min_x
    AND NEW.max_x = OLD.max_x
    AND NEW.min_y = OLD.min_y
    AND NEW.max_y = OLD.max_y
    AND NEW.geom_area_m2 = OLD.geom_area_m2
    AND NEW.vertex_count = OLD.vertex_count
    AND NEW.coord_source_grade = OLD.coord_source_grade
    AND NEW.qa_flag = OLD.qa_flag
    AND NEW.drift_from_base_m IS OLD.drift_from_base_m
    AND NEW.valid_from = OLD.valid_from
    AND NEW.change_source = OLD.change_source
    AND NEW.change_reason IS OLD.change_reason
    AND NEW.batch_id = OLD.batch_id
)
BEGIN
    SELECT RAISE(ABORT, 'parcel_version_immutable');
END;

CREATE TRIGGER IF NOT EXISTS trg_t2_season_parcels_snapshot_check
BEFORE INSERT ON season_parcels
WHEN (
    SELECT ABS(NEW.snapshot_area_mu - pv.geom_area_mu)
    FROM parcel_versions pv
    WHERE pv.version_id = NEW.parcel_version_id AND pv.parcel_uid = NEW.parcel_uid
) > 1e-6
BEGIN
    SELECT RAISE(ABORT, 'season_parcel_snapshot_area_mismatch');
END;

CREATE TRIGGER IF NOT EXISTS trg_t2_season_parcels_monotonic_close
BEFORE UPDATE ON season_parcels
WHEN NOT (
    OLD.superseded_at IS NULL
    AND NEW.superseded_at IS NOT NULL
    AND NEW.season_parcel_id = OLD.season_parcel_id
    AND NEW.season_id = OLD.season_id
    AND NEW.plot_id = OLD.plot_id
    AND NEW.parcel_uid = OLD.parcel_uid
    AND NEW.parcel_version_id = OLD.parcel_version_id
    AND NEW.binding_no = OLD.binding_no
    AND NEW.membership_role = OLD.membership_role
    AND NEW.snapshot_area_mu = OLD.snapshot_area_mu
    AND NEW.effective_from = OLD.effective_from
    AND NEW.commit_id = OLD.commit_id
)
BEGIN
    SELECT RAISE(ABORT, 'season_parcel_binding_immutable');
END;

-- =====================================================================
-- T3: 新增几何版本自动同步写入原生 R-Tree 空间索引
-- =====================================================================
CREATE TRIGGER IF NOT EXISTS trg_t3_rtree_insert
AFTER INSERT ON parcel_versions BEGIN
    INSERT INTO rtree_parcel_versions(id, min_x, max_x, min_y, max_y)
    VALUES (NEW.rtree_id, NEW.min_x, NEW.max_x, NEW.min_y, NEW.max_y);
END;

-- =====================================================================
-- T4: 封存/归档作季双侧（OLD/NEW）锁定守卫，阻断增改删与跨季改挂绕锁
-- =====================================================================
CREATE TRIGGER IF NOT EXISTS trg_t4_lock_profiles_ins
BEFORE INSERT ON season_profiles
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_profiles_upd
BEFORE UPDATE ON season_profiles
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_profiles_del
BEFORE DELETE ON season_profiles
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_events_ins
BEFORE INSERT ON agri_events
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_events_upd
BEFORE UPDATE ON agri_events
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_event_parcels_ins
BEFORE INSERT ON event_parcels
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_event_parcels_upd
BEFORE UPDATE ON event_parcels
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_event_parcels_del
BEFORE DELETE ON event_parcels
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_event_sources_ins
BEFORE INSERT ON event_sources
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_event_sources_upd
BEFORE UPDATE ON event_sources
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_event_sources_del
BEFORE DELETE ON event_sources
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_season_parcels_ins
BEFORE INSERT ON season_parcels
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_season_parcels_upd
BEFORE UPDATE ON season_parcels
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_weather_sync_ins
BEFORE INSERT ON season_weather_sync
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_weather_sync_upd
BEFORE UPDATE ON season_weather_sync
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_weather_sync_del
BEFORE DELETE ON season_weather_sync
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_weather_daily_ins
BEFORE INSERT ON season_weather_daily
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_weather_daily_upd
BEFORE UPDATE ON season_weather_daily
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_weather_daily_del
BEFORE DELETE ON season_weather_daily
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_soil_sync_ins
BEFORE INSERT ON season_soil_sync
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_soil_sync_upd
BEFORE UPDATE ON season_soil_sync
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_soil_sync_del
BEFORE DELETE ON season_soil_sync
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_soil_layers_ins
BEFORE INSERT ON season_soil_layers
WHEN (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_soil_layers_upd
BEFORE UPDATE ON season_soil_layers
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
  OR (SELECT status FROM seasons WHERE id = NEW.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t4_lock_soil_layers_del
BEFORE DELETE ON season_soil_layers
WHEN (SELECT status FROM seasons WHERE id = OLD.season_id) IN ('locked', 'archived')
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

-- =====================================================================
-- T5: 实种田块必须通过固有几何质量检查且处于活跃生命周期
-- =====================================================================
CREATE TRIGGER IF NOT EXISTS trg_t5_confirmed_parcel_qa
BEFORE INSERT ON season_parcels
WHEN NEW.membership_role = 'confirmed'
  AND (
      COALESCE((SELECT qa_flag FROM parcel_versions WHERE version_id = NEW.parcel_version_id), '') != 'ok'
      OR COALESCE((SELECT lifecycle_status FROM parcels WHERE parcel_uid = NEW.parcel_uid), '') != 'active'
  )
BEGIN
    SELECT RAISE(ABORT, 'confirmed_parcel_qa_or_lifecycle_rejected');
END;

-- =====================================================================
-- T6: 作季自身台账面积/策略与封存快照保护（封存态下仅允许审计解封状态流转）
-- =====================================================================
CREATE TRIGGER IF NOT EXISTS trg_t6_seasons_self_lock
BEFORE UPDATE ON seasons
WHEN OLD.status IN ('locked', 'archived')
  AND NOT (
      OLD.status = 'locked'
      AND NEW.status IN ('open', 'archived')
      AND NEW.id = OLD.id
      AND NEW.plot_id = OLD.plot_id
      AND NEW.label = OLD.label
      AND NEW.crop_type IS OLD.crop_type
      AND NEW.wheat_type IS OLD.wheat_type
      AND NEW.crop_year IS OLD.crop_year
      AND NEW.season_role IS OLD.season_role
      AND NEW.cropping_system IS OLD.cropping_system
      AND NEW.variety_name IS OLD.variety_name
      AND NEW.parent_season_id IS OLD.parent_season_id
      AND NEW.start_date IS OLD.start_date
      AND NEW.end_date IS OLD.end_date
      AND NEW.ledger_area_mu IS OLD.ledger_area_mu
      AND NEW.manual_override_mu IS OLD.manual_override_mu
      AND NEW.manual_override_reason IS OLD.manual_override_reason
      AND NEW.area_source IS OLD.area_source
      AND NEW.area_basis_policy = OLD.area_basis_policy
  )
BEGIN
    SELECT RAISE(ABORT, 'season_locked');
END;

CREATE TRIGGER IF NOT EXISTS trg_t6_lock_snapshot_immutable
BEFORE UPDATE ON season_lock_snapshots
WHEN NOT (
    OLD.unlocked_at IS NULL
    AND NEW.unlocked_at IS NOT NULL
    AND length(trim(COALESCE(NEW.unlock_reason, ''))) > 0
    AND NEW.lock_id = OLD.lock_id
    AND NEW.season_id = OLD.season_id
    AND NEW.lock_no = OLD.lock_no
    AND NEW.snapshot_json = OLD.snapshot_json
    AND NEW.boundary_digest = OLD.boundary_digest
    AND NEW.sources_digest = OLD.sources_digest
    AND NEW.locked_at = OLD.locked_at
    AND NEW.lock_reason IS OLD.lock_reason
)
BEGIN
    SELECT RAISE(ABORT, 'lock_snapshot_immutable');
END;

-- =====================================================================
-- 当前作季四维面积对账视图（仅累计 superseded_at IS NULL 的当前有效绑定）
-- =====================================================================
CREATE VIEW IF NOT EXISTS v_season_area_reconciliation AS
SELECT
    s.id AS season_id,
    p.id AS plot_id,
    p.name AS plot_name,
    s.label AS season_label,
    s.status AS status,
    s.area_basis_policy AS area_basis_policy,
    s.ledger_area_mu AS ledger_area_mu,
    s.manual_override_mu AS manual_override_mu,
    COALESCE(SUM(CASE WHEN sp.membership_role = 'confirmed' THEN sp.snapshot_area_mu ELSE 0.0 END), 0.0) AS confirmed_geom_area_mu,
    COALESCE(SUM(CASE WHEN sp.membership_role = 'candidate' AND pv.qa_flag = 'ok' THEN sp.snapshot_area_mu ELSE 0.0 END), 0.0) AS candidate_only_area_mu,
    COALESCE(SUM(CASE WHEN sp.membership_role IN ('candidate', 'confirmed') AND pv.qa_flag = 'ok' THEN sp.snapshot_area_mu ELSE 0.0 END), 0.0) AS candidate_pool_area_mu,
    COALESCE(SUM(CASE WHEN pv.qa_flag = 'sliver_quarantined' THEN sp.snapshot_area_mu ELSE 0.0 END), 0.0) AS quarantined_area_mu,
    COALESCE(SUM(CASE WHEN sp.membership_role = 'confirmed' THEN 1 ELSE 0 END), 0) AS confirmed_parcel_cnt,
    COALESCE(SUM(CASE WHEN sp.membership_role = 'candidate' AND pv.qa_flag = 'ok' THEN 1 ELSE 0 END), 0) AS candidate_parcel_cnt,
    COALESCE(SUM(CASE WHEN sp.membership_role = 'excluded' THEN 1 ELSE 0 END), 0) AS excluded_parcel_cnt,
    COALESCE(SUM(CASE WHEN pv.qa_flag = 'sliver_quarantined' THEN 1 ELSE 0 END), 0) AS quarantined_parcel_cnt,
    COALESCE(SUM(CASE WHEN sp.membership_role IN ('confirmed', 'candidate')
                       AND pv.coord_source_grade IN ('gcj02_approx_edit', 'gcj02_approx_sketch')
                  THEN 1 ELSE 0 END), 0) AS amap_approx_cnt,
    CASE
        WHEN s.ledger_area_mu IS NOT NULL AND s.ledger_area_mu > 0
             AND COALESCE(SUM(CASE WHEN sp.membership_role = 'confirmed' THEN 1 ELSE 0 END), 0) > 0
        THEN (
            (COALESCE(SUM(CASE WHEN sp.membership_role = 'confirmed' THEN sp.snapshot_area_mu ELSE 0.0 END), 0.0) - s.ledger_area_mu)
            / s.ledger_area_mu * 100.0
        )
        ELSE NULL
    END AS area_gap_pct
FROM seasons s
JOIN plots p ON p.id = s.plot_id
LEFT JOIN season_parcels sp ON sp.season_id = s.id AND sp.superseded_at IS NULL
LEFT JOIN parcel_versions pv ON pv.version_id = sp.parcel_version_id
WHERE s.status != 'voided' AND p.status != 'voided'
GROUP BY s.id;
"""


class AgriDatabase:
    """High-performance single-user SQLite v7 manager with tiered WAL durability & hot backups."""

    def __init__(self, base_dir: str | Path | None = None):
        root = base_dir or os.environ.get("JJKINGCODE_AGRI_DIR")
        raw_base = Path(root).expanduser() if root else Path.home() / ".jjkingcode" / "agri"
        self._resolved_db_path = validate_local_db_path(raw_base / "agri.sqlite3")
        self.base_dir = raw_base
        self.db_path = self.base_dir / "agri.sqlite3"
        self.attachments_dir = self.base_dir / "attachments"
        self.backups_dir = self.base_dir / "backups"
        self._cached_write_conn: sqlite3.Connection | None = None
        self._cached_write_sig: tuple[int, int, int] | None = None
        self._cached_write_busy: bool = False

    def close(self) -> None:
        try:
            from . import env_sync
            env_sync.cancel_for_db(self._resolved_db_path)
        except Exception:
            pass
        conn = self._cached_write_conn
        self._cached_write_conn = None
        self._cached_write_sig = None
        self._cached_write_busy = False
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def __del__(self) -> None:
        self.close()

    def connect(
        self,
        *,
        readonly: bool = False,
        synchronous: Literal["NORMAL", "FULL"] = "NORMAL",
    ) -> sqlite3.Connection:
        return open_sqlite_connection(self.db_path, readonly=readonly, synchronous=synchronous)

    def ensure_initialized(self) -> None:
        resolved = str(validate_local_db_path(self.db_path))
        with _INIT_LOCK:
            try:
                st = os.stat(self.db_path)
            except FileNotFoundError:
                st = None
            if st is not None and st.st_size > 0 and (resolved, st.st_dev, st.st_ino, DDL_VERSION) in _INITIALIZED_DBS:
                return
            for item in [entry for entry in _INITIALIZED_DBS if entry[0] == resolved]:
                _INITIALIZED_DBS.discard(item)

            self.base_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
            try:
                self.base_dir.chmod(0o700)
            except OSError:
                pass
            with self.connect(readonly=False, synchronous="NORMAL") as conn:
                existing_tables = {
                    r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "plots" in existing_tables:
                    plot_cols = {r[1] for r in conn.execute("PRAGMA table_info(plots)").fetchall()}
                    if "status" not in plot_cols or "default_ledger_area_mu" not in plot_cols:
                        raise AgriStorageError(
                            "检测到旧版（pre-v7）农事数据库结构；当前系统遵循零兼容纯净基线，请移存旧库后初始化 v7 新库",
                            code="legacy_schema_unsupported",
                            status=409,
                        )
                conn.executescript(V7_DDL_SCRIPT)
                conn.execute(f"PRAGMA user_version = {DDL_VERSION}")
            try:
                self.db_path.chmod(0o600)
            except OSError:
                pass
            _PATH_GENERATIONS[resolved] = _PATH_GENERATIONS.get(resolved, 0) + 1
            st = os.stat(self.db_path)
            _INITIALIZED_DBS.add((resolved, st.st_dev, st.st_ino, DDL_VERSION))

    @contextmanager
    def read_tx(self):
        if not self.db_path.is_file():
            yield None
            return
        self.ensure_initialized()
        with self.connect(readonly=True) as conn:
            conn.execute("BEGIN")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def _acquire_write_conn(self, resolved: str) -> tuple[sqlite3.Connection, bool]:
        if self._cached_write_busy:
            return open_sqlite_connection(self.db_path, readonly=False, synchronous="NORMAL"), True
        st = os.stat(self.db_path)
        gen = _PATH_GENERATIONS.get(resolved, 0)
        sig = (st.st_dev, st.st_ino, gen)
        if self._cached_write_conn is not None and self._cached_write_sig != sig:
            self.close()
        if self._cached_write_conn is None:
            self._cached_write_conn = open_sqlite_connection(
                self.db_path,
                readonly=False,
                synchronous="NORMAL",
                check_same_thread=False,
            )
            self._cached_write_sig = sig
        self._cached_write_busy = True
        return self._cached_write_conn, False

    @contextmanager
    def write_tx(
        self,
        *,
        durability: Literal["normal", "full_with_backup"] = "normal",
        reason: str = "mutation",
    ):
        self.ensure_initialized()
        resolved = str(self._resolved_db_path)
        lock = _write_lock_for(resolved)
        with lock:
            if durability == "full_with_backup":
                self.create_hot_backup(reason=reason)
                conn, ephemeral = self._acquire_write_conn(resolved)
                try:
                    # Enforce synchronous=FULL BEFORE starting transaction
                    conn.execute("PRAGMA synchronous = FULL")
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        yield conn
                        conn.execute("COMMIT")
                    except BaseException:
                        try:
                            conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise
                    finally:
                        try:
                            conn.execute("PRAGMA synchronous = NORMAL")
                        except sqlite3.Error:
                            pass
                    try:
                        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                    except sqlite3.Error:
                        pass
                finally:
                    if ephemeral:
                        conn.close()
                    else:
                        self._cached_write_busy = False
            else:
                conn, ephemeral = self._acquire_write_conn(resolved)
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        yield conn
                        conn.execute("COMMIT")
                    except BaseException:
                        try:
                            conn.execute("ROLLBACK")
                        except sqlite3.Error:
                            pass
                        raise
                finally:
                    if ephemeral:
                        conn.close()
                    else:
                        self._cached_write_busy = False

    def create_hot_backup(self, *, reason: str = "manual") -> dict:
        """Create an atomic SQLite online backup with attachment manifest and 30-file rotation."""
        self.ensure_initialized()
        self.backups_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        safe_reason = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (reason or "backup"))[:32]
        stem = f"agri_{ts}_{safe_reason}_{uuid.uuid4().hex[:8]}"
        backup_db_path = self.backups_dir / f"{stem}.sqlite3"
        manifest_path = self.backups_dir / f"{stem}.manifest.json"

        with self.connect(readonly=True) as src_conn:
            dst_conn = sqlite3.connect(str(backup_db_path))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()

        # Verify backup integrity & R-Tree parity before accepting
        with open_sqlite_connection(backup_db_path, readonly=True) as chk:
            qc = chk.execute("PRAGMA quick_check").fetchone()
            if not qc or qc[0] != "ok":
                backup_db_path.unlink(missing_ok=True)
                raise AgriStorageError(f"热备快照完整性校验失败：{qc}", code="backup_corrupt", status=500)
            fk_issues = chk.execute("PRAGMA foreign_key_check").fetchall()
            if fk_issues:
                backup_db_path.unlink(missing_ok=True)
                raise AgriStorageError("热备快照外键一致性校验失败", code="backup_fk_corrupt", status=500)
            pv_cnt = int(chk.execute("SELECT COUNT(*) FROM parcel_versions").fetchone()[0])
            rt_cnt = int(chk.execute("SELECT COUNT(*) FROM rtree_parcel_versions").fetchone()[0])
            if pv_cnt != rt_cnt:
                backup_db_path.unlink(missing_ok=True)
                raise AgriStorageError(
                    f"热备快照 R-Tree 计数不一致（versions={pv_cnt}, rtree={rt_cnt}）",
                    code="backup_rtree_mismatch",
                    status=500,
                )

        att_manifest: list[dict] = []
        if self.attachments_dir.is_dir():
            for fpath in sorted(self.attachments_dir.iterdir()):
                if fpath.is_file():
                    att_manifest.append({
                        "name": fpath.name,
                        "size": fpath.stat().st_size,
                        "sha256": sha256_file(fpath),
                    })

        manifest = {
            "backup_file": backup_db_path.name,
            "created_at": utc_now_iso(),
            "reason": reason,
            "ddl_version": DDL_VERSION,
            "db_sha256": sha256_file(backup_db_path),
            "parcel_versions_count": pv_cnt,
            "rtree_count": rt_cnt,
            "attachments": att_manifest,
        }
        manifest_path.write_text(canonical_json(manifest), encoding="utf-8")
        try:
            backup_db_path.chmod(0o600)
            manifest_path.chmod(0o600)
        except OSError:
            pass

        self._rotate_backups()
        return {"backup_path": str(backup_db_path), "manifest_path": str(manifest_path), **manifest}

    def _rotate_backups(self, keep: int = MAX_HOT_BACKUPS) -> None:
        if not self.backups_dir.is_dir():
            return
        snapshots = sorted(self.backups_dir.glob("agri_*.sqlite3"), key=lambda p: p.name)
        if len(snapshots) <= keep:
            return
        for old_db in snapshots[: len(snapshots) - keep]:
            old_manifest = old_db.with_suffix(".manifest.json")
            old_db.unlink(missing_ok=True)
            old_manifest.unlink(missing_ok=True)

    def verify_and_restore_backup(self, backup_db_path: str | Path) -> dict:
        """Verify backup integrity, FK consistency, R-Tree parity & attachment hashes, then restore."""
        bpath = Path(backup_db_path)
        if not bpath.is_file():
            raise AgriStorageError(f"备份文件不存在：{bpath}", code="backup_not_found", status=404)
        mpath = bpath.with_suffix(".manifest.json")
        manifest = json.loads(mpath.read_text(encoding="utf-8")) if mpath.is_file() else None
        if manifest and manifest.get("db_sha256") != sha256_file(bpath):
            raise AgriStorageError("备份文件 SHA-256 与清单不符", code="backup_hash_mismatch", status=500)

        with open_sqlite_connection(bpath, readonly=True) as chk:
            ic = chk.execute("PRAGMA integrity_check").fetchone()
            if not ic or ic[0] != "ok":
                raise AgriStorageError(f"备份 integrity_check 失败：{ic}", code="backup_corrupt", status=500)
            fk = chk.execute("PRAGMA foreign_key_check").fetchall()
            if fk:
                raise AgriStorageError("备份 foreign_key_check 失败", code="backup_fk_corrupt", status=500)
            pv_cnt = int(chk.execute("SELECT COUNT(*) FROM parcel_versions").fetchone()[0])
            rt_cnt = int(chk.execute("SELECT COUNT(*) FROM rtree_parcel_versions").fetchone()[0])
            if pv_cnt != rt_cnt:
                raise AgriStorageError("备份 R-Tree 数量与版本表不一致", code="backup_rtree_mismatch", status=500)
            if pv_cnt > 0:
                mismatch = chk.execute(
                    """
                    SELECT COUNT(*) FROM parcel_versions pv
                    LEFT JOIN rtree_parcel_versions rt ON rt.id = pv.rtree_id
                    WHERE rt.id IS NULL
                       OR ABS(rt.min_x - pv.min_x) > 1e-5
                       OR ABS(rt.max_x - pv.max_x) > 1e-5
                       OR ABS(rt.min_y - pv.min_y) > 1e-5
                       OR ABS(rt.max_y - pv.max_y) > 1e-5
                    """
                ).fetchone()[0]
                if int(mismatch) != 0:
                    raise AgriStorageError("备份 R-Tree 包围盒与几何版本不一致", code="backup_rtree_bounds_mismatch", status=500)

        if manifest and manifest.get("attachments"):
            for item in manifest["attachments"]:
                apath = self.attachments_dir / item["name"]
                if not apath.is_file() or sha256_file(apath) != item["sha256"]:
                    raise AgriStorageError(
                        f"备份关联附件缺失或哈希不匹配：{item['name']}",
                        code="backup_attachment_mismatch",
                        status=500,
                    )

        resolved = str(validate_local_db_path(self.db_path))
        lock = _write_lock_for(resolved)
        with lock, _INIT_LOCK:
            self.close()
            _PATH_GENERATIONS[resolved] = _PATH_GENERATIONS.get(resolved, 0) + 1
            self.base_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
            src = sqlite3.connect(f"{bpath.resolve().as_uri()}?mode=ro", uri=True)
            dst = sqlite3.connect(str(self.db_path))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            for entry in [item for item in _INITIALIZED_DBS if item[0] == resolved]:
                _INITIALIZED_DBS.discard(entry)
            self.ensure_initialized()

        return {
            "restored": True,
            "integrity_check": "ok",
            "foreign_key_check": "ok",
            "parcel_versions_count": pv_cnt,
            "rtree_count": rt_cnt,
        }
