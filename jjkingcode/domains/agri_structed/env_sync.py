"""Host-managed, model-agnostic seasonal weather & 5-layer soil reference sync engine."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import datetime as dt
import math
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any

import shapely

from .db import AgriDatabase, AgriStorageError, canonical_json, sha256_hex, utc_now_iso
from .tools import geo_soil, weather

SOIL_DRIFT_THRESHOLD_M = 200.0
WEATHER_DRIFT_THRESHOLD_M = 2000.0
ACTIVE_OPEN_WINDOW_LOOKBACK_DAYS = 180

_REGISTRY_LOCK = threading.RLock()
_SEASON_LOCKS: dict[tuple[str, str], threading.RLock] = {}
_CANCELED_DBS: set[str] = set()
_IN_FLIGHT: dict[tuple[str, str], Future[Any]] = {}
_PENDING_RESYNC: set[tuple[str, str]] = set()
_EXECUTOR: ThreadPoolExecutor | None = None


def _get_executor() -> ThreadPoolExecutor:
    global _EXECUTOR
    with _REGISTRY_LOCK:
        if _EXECUTOR is None:
            _EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agri-env-sync")
        return _EXECUTOR


def _season_lock(db_key: str, season_id: str) -> threading.RLock:
    key = (db_key, season_id)
    with _REGISTRY_LOCK:
        lock = _SEASON_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SEASON_LOCKS[key] = lock
        return lock


def cancel_for_db(resolved_db_path: str | Path) -> None:
    db_key = str(Path(resolved_db_path).resolve())
    with _REGISTRY_LOCK:
        _CANCELED_DBS.add(db_key)
        for key in [k for k in _PENDING_RESYNC if k[0] == db_key]:
            _PENDING_RESYNC.discard(key)


def wait_idle(db_path: str | Path | None = None, *, timeout: float = 30.0) -> None:
    db_key = str(Path(db_path).resolve()) if db_path is not None else None
    deadline = dt.datetime.now(dt.timezone.utc).timestamp() + timeout
    while True:
        with _REGISTRY_LOCK:
            futures = [
                fut for (k_db, _), fut in _IN_FLIGHT.items()
                if (db_key is None or k_db == db_key)
            ]
        if not futures:
            return
        remaining = max(0.05, deadline - dt.datetime.now(dt.timezone.utc).timestamp())
        for fut in futures:
            fut.result(timeout=remaining)


def haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _area_weighted_centroid(rows: list[Any]) -> tuple[float, float] | None:
    total_w = 0.0
    sum_lon = 0.0
    sum_lat = 0.0
    for r in rows:
        geom = shapely.from_wkb(bytes(r["geom_wkb"]))
        if geom.is_empty:
            continue
        c = geom.centroid
        w = float(r["geom_area_m2"] or 0.0)
        if w <= 0:
            w = 1.0
        sum_lon += c.x * w
        sum_lat += c.y * w
        total_w += w
    if total_w <= 0:
        return None
    return round(sum_lon / total_w, 6), round(sum_lat / total_w, 6)


def resolve_season_location(conn: sqlite3.Connection, season_id: str) -> dict[str, Any] | None:
    s_row = conn.execute("SELECT plot_id FROM seasons WHERE id = ? AND status != 'voided'", (season_id,)).fetchone()
    if s_row is None:
        return None
    plot_id = s_row["plot_id"]

    queries = (
        (
            "confirmed_centroid",
            """
            SELECT pv.geom_wkb, pv.geom_area_m2
            FROM season_parcels sp
            JOIN parcel_versions pv ON pv.version_id = sp.parcel_version_id
            WHERE sp.season_id = ? AND sp.superseded_at IS NULL
              AND sp.membership_role = 'confirmed' AND pv.qa_flag = 'ok'
            """,
            (season_id,),
        ),
        (
            "candidate_centroid",
            """
            SELECT pv.geom_wkb, pv.geom_area_m2
            FROM season_parcels sp
            JOIN parcel_versions pv ON pv.version_id = sp.parcel_version_id
            WHERE sp.season_id = ? AND sp.superseded_at IS NULL
              AND sp.membership_role = 'candidate' AND pv.qa_flag = 'ok'
            """,
            (season_id,),
        ),
        (
            "farm_pool_centroid",
            """
            SELECT pv.geom_wkb, pv.geom_area_m2
            FROM parcels p
            JOIN parcel_versions pv ON pv.version_id = p.current_version_id
            WHERE p.plot_id = ? AND p.lifecycle_status = 'active'
              AND p.default_role != 'excluded' AND pv.qa_flag = 'ok'
            """,
            (plot_id,),
        ),
    )
    for source_kind, sql, params in queries:
        rows = conn.execute(sql, params).fetchall()
        if not rows:
            continue
        coords = _area_weighted_centroid(rows)
        if coords is not None:
            return {"lon": coords[0], "lat": coords[1], "coord_source": source_kind, "parcel_count": len(rows)}
    return None


def resolve_season_weather_window(
    conn: sqlite3.Connection,
    season_id: str,
    *,
    today: dt.date | None = None,
) -> tuple[dt.date, dt.date, bool] | None:
    ref_today = today or dt.date.today()
    s_row = conn.execute(
        "SELECT start_date, end_date, status FROM seasons WHERE id = ? AND status != 'voided'",
        (season_id,),
    ).fetchone()
    if s_row is None:
        return None

    ev_agg = conn.execute(
        """
        SELECT
            MIN(event_date) AS ev_min,
            MAX(event_date) AS ev_max,
            MAX(CASE WHEN category = 'harvest' THEN event_date END) AS harvest_max
        FROM agri_events
        WHERE season_id = ? AND is_voided = 0 AND event_date IS NOT NULL
        """,
        (season_id,),
    ).fetchone()

    start_str = s_row["start_date"] or (ev_agg["ev_min"] if ev_agg else None)
    if not start_str:
        return None
    start = dt.date.fromisoformat(start_str)
    if start > ref_today:
        return None

    if s_row["end_date"]:
        req_end = dt.date.fromisoformat(s_row["end_date"])
        end = min(req_end, ref_today)
        is_open_ended = req_end >= ref_today
    elif ev_agg and ev_agg["harvest_max"]:
        end = min(dt.date.fromisoformat(ev_agg["harvest_max"]), ref_today)
        is_open_ended = False
    else:
        anchor_str = (ev_agg["ev_max"] if ev_agg and ev_agg["ev_max"] else None) or start_str
        anchor = dt.date.fromisoformat(anchor_str)
        if (ref_today - anchor).days <= ACTIVE_OPEN_WINDOW_LOOKBACK_DAYS:
            end = ref_today
            is_open_ended = True
        else:
            end = anchor
            is_open_ended = False

    if end < start:
        end = start
    return start, end, is_open_ended


def _weather_content_sha(rows: list[dict[str, Any]]) -> str:
    return sha256_hex(canonical_json(rows).encode("utf-8"))


def _soil_content_sha(layers: list[dict[str, Any]]) -> str:
    return sha256_hex(canonical_json(layers).encode("utf-8"))


def _upsert_weather_sync_row(conn: sqlite3.Connection, values: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO season_weather_sync(
            season_id, status, coord_source, lon, lat, grid_lon, grid_lat, elevation_m,
            timezone, window_from, window_to, covered_from, covered_until, provider,
            request_url, row_count, content_sha256, last_attempt_at, last_error, updated_at
        ) VALUES (
            :season_id, :status, :coord_source, :lon, :lat, :grid_lon, :grid_lat, :elevation_m,
            :timezone, :window_from, :window_to, :covered_from, :covered_until, :provider,
            :request_url, :row_count, :content_sha256, :last_attempt_at, :last_error, :updated_at
        )
        ON CONFLICT(season_id) DO UPDATE SET
            status = excluded.status,
            coord_source = excluded.coord_source,
            lon = excluded.lon,
            lat = excluded.lat,
            grid_lon = excluded.grid_lon,
            grid_lat = excluded.grid_lat,
            elevation_m = excluded.elevation_m,
            timezone = excluded.timezone,
            window_from = excluded.window_from,
            window_to = excluded.window_to,
            covered_from = excluded.covered_from,
            covered_until = excluded.covered_until,
            provider = excluded.provider,
            request_url = excluded.request_url,
            row_count = excluded.row_count,
            content_sha256 = excluded.content_sha256,
            last_attempt_at = excluded.last_attempt_at,
            last_error = excluded.last_error,
            updated_at = excluded.updated_at
        """,
        values,
    )


def _upsert_soil_sync_row(conn: sqlite3.Connection, values: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO season_soil_sync(
            season_id, status, coord_source, lon, lat, sample_lon, sample_lat, offset_json,
            provider, request_url, layer_count, content_sha256, last_attempt_at, last_error, updated_at
        ) VALUES (
            :season_id, :status, :coord_source, :lon, :lat, :sample_lon, :sample_lat, :offset_json,
            :provider, :request_url, :layer_count, :content_sha256, :last_attempt_at, :last_error, :updated_at
        )
        ON CONFLICT(season_id) DO UPDATE SET
            status = excluded.status,
            coord_source = excluded.coord_source,
            lon = excluded.lon,
            lat = excluded.lat,
            sample_lon = excluded.sample_lon,
            sample_lat = excluded.sample_lat,
            offset_json = excluded.offset_json,
            provider = excluded.provider,
            request_url = excluded.request_url,
            layer_count = excluded.layer_count,
            content_sha256 = excluded.content_sha256,
            last_attempt_at = excluded.last_attempt_at,
            last_error = excluded.last_error,
            updated_at = excluded.updated_at
        """,
        values,
    )


def _upsert_daily_rows(conn: sqlite3.Connection, season_id: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    conn.executemany(
        """
        INSERT INTO season_weather_daily(
            season_id, date, tmax_c, tmin_c, tmean_c, precip_mm, srad_mj, sunshine_hours,
            wind_10m_ms, wind_10m_max_ms, rh_mean_pct, dew_point_c, vap_hpa, et0_mm, kind, extra_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(season_id, date) DO UPDATE SET
            tmax_c = excluded.tmax_c,
            tmin_c = excluded.tmin_c,
            tmean_c = excluded.tmean_c,
            precip_mm = excluded.precip_mm,
            srad_mj = excluded.srad_mj,
            sunshine_hours = excluded.sunshine_hours,
            wind_10m_ms = excluded.wind_10m_ms,
            wind_10m_max_ms = excluded.wind_10m_max_ms,
            rh_mean_pct = excluded.rh_mean_pct,
            dew_point_c = excluded.dew_point_c,
            vap_hpa = excluded.vap_hpa,
            et0_mm = excluded.et0_mm,
            kind = excluded.kind,
            extra_json = excluded.extra_json
        """,
        [
            (
                season_id, r["date"], r.get("tmax_c"), r.get("tmin_c"), r.get("tmean_c"),
                r.get("precip_mm"), r.get("srad_mj"), r.get("sunshine_hours"),
                r.get("wind_10m_ms"), r.get("wind_10m_max_ms"), r.get("rh_mean_pct"),
                r.get("dew_point_c"), r.get("vap_hpa"), r.get("et0_mm"),
                r.get("kind") or "historical_reference",
                canonical_json(r["extra"]) if r.get("extra") is not None else None,
            )
            for r in rows
        ],
    )


def _season_is_open(conn: sqlite3.Connection, season_id: str) -> bool:
    row = conn.execute("SELECT status FROM seasons WHERE id = ?", (season_id,)).fetchone()
    return row is not None and row["status"] == "open"


def _sync_soil(
    db: AgriDatabase,
    season_id: str,
    location: dict[str, Any] | None,
    existing: dict[str, Any] | None,
    *,
    force: bool,
) -> str:
    now = utc_now_iso()
    if location is None:
        if existing and existing.get("status") == "pending_location":
            return "pending_location"
        with db.write_tx(durability="normal", reason="env_soil_pending") as conn:
            if not _season_is_open(conn, season_id):
                return existing.get("status", "skipped") if existing else "skipped"
            _upsert_soil_sync_row(conn, {
                "season_id": season_id,
                "status": "pending_location",
                "coord_source": None,
                "lon": None,
                "lat": None,
                "sample_lon": existing.get("sample_lon") if existing else None,
                "sample_lat": existing.get("sample_lat") if existing else None,
                "offset_json": existing.get("offset_json") if existing else None,
                "provider": "soilgrids_v2",
                "request_url": existing.get("request_url") if existing else None,
                "layer_count": int(existing.get("layer_count") or 0) if existing else 0,
                "content_sha256": existing.get("content_sha256") if existing else None,
                "last_attempt_at": existing.get("last_attempt_at") if existing else None,
                "last_error": None,
                "updated_at": now,
            })
        return "pending_location"

    lon = float(location["lon"])
    lat = float(location["lat"])
    coord_source = location["coord_source"]

    drifted = (
        existing is None
        or existing.get("lon") is None
        or existing.get("lat") is None
        or haversine_m(float(existing["lon"]), float(existing["lat"]), lon, lat) > SOIL_DRIFT_THRESHOLD_M
    )
    need_fetch = (
        force
        or existing is None
        or existing.get("status") in ("pending_location", "failed")
        or int(existing.get("layer_count") or 0) == 0
        or drifted
    )

    if not need_fetch:
        if existing.get("coord_source") != coord_source or float(existing["lon"]) != lon or float(existing["lat"]) != lat:
            with db.write_tx(durability="normal", reason="env_soil_meta") as conn:
                if _season_is_open(conn, season_id):
                    conn.execute(
                        "UPDATE season_soil_sync SET coord_source = ?, lon = ?, lat = ?, updated_at = ? WHERE season_id = ?",
                        (coord_source, lon, lat, now, season_id),
                    )
        return str(existing["status"])

    try:
        profile = geo_soil.query_soil_profile(lon, lat)
        if not profile or not profile.get("layers"):
            raise ValueError("SoilGrids 未返回该坐标的有效土壤剖面")
    except Exception as exc:
        err_msg = str(exc)[:500]
        with db.write_tx(durability="normal", reason="env_soil_failed") as conn:
            if not _season_is_open(conn, season_id):
                return existing.get("status", "skipped") if existing else "skipped"
            _upsert_soil_sync_row(conn, {
                "season_id": season_id,
                "status": "failed",
                "coord_source": coord_source,
                "lon": lon,
                "lat": lat,
                "sample_lon": existing.get("sample_lon") if existing else None,
                "sample_lat": existing.get("sample_lat") if existing else None,
                "offset_json": existing.get("offset_json") if existing else None,
                "provider": "soilgrids_v2",
                "request_url": existing.get("request_url") if existing else None,
                "layer_count": int(existing.get("layer_count") or 0) if existing else 0,
                "content_sha256": existing.get("content_sha256") if existing else None,
                "last_attempt_at": now,
                "last_error": err_msg,
                "updated_at": now,
            })
        return "failed"

    layers = profile["layers"]
    status = "ready" if len(layers) == len(geo_soil.SOIL_DEPTH_BOUNDS) else "partial"
    content_sha = _soil_content_sha(layers)
    sample = profile.get("sample_coordinates") or {}
    offset_json = canonical_json(profile["offset"]) if profile.get("offset") else None

    with db.write_tx(durability="normal", reason="env_soil_sync") as conn:
        if not _season_is_open(conn, season_id):
            return existing.get("status", "skipped") if existing else "skipped"
        conn.execute("DELETE FROM season_soil_layers WHERE season_id = ?", (season_id,))
        conn.executemany(
            """
            INSERT INTO season_soil_layers(
                season_id, depth_top_cm, depth_bottom_cm, depth_label, texture_cn,
                sand_pct, silt_pct, clay_pct, bd_g_cm3, soc_g_kg, om_g_kg, ph,
                total_n_g_kg, cec_cmol_kg, wv0010_m3_m3, wv0033_m3_m3, wv1500_m3_m3, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    season_id, lyr["depth_top_cm"], lyr["depth_bottom_cm"], lyr["depth_label"], lyr.get("texture_cn"),
                    lyr.get("sand_pct"), lyr.get("silt_pct"), lyr.get("clay_pct"),
                    lyr.get("bd_g_cm3"), lyr.get("soc_g_kg"), lyr.get("om_g_kg"), lyr.get("ph"),
                    lyr.get("total_n_g_kg"), lyr.get("cec_cmol_kg"),
                    lyr.get("wv0010_m3_m3"), lyr.get("wv0033_m3_m3"), lyr.get("wv1500_m3_m3"),
                    canonical_json(lyr.get("raw_values") or {}),
                )
                for lyr in layers
            ],
        )
        _upsert_soil_sync_row(conn, {
            "season_id": season_id,
            "status": status,
            "coord_source": coord_source,
            "lon": lon,
            "lat": lat,
            "sample_lon": sample.get("lon"),
            "sample_lat": sample.get("lat"),
            "offset_json": offset_json,
            "provider": profile.get("provider") or "soilgrids_v2",
            "request_url": profile.get("request_url"),
            "layer_count": len(layers),
            "content_sha256": content_sha,
            "last_attempt_at": now,
            "last_error": None,
            "updated_at": now,
        })
    return status


def _sync_weather(
    db: AgriDatabase,
    season_id: str,
    location: dict[str, Any] | None,
    window: tuple[dt.date, dt.date, bool] | None,
    existing: dict[str, Any] | None,
    *,
    force: bool,
) -> str:
    now = utc_now_iso()
    if window is None:
        if existing and existing.get("status") == "pending_window":
            return "pending_window"
        with db.write_tx(durability="normal", reason="env_weather_pending_win") as conn:
            if not _season_is_open(conn, season_id):
                return existing.get("status", "skipped") if existing else "skipped"
            _upsert_weather_sync_row(conn, {
                "season_id": season_id,
                "status": "pending_window",
                "coord_source": location["coord_source"] if location else None,
                "lon": location["lon"] if location else None,
                "lat": location["lat"] if location else None,
                "grid_lon": existing.get("grid_lon") if existing else None,
                "grid_lat": existing.get("grid_lat") if existing else None,
                "elevation_m": existing.get("elevation_m") if existing else None,
                "timezone": existing.get("timezone", "Asia/Shanghai") if existing else "Asia/Shanghai",
                "window_from": None,
                "window_to": None,
                "covered_from": existing.get("covered_from") if existing else None,
                "covered_until": existing.get("covered_until") if existing else None,
                "provider": "open_meteo_archive",
                "request_url": existing.get("request_url") if existing else None,
                "row_count": int(existing.get("row_count") or 0) if existing else 0,
                "content_sha256": existing.get("content_sha256") if existing else None,
                "last_attempt_at": existing.get("last_attempt_at") if existing else None,
                "last_error": None,
                "updated_at": now,
            })
        return "pending_window"

    win_from, win_to, is_open_ended = window
    wf_s, wt_s = win_from.isoformat(), win_to.isoformat()

    if location is None:
        if (
            existing
            and existing.get("status") == "pending_location"
            and existing.get("window_from") == wf_s
            and existing.get("window_to") == wt_s
        ):
            return "pending_location"
        with db.write_tx(durability="normal", reason="env_weather_pending_loc") as conn:
            if not _season_is_open(conn, season_id):
                return existing.get("status", "skipped") if existing else "skipped"
            _upsert_weather_sync_row(conn, {
                "season_id": season_id,
                "status": "pending_location",
                "coord_source": None,
                "lon": None,
                "lat": None,
                "grid_lon": existing.get("grid_lon") if existing else None,
                "grid_lat": existing.get("grid_lat") if existing else None,
                "elevation_m": existing.get("elevation_m") if existing else None,
                "timezone": existing.get("timezone", "Asia/Shanghai") if existing else "Asia/Shanghai",
                "window_from": wf_s,
                "window_to": wt_s,
                "covered_from": existing.get("covered_from") if existing else None,
                "covered_until": existing.get("covered_until") if existing else None,
                "provider": "open_meteo_archive",
                "request_url": existing.get("request_url") if existing else None,
                "row_count": int(existing.get("row_count") or 0) if existing else 0,
                "content_sha256": existing.get("content_sha256") if existing else None,
                "last_attempt_at": existing.get("last_attempt_at") if existing else None,
                "last_error": None,
                "updated_at": now,
            })
        return "pending_location"

    lon = float(location["lon"])
    lat = float(location["lat"])
    coord_source = location["coord_source"]

    drifted = (
        existing is None
        or existing.get("lon") is None
        or existing.get("lat") is None
        or haversine_m(float(existing["lon"]), float(existing["lat"]), lon, lat) > WEATHER_DRIFT_THRESHOLD_M
    )
    has_coverage = bool(
        existing
        and int(existing.get("row_count") or 0) > 0
        and existing.get("covered_from")
        and existing.get("covered_until")
    )
    need_full_reset = force or not has_coverage or drifted
    if not need_full_reset and existing is not None:
        cov_from = dt.date.fromisoformat(existing["covered_from"])
        cov_until = dt.date.fromisoformat(existing["covered_until"])
        if win_to < cov_from or win_from > cov_until:
            need_full_reset = True

    try:
        if need_full_reset:
            series = weather.fetch_daily(lon, lat, win_from, win_to, allow_trailing_nulls=True)
            rows = series["daily"]
            ref = series["reference"]
            cov_f = rows[0]["date"] if rows else None
            cov_u = rows[-1]["date"] if rows else None
            status = "complete" if (cov_u == wt_s and not is_open_ended) else "ongoing"
            with db.write_tx(durability="normal", reason="env_weather_sync") as conn:
                if not _season_is_open(conn, season_id):
                    return existing.get("status", "skipped") if existing else "skipped"
                conn.execute("DELETE FROM season_weather_daily WHERE season_id = ?", (season_id,))
                _upsert_daily_rows(conn, season_id, rows)
                all_rows = [
                    dict(r) for r in conn.execute(
                        "SELECT * FROM season_weather_daily WHERE season_id = ? ORDER BY date ASC",
                        (season_id,),
                    ).fetchall()
                ]
                _upsert_weather_sync_row(conn, {
                    "season_id": season_id,
                    "status": status,
                    "coord_source": coord_source,
                    "lon": lon,
                    "lat": lat,
                    "grid_lon": ref["grid_coordinates"].get("lon"),
                    "grid_lat": ref["grid_coordinates"].get("lat"),
                    "elevation_m": ref.get("elevation_m"),
                    "timezone": ref.get("timezone") or "Asia/Shanghai",
                    "window_from": wf_s,
                    "window_to": wt_s,
                    "covered_from": cov_f,
                    "covered_until": cov_u,
                    "provider": ref.get("provider") or "open_meteo_archive",
                    "request_url": ref.get("request_url"),
                    "row_count": len(all_rows),
                    "content_sha256": _weather_content_sha(all_rows),
                    "last_attempt_at": now,
                    "last_error": None,
                    "updated_at": now,
                })
            return status

        assert existing is not None
        cov_from = dt.date.fromisoformat(existing["covered_from"])
        cov_until = dt.date.fromisoformat(existing["covered_until"])
        need_trim = (win_from > cov_from) or (win_to < cov_until)
        head_range = (win_from, cov_from - dt.timedelta(days=1)) if win_from < cov_from else None
        tail_range = (cov_until + dt.timedelta(days=1), win_to) if win_to > cov_until else None

        if not need_trim and not head_range and not tail_range:
            desired_status = "complete" if (cov_until >= win_to and not is_open_ended) else "ongoing"
            if (
                existing.get("window_from") == wf_s
                and existing.get("window_to") == wt_s
                and existing.get("coord_source") == coord_source
                and existing.get("status") == desired_status
            ):
                return desired_status
            with db.write_tx(durability="normal", reason="env_weather_meta") as conn:
                if _season_is_open(conn, season_id):
                    conn.execute(
                        """
                        UPDATE season_weather_sync
                        SET status = ?, coord_source = ?, lon = ?, lat = ?,
                            window_from = ?, window_to = ?, last_error = NULL, updated_at = ?
                        WHERE season_id = ?
                        """,
                        (desired_status, coord_source, lon, lat, wf_s, wt_s, now, season_id),
                    )
            return desired_status

        fetched_rows: list[dict[str, Any]] = []
        last_ref: dict[str, Any] | None = None
        if head_range:
            head_series = weather.fetch_daily(lon, lat, head_range[0], head_range[1], allow_trailing_nulls=False)
            fetched_rows.extend(head_series["daily"])
            last_ref = head_series["reference"]
        if tail_range:
            tail_series = weather.fetch_daily(lon, lat, tail_range[0], tail_range[1], allow_trailing_nulls=True)
            fetched_rows.extend(tail_series["daily"])
            last_ref = tail_series["reference"]

        with db.write_tx(durability="normal", reason="env_weather_inc") as conn:
            if not _season_is_open(conn, season_id):
                return existing.get("status", "skipped") if existing else "skipped"
            if need_trim:
                conn.execute(
                    "DELETE FROM season_weather_daily WHERE season_id = ? AND (date < ? OR date > ?)",
                    (season_id, wf_s, wt_s),
                )
            _upsert_daily_rows(conn, season_id, fetched_rows)
            all_rows = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM season_weather_daily WHERE season_id = ? ORDER BY date ASC",
                    (season_id,),
                ).fetchall()
            ]
            cov_f = all_rows[0]["date"] if all_rows else None
            cov_u = all_rows[-1]["date"] if all_rows else None
            status = "complete" if (cov_u == wt_s and not is_open_ended) else "ongoing"
            _upsert_weather_sync_row(conn, {
                "season_id": season_id,
                "status": status,
                "coord_source": coord_source,
                "lon": lon,
                "lat": lat,
                "grid_lon": last_ref["grid_coordinates"].get("lon") if last_ref else existing.get("grid_lon"),
                "grid_lat": last_ref["grid_coordinates"].get("lat") if last_ref else existing.get("grid_lat"),
                "elevation_m": last_ref.get("elevation_m") if last_ref else existing.get("elevation_m"),
                "timezone": (last_ref.get("timezone") if last_ref else existing.get("timezone")) or "Asia/Shanghai",
                "window_from": wf_s,
                "window_to": wt_s,
                "covered_from": cov_f,
                "covered_until": cov_u,
                "provider": (last_ref.get("provider") if last_ref else existing.get("provider")) or "open_meteo_archive",
                "request_url": last_ref.get("request_url") if last_ref else existing.get("request_url"),
                "row_count": len(all_rows),
                "content_sha256": _weather_content_sha(all_rows),
                "last_attempt_at": now,
                "last_error": None,
                "updated_at": now,
            })
        return status
    except Exception as exc:
        err_msg = str(exc)[:500]
        with db.write_tx(durability="normal", reason="env_weather_failed") as conn:
            if not _season_is_open(conn, season_id):
                return existing.get("status", "skipped") if existing else "skipped"
            _upsert_weather_sync_row(conn, {
                "season_id": season_id,
                "status": "failed",
                "coord_source": coord_source,
                "lon": lon,
                "lat": lat,
                "grid_lon": existing.get("grid_lon") if existing else None,
                "grid_lat": existing.get("grid_lat") if existing else None,
                "elevation_m": existing.get("elevation_m") if existing else None,
                "timezone": existing.get("timezone", "Asia/Shanghai") if existing else "Asia/Shanghai",
                "window_from": wf_s,
                "window_to": wt_s,
                "covered_from": existing.get("covered_from") if existing else None,
                "covered_until": existing.get("covered_until") if existing else None,
                "provider": existing.get("provider", "open_meteo_archive") if existing else "open_meteo_archive",
                "request_url": existing.get("request_url") if existing else None,
                "row_count": int(existing.get("row_count") or 0) if existing else 0,
                "content_sha256": existing.get("content_sha256") if existing else None,
                "last_attempt_at": now,
                "last_error": err_msg,
                "updated_at": now,
            })
        return "failed"


def sync_season_now(
    db: AgriDatabase,
    season_id: str,
    *,
    force: bool = False,
    for_lock: bool = False,
    today: dt.date | None = None,
) -> dict[str, Any]:
    db_key = str(Path(db.db_path).resolve())
    lock = _season_lock(db_key, season_id)
    with lock:
        with db.read_tx() as conn:
            if conn is None:
                return {"season_id": season_id, "skipped": True, "reason": "db_uninitialized"}
            s_row = conn.execute("SELECT status FROM seasons WHERE id = ? AND status != 'voided'", (season_id,)).fetchone()
            if s_row is None:
                return {"season_id": season_id, "skipped": True, "reason": "season_not_found"}
            if s_row["status"] != "open":
                return {"season_id": season_id, "skipped": True, "reason": f"season_{s_row['status']}"}
            location = resolve_season_location(conn, season_id)
            window = resolve_season_weather_window(conn, season_id, today=today)
            w_row = conn.execute("SELECT * FROM season_weather_sync WHERE season_id = ?", (season_id,)).fetchone()
            s_sync_row = conn.execute("SELECT * FROM season_soil_sync WHERE season_id = ?", (season_id,)).fetchone()
            w_existing = dict(w_row) if w_row else None
            s_existing = dict(s_sync_row) if s_sync_row else None

        soil_status = _sync_soil(db, season_id, location, s_existing, force=force)
        weather_status = _sync_weather(db, season_id, location, window, w_existing, force=force)
        return {
            "season_id": season_id,
            "weather_status": weather_status,
            "soil_status": soil_status,
            "for_lock": for_lock,
        }


def _background_worker(base_dir: Path, db_key: str, season_id: str) -> None:
    key = (db_key, season_id)
    try:
        while True:
            with _REGISTRY_LOCK:
                canceled = db_key in _CANCELED_DBS
            if canceled or not (base_dir / "agri.sqlite3").is_file():
                return
            db = AgriDatabase(base_dir)
            try:
                sync_season_now(db, season_id)
            except Exception:
                pass
            finally:
                # Close only the worker's cached write connection without canceling db_key
                conn = db._cached_write_conn
                db._cached_write_conn = None
                db._cached_write_sig = None
                db._cached_write_busy = False
                if conn is not None:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
            with _REGISTRY_LOCK:
                if key in _PENDING_RESYNC and db_key not in _CANCELED_DBS:
                    _PENDING_RESYNC.discard(key)
                    continue
                _IN_FLIGHT.pop(key, None)
                return
    finally:
        with _REGISTRY_LOCK:
            _IN_FLIGHT.pop(key, None)
            _PENDING_RESYNC.discard(key)


def schedule(db: AgriDatabase, season_id: str) -> None:
    if not season_id:
        return
    mode = os.environ.get("JJKINGCODE_AGRI_ENV_SYNC", "auto").strip().lower()
    if mode == "off":
        return
    if mode == "sync":
        try:
            sync_season_now(db, season_id)
        except Exception:
            pass
        return

    db_key = str(Path(db.db_path).resolve())
    key = (db_key, season_id)
    base_dir = Path(db.base_dir)
    with _REGISTRY_LOCK:
        _CANCELED_DBS.discard(db_key)
        existing = _IN_FLIGHT.get(key)
        if existing is not None and not existing.done():
            _PENDING_RESYNC.add(key)
            return
        executor = _get_executor()
        _IN_FLIGHT[key] = executor.submit(_background_worker, base_dir, db_key, season_id)


def get_season_environment(
    conn: sqlite3.Connection | None,
    season_id: str,
    *,
    include_daily: bool = False,
    gdd_base_c: float = 10.0,
) -> dict[str, Any]:
    if conn is None:
        raise AgriStorageError("作季不存在", code="season_not_found", status=404)
    s_row = conn.execute(
        "SELECT id, plot_id, label, status, start_date, end_date FROM seasons WHERE id = ? AND status != 'voided'",
        (season_id,),
    ).fetchone()
    if s_row is None:
        raise AgriStorageError("作季不存在", code="season_not_found", status=404)

    w_row = conn.execute("SELECT * FROM season_weather_sync WHERE season_id = ?", (season_id,)).fetchone()
    if w_row is not None:
        w_sync = dict(w_row)
    else:
        win = resolve_season_weather_window(conn, season_id)
        loc = resolve_season_location(conn, season_id)
        w_sync = {
            "season_id": season_id,
            "status": "pending_window" if win is None else ("pending_location" if loc is None else "ongoing"),
            "coord_source": loc["coord_source"] if loc else None,
            "lon": loc["lon"] if loc else None,
            "lat": loc["lat"] if loc else None,
            "grid_lon": None,
            "grid_lat": None,
            "elevation_m": None,
            "timezone": "Asia/Shanghai",
            "window_from": win[0].isoformat() if win else None,
            "window_to": win[1].isoformat() if win else None,
            "covered_from": None,
            "covered_until": None,
            "provider": "open_meteo_archive",
            "request_url": None,
            "row_count": 0,
            "content_sha256": None,
            "last_attempt_at": None,
            "last_error": None,
            "updated_at": None,
        }

    agg = conn.execute(
        """
        SELECT
            COUNT(*) AS days_count,
            MIN(date) AS first_date,
            MAX(date) AS last_date,
            SUM(MAX(0.0, COALESCE(tmean_c, (tmax_c + tmin_c) / 2.0) - ?)) AS gdd_c_days,
            SUM(COALESCE(precip_mm, 0.0)) AS total_precip_mm,
            SUM(COALESCE(srad_mj, 0.0)) AS total_srad_mj,
            SUM(COALESCE(sunshine_hours, 0.0)) AS total_sunshine_hours,
            SUM(COALESCE(et0_mm, 0.0)) AS total_et0_mm,
            AVG(tmean_c) AS avg_tmean_c,
            MAX(tmax_c) AS max_tmax_c,
            MIN(tmin_c) AS min_tmin_c
        FROM season_weather_daily
        WHERE season_id = ?
        """,
        (float(gdd_base_c), season_id),
    ).fetchone()

    days_count = int(agg["days_count"] or 0) if agg else 0
    summary = {
        "days_count": days_count,
        "first_date": agg["first_date"] if agg else None,
        "last_date": agg["last_date"] if agg else None,
        "gdd_base_c": float(gdd_base_c),
        "gdd_c_days": round(float(agg["gdd_c_days"] or 0.0), 2) if days_count > 0 else 0.0,
        "total_precip_mm": round(float(agg["total_precip_mm"] or 0.0), 2) if days_count > 0 else 0.0,
        "total_srad_mj": round(float(agg["total_srad_mj"] or 0.0), 2) if days_count > 0 else 0.0,
        "total_sunshine_hours": round(float(agg["total_sunshine_hours"] or 0.0), 2) if days_count > 0 else 0.0,
        "total_et0_mm": round(float(agg["total_et0_mm"] or 0.0), 2) if days_count > 0 else 0.0,
        "avg_tmean_c": round(float(agg["avg_tmean_c"]), 2) if agg and agg["avg_tmean_c"] is not None else None,
        "max_tmax_c": float(agg["max_tmax_c"]) if agg and agg["max_tmax_c"] is not None else None,
        "min_tmin_c": float(agg["min_tmin_c"]) if agg and agg["min_tmin_c"] is not None else None,
    }

    weather_block: dict[str, Any] = {"sync": w_sync, "summary": summary}
    if include_daily:
        d_rows = conn.execute(
            "SELECT * FROM season_weather_daily WHERE season_id = ? ORDER BY date ASC",
            (season_id,),
        ).fetchall()
        weather_block["daily"] = [dict(r) for r in d_rows]

    s_row_sync = conn.execute("SELECT * FROM season_soil_sync WHERE season_id = ?", (season_id,)).fetchone()
    if s_row_sync is not None:
        s_sync = dict(s_row_sync)
    else:
        loc = resolve_season_location(conn, season_id)
        s_sync = {
            "season_id": season_id,
            "status": "pending_location",
            "coord_source": loc["coord_source"] if loc else None,
            "lon": loc["lon"] if loc else None,
            "lat": loc["lat"] if loc else None,
            "sample_lon": None,
            "sample_lat": None,
            "offset_json": None,
            "provider": "soilgrids_v2",
            "request_url": None,
            "layer_count": 0,
            "content_sha256": None,
            "last_attempt_at": None,
            "last_error": None,
            "updated_at": None,
        }

    layers = [
        dict(r) for r in conn.execute(
            "SELECT * FROM season_soil_layers WHERE season_id = ? ORDER BY depth_top_cm ASC",
            (season_id,),
        ).fetchall()
    ]

    return {
        "season_id": season_id,
        "plot_id": s_row["plot_id"],
        "season_label": s_row["label"],
        "season_status": s_row["status"],
        "start_date": s_row["start_date"],
        "end_date": s_row["end_date"],
        "weather": weather_block,
        "soil": {"sync": s_sync, "layers": layers},
    }
