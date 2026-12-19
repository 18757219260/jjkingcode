"""Three-track heterogeneous external GIS file interchange (GPKG, GeoJSON, GeoParquet 1.1)."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time
from typing import Any
import uuid

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyogrio
import shapely

from .db import AgriDatabase, AgriStorageError, canonical_json, sha256_file, utc_now_iso
from .spatial_store import SpatialStore


def export_parcels_package(
    *,
    db: AgriDatabase,
    output_dir: str | Path,
    plot_id: str,
    season_id: str | None = None,
    export_mode: str = "editable_checkout",
    fmt: str = "gpkg",
    status_filter: list[str] | None = None,
    lock_no: int | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """
    Controlled spatial exporter supporting 3 strict tracks:
      1. editable_checkout  (GPKG / GeoJSON with checkout_token & non-unique parcel_uid)
      2. readonly_thematic  (GPKG / GeoJSON with meta_season_summary & _jjk_ro=1 anti-reimport sentinel)
      3. archive_geoparquet (Locked season immutable GeoParquet 1.1 + events Parquet + manifest.sha256)
    """
    fmt_clean = str(fmt or "").strip().lower()
    if fmt_clean in ("shp", "shapefile"):
        raise AgriStorageError(
            "官方空间导出禁用 Shapefile（避免 DBF 10 字符字段截断与编码丢失）；请使用 gpkg、geojson 或 geoparquet",
            code="shapefile_export_forbidden",
            status=400,
        )

    if export_mode not in ("editable_checkout", "readonly_thematic", "archive_geoparquet"):
        raise AgriStorageError(f"不支持的导出轨道模式：{export_mode}", code="invalid_export_mode", status=400)

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    db.ensure_initialized()
    spatial = SpatialStore(db)

    if export_mode == "archive_geoparquet":
        if not season_id:
            raise AgriStorageError("科研归档导出（archive_geoparquet）必须指定已封存的 season_id", code="season_required", status=400)
        return _export_locked_season_archive(
            db=db,
            out_root=out_root,
            plot_id=plot_id,
            season_id=season_id,
            lock_no=lock_no,
            session_id=session_id,
        )

    if fmt_clean not in ("gpkg", "geojson"):
        raise AgriStorageError(f"{export_mode} 模式仅支持 gpkg 或 geojson 格式，收到：{fmt}", code="invalid_export_format", status=400)

    with db.read_tx() as conn:
        if conn is None:
            raise AgriStorageError("数据库尚未初始化", code="plot_not_found", status=404)
        plot_row = conn.execute("SELECT * FROM plots WHERE id = ? AND status != 'voided'", (plot_id,)).fetchone()
        if plot_row is None:
            raise AgriStorageError("目标农场不存在", code="plot_not_found", status=404)
        season_row = None
        if season_id:
            season_row = conn.execute("SELECT * FROM seasons WHERE id = ? AND plot_id = ? AND status != 'voided'", (season_id, plot_id)).fetchone()
            if season_row is None:
                raise AgriStorageError("目标作季不存在或不属于该农场", code="season_not_found", status=404)

    queried = spatial.query_parcels(
        plot_id=plot_id,
        season_id=season_id,
        role_filter=status_filter,
        include_retired=False,
        include_geometry=True,
        limit=5000,
        offset=0,
    )
    items = queried["items"]
    if not items:
        raise AgriStorageError("当前筛选范围内没有可导出的田块几何", code="empty_export_set", status=404)

    now = utc_now_iso()
    now_ts = time.time()
    safe_plot = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in plot_row["name"])[:32] or plot_id[:8]

    if export_mode == "editable_checkout":
        checkout_token = f"chk_{uuid.uuid4().hex}"
        batch_id = f"ssync_{uuid.uuid4().hex}"
        scope_map = {it["parcel_uid"]: int(it["version_no"]) for it in items}
        file_path = out_root / f"{safe_plot}_editable_{checkout_token[:12]}.{fmt_clean}"

        if fmt_clean == "geojson":
            features = []
            for it in items:
                features.append({
                    "type": "Feature",
                    "id": it["parcel_uid"],
                    "properties": {
                        "parcel_uid": it["parcel_uid"],
                        "version_no": int(it["version_no"]),
                        "plot_id": plot_id,
                        "name": it["name"],
                        "parcel_code": it["parcel_code"],
                        "pool_status": it["membership_role"],
                        "coord_source_grade": it["coord_source_grade"],
                        "geom_area_mu": it["geom_area_mu"],
                        "checkout_token": checkout_token,
                    },
                    "geometry": it["geometry"],
                })
            doc = {
                "type": "FeatureCollection",
                "collection_meta": {
                    "export_mode": "editable_checkout",
                    "checkout_token": checkout_token,
                    "plot_id": plot_id,
                    "plot_name": plot_row["name"],
                    "season_id": season_id,
                    "exported_at": now,
                    "parcel_count": len(features),
                },
                "features": features,
            }
            file_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        else:  # gpkg
            rows = []
            geoms = []
            for it in items:
                geoms.append(shapely.geometry.shape(it["geometry"]))
                rows.append({
                    "parcel_uid": it["parcel_uid"],
                    "version_no": int(it["version_no"]),
                    "plot_id": plot_id,
                    "name": it["name"],
                    "parcel_code": it["parcel_code"] or "",
                    "pool_status": it["membership_role"],
                    "coord_source_grade": it["coord_source_grade"],
                    "geom_area_mu": float(it["geom_area_mu"]),
                    "checkout_token": checkout_token,
                })
            gdf = gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")
            pyogrio.write_dataframe(gdf, file_path, layer="parcels_editable", driver="GPKG")

        file_sha = sha256_file(file_path)
        with db.write_tx(durability="normal", reason="export_editable") as conn:
            conn.execute(
                """
                INSERT INTO spatial_sync_batches(
                    batch_id, commit_id, session_id, direction, plot_id, season_id,
                    sync_mode, checkout_token, checkout_scope_json, source_file_sha256,
                    diff_summary_json, status, created_at, created_ts
                ) VALUES (?, NULL, ?, 'export_editable', ?, ?, 'upsert_only', ?, ?, ?, ?, 'checked_out', ?, ?)
                """,
                (
                    batch_id,
                    session_id,
                    plot_id,
                    season_id,
                    checkout_token,
                    canonical_json({"parcel_versions": scope_map, "status_filter": status_filter}),
                    file_sha,
                    canonical_json({"exported_count": len(items), "format": fmt_clean}),
                    now,
                    now_ts,
                ),
            )

        return {
            "export_mode": "editable_checkout",
            "format": fmt_clean,
            "file_path": str(file_path),
            "output_path": str(file_path),
            "file_sha256": file_sha,
            "checkout_token": checkout_token,
            "batch_id": batch_id,
            "parcel_count": len(items),
        }

    # Track 2: readonly_thematic (strict _jjk_ro=1 sentinel + separated summary table)
    recon = spatial.get_season_reconciliation(season_id, include_exact_union=True) if season_id else {
        "plot_id": plot_id,
        "plot_name": plot_row["name"],
        "ledger_area_mu": plot_row["default_ledger_area_mu"],
        "confirmed_geom_area_mu": 0.0,
        "candidate_pool_area_mu": round(sum(float(it["geom_area_mu"]) for it in items if it["qa_flag"] == "ok"), 4),
    }
    tag_id = uuid.uuid4().hex[:10]
    file_path = out_root / f"{safe_plot}_thematic_readonly_{tag_id}.{fmt_clean}"

    if fmt_clean == "geojson":
        features = []
        for it in items:
            features.append({
                "type": "Feature",
                "id": it["parcel_uid"],
                "properties": {
                    "_jjk_ro": 1,
                    "export_mode": "readonly_thematic",
                    "parcel_uid": it["parcel_uid"],
                    "name": it["name"],
                    "layer_role": "parcels_confirmed" if it["membership_role"] == "confirmed" else "parcels_candidate_pool",
                    "membership_role": it["membership_role"],
                    "qa_flag": it["qa_flag"],
                    "coord_source_grade": it["coord_source_grade"],
                    "geom_area_mu": it["geom_area_mu"],
                },
                "geometry": it["geometry"],
            })
        doc = {
            "type": "FeatureCollection",
            "collection_meta": {
                "export_mode": "readonly_thematic",
                "_jjk_ro": 1,
                "warning": "只读专题制图文件，禁止回导覆盖生产数据库",
                "season_summary": recon,
                "exported_at": now,
            },
            "features": features,
        }
        file_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    else:  # gpkg with separated layers + non-spatial meta_season_summary
        confirmed_items = [it for it in items if it["membership_role"] == "confirmed"]
        candidate_items = [it for it in items if it["membership_role"] != "confirmed"]

        def _write_ro_layer(subset: list[dict], layer_name: str, append: bool) -> None:
            if not subset:
                return
            geoms = [shapely.geometry.shape(it["geometry"]) for it in subset]
            rows = [{
                "_jjk_ro": 1,
                "export_mode": "readonly_thematic",
                "parcel_uid": it["parcel_uid"],
                "name": it["name"],
                "membership_role": it["membership_role"],
                "qa_flag": it["qa_flag"],
                "coord_source_grade": it["coord_source_grade"],
                "geom_area_mu": float(it["geom_area_mu"]),
            } for it in subset]
            gdf = gpd.GeoDataFrame(rows, geometry=geoms, crs="EPSG:4326")
            pyogrio.write_dataframe(gdf, file_path, layer=layer_name, driver="GPKG", append=append)

        wrote_first = False
        if confirmed_items:
            _write_ro_layer(confirmed_items, "parcels_confirmed", append=False)
            wrote_first = True
        if candidate_items:
            _write_ro_layer(candidate_items, "parcels_candidate_pool", append=wrote_first)

        # Write OGC non-spatial summary table meta_season_summary
        gcon = sqlite3.connect(str(file_path))
        try:
            gcon.execute(
                """
                CREATE TABLE IF NOT EXISTS meta_season_summary (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    export_mode TEXT NOT NULL,
                    _jjk_ro INTEGER NOT NULL,
                    plot_id TEXT NOT NULL,
                    plot_name TEXT NOT NULL,
                    season_id TEXT,
                    ledger_area_mu REAL,
                    confirmed_geom_area_mu REAL,
                    candidate_pool_area_mu REAL,
                    summary_json TEXT NOT NULL,
                    exported_at TEXT NOT NULL
                )
                """
            )
            gcon.execute(
                """
                INSERT INTO meta_season_summary(
                    id, export_mode, _jjk_ro, plot_id, plot_name, season_id,
                    ledger_area_mu, confirmed_geom_area_mu, candidate_pool_area_mu, summary_json, exported_at
                ) VALUES (1, 'readonly_thematic', 1, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plot_id,
                    plot_row["name"],
                    season_id,
                    recon.get("ledger_area_mu"),
                    recon.get("confirmed_geom_area_mu"),
                    recon.get("candidate_pool_area_mu"),
                    canonical_json(recon),
                    now,
                ),
            )
            if gcon.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gpkg_contents'").fetchone():
                gcon.execute(
                    """
                    INSERT OR IGNORE INTO gpkg_contents(table_name, data_type, identifier, description, last_change)
                    VALUES ('meta_season_summary', 'attributes', 'meta_season_summary', 'Readonly season summary', ?)
                    """,
                    (now,),
                )
            gcon.commit()
        finally:
            gcon.close()

    file_sha = sha256_file(file_path)
    batch_id = f"ssync_{uuid.uuid4().hex}"
    with db.write_tx(durability="normal", reason="export_readonly") as conn:
        conn.execute(
            """
            INSERT INTO spatial_sync_batches(
                batch_id, commit_id, session_id, direction, plot_id, season_id,
                sync_mode, source_file_sha256, diff_summary_json, status, created_at, created_ts
            ) VALUES (?, NULL, ?, 'export_readonly', ?, ?, 'upsert_only', ?, ?, 'committed', ?, ?)
            """,
            (
                batch_id, session_id, plot_id, season_id, file_sha,
                canonical_json({"exported_count": len(items), "format": fmt_clean}),
                now, now_ts,
            ),
        )

    return {
        "export_mode": "readonly_thematic",
        "format": fmt_clean,
        "file_path": str(file_path),
        "output_path": str(file_path),
        "file_sha256": file_sha,
        "batch_id": batch_id,
        "parcel_count": len(items),
    }


def _export_locked_season_archive(
    *,
    db: AgriDatabase,
    out_root: Path,
    plot_id: str,
    season_id: str,
    lock_no: int | None,
    session_id: str | None,
) -> dict[str, Any]:
    with db.read_tx() as conn:
        if conn is None:
            raise AgriStorageError("作季不存在", code="season_not_found", status=404)
        s_row = conn.execute("SELECT * FROM seasons WHERE id = ? AND plot_id = ? AND status != 'voided'", (season_id, plot_id)).fetchone()
        if s_row is None:
            raise AgriStorageError("作季不存在或不属于该农场", code="season_not_found", status=404)

        if lock_no is not None:
            snap_row = conn.execute(
                "SELECT * FROM season_lock_snapshots WHERE season_id = ? AND lock_no = ?",
                (season_id, int(lock_no)),
            ).fetchone()
        else:
            if s_row["status"] != "locked" or not s_row["active_lock_id"]:
                raise AgriStorageError(
                    "科研归档导出要求作季处于已封存（locked）状态，或显式指定历史封存版本号 lock_no",
                    code="season_not_locked",
                    status=409,
                )
            snap_row = conn.execute(
                "SELECT * FROM season_lock_snapshots WHERE lock_id = ?",
                (s_row["active_lock_id"],),
            ).fetchone()

        if snap_row is None:
            raise AgriStorageError("未找到对应的作季封存快照", code="lock_snapshot_not_found", status=404)

        snap_doc = json.loads(snap_row["snapshot_json"])
        target_lock_no = int(snap_row["lock_no"])
        archive_dir = out_root / f"season_archive_{season_id}_v{target_lock_no}"
        if archive_dir.exists() and any(archive_dir.iterdir()):
            raise AgriStorageError(
                f"封存归档目录已存在（封存版本 v{target_lock_no} 严禁覆盖）：{archive_dir}",
                code="archive_immutable_exists",
                status=409,
            )

        bindings = snap_doc.get("frozen_parcel_bindings") or []
        vids = [b["parcel_version_id"] for b in bindings]
        pv_by_vid: dict[str, dict[str, Any]] = {}
        p_names: dict[str, str] = {}
        if vids:
            ph = ",".join("?" for _ in vids)
            for pvr in conn.execute(f"SELECT * FROM parcel_versions WHERE version_id IN ({ph})", vids):
                pv_by_vid[pvr["version_id"]] = dict(pvr)
            uids = list({b["parcel_uid"] for b in bindings})
            uph = ",".join("?" for _ in uids)
            for pr in conn.execute(f"SELECT parcel_uid, name, parcel_code FROM parcels WHERE parcel_uid IN ({uph})", uids):
                p_names[pr["parcel_uid"]] = pr["name"]

    archive_dir.mkdir(parents=True, exist_ok=True)
    parcels_parquet_path = archive_dir / "parcels.geoparquet"
    events_parquet_path = archive_dir / "agri_events.parquet"
    weather_parquet_path = archive_dir / "weather_daily.parquet"
    soil_parquet_path = archive_dir / "soil_layers.parquet"
    snapshot_json_path = archive_dir / "season_snapshot.json"
    manifest_path = archive_dir / "manifest.sha256"

    # 1. GeoParquet 1.1 frozen parcels
    geoms = []
    p_records = []
    for b in bindings:
        pvr = pv_by_vid.get(b["parcel_version_id"])
        if not pvr:
            continue
        geoms.append(shapely.from_wkb(bytes(pvr["geom_wkb"])))
        p_records.append({
            "season_id": season_id,
            "lock_no": target_lock_no,
            "parcel_uid": b["parcel_uid"],
            "name": p_names.get(b["parcel_uid"], b["parcel_uid"]),
            "parcel_version_id": b["parcel_version_id"],
            "version_no": int(pvr["version_no"]),
            "membership_role": b["membership_role"],
            "snapshot_area_mu": float(b["snapshot_area_mu"]),
            "geom_area_m2": float(pvr["geom_area_m2"]),
            "geom_sha256": pvr["geom_sha256"],
            "coord_source_grade": pvr["coord_source_grade"],
            "qa_flag": pvr["qa_flag"],
        })

    if p_records:
        gdf = gpd.GeoDataFrame(p_records, geometry=geoms, crs="EPSG:4326")
    else:
        gdf = gpd.GeoDataFrame(
            columns=[
                "season_id", "lock_no", "parcel_uid", "name", "parcel_version_id",
                "version_no", "membership_role", "snapshot_area_mu", "geom_area_m2",
                "geom_sha256", "coord_source_grade", "qa_flag", "geometry",
            ],
            geometry="geometry",
            crs="EPSG:4326",
        )
    gdf.to_parquet(parcels_parquet_path, index=False, schema_version="1.1.0")

    # 2. Normalized agronomic events Parquet
    calc_metrics = (snap_doc.get("calculated") or {}).get("event_metrics") or {}
    ev_rows = []
    for ev in snap_doc.get("events") or []:
        eid = ev.get("event_id")
        em = calc_metrics.get(eid) or {}
        ev_rows.append({
            "season_id": season_id,
            "lock_no": target_lock_no,
            "event_id": str(eid or ""),
            "category": str(ev.get("category") or ""),
            "date": ev.get("date"),
            "date_raw": ev.get("date_raw"),
            "parcel_scope": str(ev.get("parcel_scope") or "unknown"),
            "covered_area_mu": em.get("covered_area_mu"),
            "target_area_mu": em.get("target_area_mu"),
            "total_value": em.get("total_value"),
            "total_unit": em.get("total_unit"),
            "rate_per_covered_mu": em.get("rate_per_covered_mu"),
            "rate_per_target_mu": em.get("rate_per_target_mu"),
            "rate_unit": em.get("rate_unit"),
            "payload_json": canonical_json(ev),
        })
    ev_df = pd.DataFrame(ev_rows) if ev_rows else pd.DataFrame(
        columns=[
            "season_id", "lock_no", "event_id", "category", "date", "date_raw",
            "parcel_scope", "covered_area_mu", "target_area_mu", "total_value",
            "total_unit", "rate_per_covered_mu", "rate_per_target_mu", "rate_unit", "payload_json",
        ]
    )
    pq.write_table(pa.Table.from_pandas(ev_df, preserve_index=False), events_parquet_path)

    # 2b. Season weather daily Parquet & 5-layer soil profile Parquet (model-agnostic SI)
    env_doc = snap_doc.get("environment") or {}
    w_cols = [
        "season_id", "lock_no", "date", "tmax_c", "tmin_c", "tmean_c",
        "precip_mm", "srad_mj", "sunshine_hours", "wind_10m_ms", "wind_10m_max_ms",
        "rh_mean_pct", "dew_point_c", "vap_hpa", "et0_mm", "kind", "extra_json",
    ]
    w_rows = [
        {
            "season_id": season_id,
            "lock_no": target_lock_no,
            "date": row.get("date"),
            "tmax_c": row.get("tmax_c"),
            "tmin_c": row.get("tmin_c"),
            "tmean_c": row.get("tmean_c"),
            "precip_mm": row.get("precip_mm"),
            "srad_mj": row.get("srad_mj"),
            "sunshine_hours": row.get("sunshine_hours"),
            "wind_10m_ms": row.get("wind_10m_ms"),
            "wind_10m_max_ms": row.get("wind_10m_max_ms"),
            "rh_mean_pct": row.get("rh_mean_pct"),
            "dew_point_c": row.get("dew_point_c"),
            "vap_hpa": row.get("vap_hpa"),
            "et0_mm": row.get("et0_mm"),
            "kind": row.get("kind"),
            "extra_json": row.get("extra_json"),
        }
        for row in (env_doc.get("weather_daily") or [])
    ]
    w_df = pd.DataFrame(w_rows, columns=w_cols) if w_rows else pd.DataFrame(columns=w_cols)
    pq.write_table(pa.Table.from_pandas(w_df, preserve_index=False), weather_parquet_path)

    s_cols = [
        "season_id", "lock_no", "depth_top_cm", "depth_bottom_cm", "depth_label",
        "texture_cn", "sand_pct", "silt_pct", "clay_pct", "bd_g_cm3",
        "soc_g_kg", "om_g_kg", "ph", "total_n_g_kg", "cec_cmol_kg",
        "wv0010_m3_m3", "wv0033_m3_m3", "wv1500_m3_m3", "raw_json",
    ]
    s_rows = [
        {
            "season_id": season_id,
            "lock_no": target_lock_no,
            "depth_top_cm": row.get("depth_top_cm"),
            "depth_bottom_cm": row.get("depth_bottom_cm"),
            "depth_label": row.get("depth_label"),
            "texture_cn": row.get("texture_cn"),
            "sand_pct": row.get("sand_pct"),
            "silt_pct": row.get("silt_pct"),
            "clay_pct": row.get("clay_pct"),
            "bd_g_cm3": row.get("bd_g_cm3"),
            "soc_g_kg": row.get("soc_g_kg"),
            "om_g_kg": row.get("om_g_kg"),
            "ph": row.get("ph"),
            "total_n_g_kg": row.get("total_n_g_kg"),
            "cec_cmol_kg": row.get("cec_cmol_kg"),
            "wv0010_m3_m3": row.get("wv0010_m3_m3"),
            "wv0033_m3_m3": row.get("wv0033_m3_m3"),
            "wv1500_m3_m3": row.get("wv1500_m3_m3"),
            "raw_json": row.get("raw_json"),
        }
        for row in (env_doc.get("soil_layers") or [])
    ]
    s_df = pd.DataFrame(s_rows, columns=s_cols) if s_rows else pd.DataFrame(columns=s_cols)
    pq.write_table(pa.Table.from_pandas(s_df, preserve_index=False), soil_parquet_path)

    # 3. Complete self-contained snapshot JSON
    snapshot_json_path.write_text(json.dumps(snap_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    # 4. Deterministic manifest.sha256
    files_hashes = {}
    manifest_lines = []
    for f in (parcels_parquet_path, events_parquet_path, weather_parquet_path, soil_parquet_path, snapshot_json_path):
        h = sha256_file(f)
        files_hashes[f.name] = h
        manifest_lines.append(f"{h}  {f.name}")
    manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
    manifest_sha = sha256_file(manifest_path)

    now = utc_now_iso()
    now_ts = time.time()
    batch_id = f"ssync_{uuid.uuid4().hex}"
    with db.write_tx(durability="normal", reason="export_archive") as conn:
        conn.execute(
            """
            INSERT INTO spatial_sync_batches(
                batch_id, commit_id, session_id, direction, plot_id, season_id,
                sync_mode, source_file_sha256, diff_summary_json, status, created_at, created_ts
            ) VALUES (?, NULL, ?, 'export_archive', ?, ?, 'upsert_only', ?, ?, 'committed', ?, ?)
            """,
            (
                batch_id, session_id, plot_id, season_id, manifest_sha,
                canonical_json({"lock_no": target_lock_no, "files": files_hashes}),
                now, now_ts,
            ),
        )

    return {
        "export_mode": "archive_geoparquet",
        "format": "geoparquet",
        "archive_dir": str(archive_dir),
        "output_path": str(archive_dir),
        "lock_no": target_lock_no,
        "boundary_digest": snap_row["boundary_digest"],
        "sources_digest": snap_row["sources_digest"],
        "files": {
            "parcels_geoparquet": str(parcels_parquet_path),
            "agri_events_parquet": str(events_parquet_path),
            "weather_daily_parquet": str(weather_parquet_path),
            "soil_layers_parquet": str(soil_parquet_path),
            "season_snapshot_json": str(snapshot_json_path),
            "manifest_sha256": str(manifest_path),
        },
        "file_hashes": files_hashes,
        "manifest_hash": manifest_sha,
    }
