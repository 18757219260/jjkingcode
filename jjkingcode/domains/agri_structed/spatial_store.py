"""Immutable parcel versioning, R-Tree spatial queries, season bindings, and atomic spatial commits."""
from __future__ import annotations

import base64
import json
import time
from typing import Any
import uuid

import numpy as np
import shapely
from shapely.geometry import Polygon

from .db import (
    AgriDatabase,
    AgriStorageError,
    canonical_json,
    compute_effective_season_area,
    sha256_file,
    sha256_hex,
    utc_now_iso,
)
from .geometry_engine import (
    CONFIRMED_OVERLAP_BLOCK_M2,
    CleanedParcelGeometry,
    GeometryEngineError,
    apply_gcj02_vertex_delta,
    check_datum_shift_sentinel,
    clean_parcel_geometry,
    clip_polygon_against_neighbors,
    compute_deduplicated_union_area_m2,
    compute_geodesic_area_perimeter,
    compute_metric_hausdorff_m,
    detect_pairwise_overlaps,
    gcj02_to_wgs84,
    m2_to_mu,
    merge_adjacent_polygons,
    read_and_clean_vector_file,
    split_polygon_by_line,
)

# Short DBF 10-char field aliases accepted when importing legacy Shapefiles
_SHP_FIELD_ALIASES = {
    "p_uid": "parcel_uid",
    "parcel_id": "parcel_uid",
    "ver_no": "version_no",
    "p_role": "membership_role",
    "p_name": "name",
    "p_code": "parcel_code",
    "crd_grade": "coord_source_grade",
    "chk_token": "checkout_token",
}


def _normalize_incoming_props(props: dict[str, Any]) -> dict[str, Any]:
    out = dict(props)
    for short_key, full_key in _SHP_FIELD_ALIASES.items():
        if short_key in out and full_key not in out and out[short_key] is not None:
            out[full_key] = out[short_key]
    return out


def check_readonly_anti_reimport(collection_meta: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """Hard-reject Track-2 readonly thematic exports even after GIS/SHP truncation."""
    if collection_meta.get("export_mode") == "readonly_thematic":
        raise AgriStorageError(
            "检测到只读专题导出文件（export_mode='readonly_thematic'），严禁回导覆盖生产库！请使用可编辑工作包导出。",
            code="readonly_reimport_forbidden",
            status=400,
        )
    nested_meta = collection_meta.get("collection_meta")
    if isinstance(nested_meta, dict) and nested_meta.get("export_mode") == "readonly_thematic":
        raise AgriStorageError(
            "检测到只读专题 GeoJSON（collection_meta.export_mode='readonly_thematic'），严禁回导生产库！",
            code="readonly_reimport_forbidden",
            status=400,
        )
    if collection_meta.get("has_meta_season_summary"):
        raise AgriStorageError(
            "检测到只读专题汇总表 meta_season_summary，严禁回导生产库！",
            code="readonly_reimport_forbidden",
            status=400,
        )
    for entry in items:
        raw_props = entry.get("raw_properties") or entry.get("properties") or {}
        for k, v in raw_props.items():
            kl = str(k).lower()
            if kl == "_jjk_ro" and str(v).strip() in ("1", "true", "yes"):
                raise AgriStorageError(
                    "检测到只读哨兵字段 _jjk_ro=1，该文件为专题出图只读件，严禁反灌生产库！",
                    code="readonly_reimport_forbidden",
                    status=400,
                )
            if kl == "export_mode" and str(v).strip() == "readonly_thematic":
                raise AgriStorageError(
                    "检测到要素级 export_mode='readonly_thematic'，严禁反灌生产库！",
                    code="readonly_reimport_forbidden",
                    status=400,
                )
            if kl.startswith("ro_"):
                raise AgriStorageError(
                    f"检测到只读汇总广播字段 {k!r}（ro_* 前缀），严禁反灌生产库！",
                    code="readonly_reimport_forbidden",
                    status=400,
                )


def _pick_parcel_name(props: dict[str, Any], fallback_idx: int) -> str:
    for key in ("name", "parcel_name", "dkmc", "mc", "label", "plot_label", "parcel_code", "dkbh"):
        val = props.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()[:120]
    return f"田块-{fallback_idx:03d}"


class SpatialStore:
    """Native SQLite R-Tree & immutable geometry version operations."""

    def __init__(self, db: AgriDatabase | None = None):
        self.db = db or AgriDatabase()

    # ------------------------------------------------------------------
    # Read / Inspection / R-Tree Viewport Queries
    # ------------------------------------------------------------------

    def inspect_source(
        self,
        source_path: str | None = None,
        *,
        raw_features: list[dict[str, Any]] | None = None,
        source_name: str = "inline_features",
        layer: str | None = None,
        declared_crs: str | None = None,
        filter_expr: dict[str, Any] | None = None,
        plot_id: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        if source_path is not None:
            parsed = read_and_clean_vector_file(
                source_path,
                layer=layer,
                declared_crs=declared_crs,
                filter_expr=filter_expr,
            )
        elif raw_features is not None:
            parsed = self._clean_inline_features(raw_features, source_name=source_name)
        else:
            raise AgriStorageError("必须提供 source_path 或 raw_features", code="missing_source")
        items = parsed["items"]
        geoms = [it["cleaned"].geom for it in items]
        labels = [
            str(_normalize_incoming_props(it["properties"]).get("parcel_uid") or it["source_fid"])
            for it in items
        ]

        overlaps = detect_pairwise_overlaps(geoms, labels)
        if geoms:
            inc_union = shapely.unary_union(np.array(geoms, dtype=object))
            union_m2, _ = compute_geodesic_area_perimeter(inc_union)
            precomputed_inc = (inc_union, union_m2)
        else:
            union_m2 = 0.0
            precomputed_inc = None

        ref_geoms = self._load_active_plot_polygons(plot_id) if plot_id else None
        datum_warnings = check_datum_shift_sentinel(
            geoms,
            ref_geoms,
            coord_source_declared=bool(declared_crs),
            precomputed_incoming_union=precomputed_inc,
        )

        readonly_blocked = False
        readonly_reason = None
        try:
            check_readonly_anti_reimport(parsed["collection_meta"], items)
        except AgriStorageError as exc:
            readonly_blocked = True
            readonly_reason = str(exc)

        raw_sum_m2 = sum(it["cleaned"].area_m2 for it in items)
        quarantined = [it for it in items if it["cleaned"].qa_flag == "sliver_quarantined"]
        eligible = [it for it in items if it["cleaned"].qa_flag == "ok"]
        small_warn_cnt = sum(
            1 for it in eligible
            if any(w["code"] == "small_parcel_warning" for w in it["cleaned"].warnings)
        )
        dup_vertices_total = sum(it["cleaned"].duplicate_vertices_removed for it in items)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "source_name": parsed["source_name"],
            "layer_name": parsed["layer_name"],
            "source_crs": parsed["source_crs"],
            "reprojected_to_wgs84": parsed["reprojected"],
            "total_valid_features": len(items),
            "rejected_features_count": len(parsed["errors"]),
            "rejected_errors": parsed["errors"][:50],
            "duplicate_vertices_cleaned": dup_vertices_total,
            "sliver_quarantined_count": len(quarantined),
            "sliver_areas_m2": [round(it["cleaned"].area_m2, 4) for it in quarantined],
            "small_parcel_warning_count": small_warn_cnt,
            "eligible_candidate_count": len(eligible),
            "area_summary": {
                "raw_sum_m2": round(raw_sum_m2, 4),
                "raw_sum_mu": round(m2_to_mu(raw_sum_m2), 4),
                "deduplicated_union_m2": round(union_m2, 4),
                "deduplicated_union_mu": round(m2_to_mu(union_m2), 4),
                "eligible_candidate_mu": round(m2_to_mu(sum(it["cleaned"].area_m2 for it in eligible)), 4),
                "quarantined_sliver_mu": round(m2_to_mu(sum(it["cleaned"].area_m2 for it in quarantined)), 6),
            },
            "overlaps": overlaps,
            "datum_warnings": datum_warnings,
            "readonly_blocked": readonly_blocked,
            "readonly_reason": readonly_reason,
            "elapsed_ms": elapsed_ms,
        }

    def _load_active_plot_polygons(self, plot_id: str | None) -> list[Polygon]:
        if not plot_id:
            return []
        with self.db.read_tx() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                """
                SELECT pv.geom_wkb
                FROM parcels p
                JOIN parcel_versions pv ON pv.version_id = p.current_version_id
                WHERE p.plot_id = ? AND p.lifecycle_status = 'active' AND pv.qa_flag = 'ok'
                """,
                (plot_id,),
            ).fetchall()
            if not rows:
                return []
            wkbs = np.array([bytes(r["geom_wkb"]) for r in rows], dtype=object)
            return list(shapely.from_wkb(wkbs))

    def query_parcels(
        self,
        *,
        plot_id: str | None = None,
        season_id: str | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        role_filter: list[str] | None = None,
        include_retired: bool = False,
        include_geometry: bool = False,
        limit: int = 500,
        offset: int = 0,
    ) -> dict[str, Any]:
        """R-Tree accelerated paginated parcel query."""
        limit = min(max(int(limit), 1), 5000)
        offset = max(int(offset), 0)
        with self.db.read_tx() as conn:
            if conn is None:
                return {"total": 0, "items": [], "limit": limit, "offset": offset}

            params: list[Any] = []
            joins = [
                "FROM parcels p",
                "JOIN plots pl ON pl.id = p.plot_id",
            ]
            where = ["pl.status != 'voided'"] if include_retired else ["pl.status NOT IN ('voided', 'archived')"]

            if season_id:
                joins.append(
                    "LEFT JOIN season_parcels sp ON sp.parcel_uid = p.parcel_uid "
                    "AND sp.season_id = ? AND sp.superseded_at IS NULL"
                )
                params.append(season_id)
                joins.append(
                    "JOIN parcel_versions pv ON pv.version_id = COALESCE(sp.parcel_version_id, p.current_version_id)"
                )
            else:
                joins.append("JOIN parcel_versions pv ON pv.version_id = p.current_version_id")

            if bbox is not None:
                min_x, min_y, max_x, max_y = bbox
                joins.append("JOIN rtree_parcel_versions rt ON rt.id = pv.rtree_id")
                where.append("rt.max_x >= ? AND rt.min_x <= ? AND rt.max_y >= ? AND rt.min_y <= ?")
                params.extend([float(min_x), float(max_x), float(min_y), float(max_y)])

            if plot_id:
                where.append("p.plot_id = ?")
                params.append(plot_id)

            if not include_retired:
                where.append("p.lifecycle_status = 'active'")

            role_expr = (
                "CASE WHEN pv.qa_flag = 'sliver_quarantined' THEN 'sliver_quarantined' "
                + ("ELSE COALESCE(sp.membership_role, p.default_role) END" if season_id else "ELSE p.default_role END")
            )
            if role_filter:
                placeholders = ",".join("?" for _ in role_filter)
                where.append(f"({role_expr}) IN ({placeholders})")
                params.extend(role_filter)

            where_sql = " WHERE " + " AND ".join(where)
            join_sql = " ".join(joins)

            total = int(conn.execute(f"SELECT COUNT(*) {join_sql} {where_sql}", params).fetchone()[0])
            select_cols = f"""
                p.parcel_uid, p.plot_id, pl.name AS plot_name, p.parcel_code, p.name,
                p.current_version_id, p.base_survey_version_id, p.revision_no,
                p.default_role, p.lifecycle_status, p.source_dataset, p.source_fid, p.props_json,
                pv.version_id, pv.version_no, pv.geom_sha256,
                pv.min_x, pv.min_y, pv.max_x, pv.max_y,
                pv.geom_area_m2, pv.geom_area_mu, pv.vertex_count,
                pv.coord_source_grade, pv.qa_flag, pv.drift_from_base_m,
                pv.valid_from, pv.change_source,
                ({role_expr}) AS effective_role
                {', pv.geom_wkb' if include_geometry else ''}
            """
            rows = conn.execute(
                f"SELECT {select_cols} {join_sql} {where_sql} ORDER BY p.created_at ASC, p.parcel_uid ASC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()

            geoms_json: list[dict[str, Any] | None] = [None] * len(rows)
            if include_geometry and rows:
                wkbs = np.array([bytes(r["geom_wkb"]) for r in rows], dtype=object)
                decoded = shapely.from_wkb(wkbs)
                geoms_json = [json.loads(g_str) for g_str in shapely.to_geojson(decoded).tolist()]

            items = []
            for idx, r in enumerate(rows):
                entry = {
                    "parcel_uid": r["parcel_uid"],
                    "plot_id": r["plot_id"],
                    "plot_name": r["plot_name"],
                    "parcel_code": r["parcel_code"],
                    "name": r["name"],
                    "version_id": r["version_id"],
                    "version_no": int(r["version_no"]),
                    "revision_no": int(r["revision_no"]),
                    "has_survey_base": r["base_survey_version_id"] is not None,
                    "base_survey_version_id": r["base_survey_version_id"],
                    "lifecycle_status": r["lifecycle_status"],
                    "membership_role": r["effective_role"],
                    "qa_flag": r["qa_flag"],
                    "coord_source_grade": r["coord_source_grade"],
                    "drift_from_base_m": r["drift_from_base_m"],
                    "geom_area_m2": round(float(r["geom_area_m2"]), 4),
                    "geom_area_mu": round(float(r["geom_area_mu"]), 4),
                    "vertex_count": int(r["vertex_count"]),
                    "bbox": [float(r["min_x"]), float(r["min_y"]), float(r["max_x"]), float(r["max_y"])],
                    "centroid": [
                        round((float(r["min_x"]) + float(r["max_x"])) * 0.5, 7),
                        round((float(r["min_y"]) + float(r["max_y"])) * 0.5, 7),
                    ],
                    "source_dataset": r["source_dataset"],
                    "source_fid": r["source_fid"],
                    "properties": json.loads(r["props_json"] or "{}"),
                }
                if include_geometry:
                    entry["geometry"] = geoms_json[idx]
                items.append(entry)

            return {"total": total, "items": items, "limit": limit, "offset": offset}

    def get_parcels_feature_collection(
        self,
        *,
        plot_id: str | None = None,
        season_id: str | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        include_retired: bool = False,
    ) -> dict[str, Any]:
        """
        Return RFC 7946 FeatureCollection for frontend Canvas map aggregation.
        Zero farm-level area_mu broadcast; every Feature.id == parcel_uid.
        """
        res = self.query_parcels(
            plot_id=plot_id,
            season_id=season_id,
            bbox=bbox,
            include_retired=include_retired,
            include_geometry=True,
            limit=5000,
            offset=0,
        )
        features = []
        for item in res["items"]:
            geom = item.pop("geometry", None)
            if not geom:
                continue
            src_props = item.pop("properties", {})
            # Never broadcast farm ledger area onto parcel properties!
            clean_src_props = {
                k: v for k, v in src_props.items()
                if k not in ("area_mu", "plot_area_mu", "ledger_area_mu") and not str(k).lower().startswith("ro_")
            }
            features.append({
                "type": "Feature",
                "id": item["parcel_uid"],
                "properties": {
                    **clean_src_props,
                    **item,
                    "approximate": item["coord_source_grade"].startswith("gcj02_"),
                },
                "geometry": geom,
            })
        return {
            "type": "FeatureCollection",
            "features": features,
            "total": res["total"],
        }

    def get_parcel_history(self, parcel_uid: str) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            if conn is None:
                raise AgriStorageError("田块不存在", code="parcel_not_found", status=404)
            p_row = conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (parcel_uid,)).fetchone()
            if p_row is None:
                raise AgriStorageError("田块不存在", code="parcel_not_found", status=404)
            v_rows = conn.execute(
                """
                SELECT version_id, version_no, geom_sha256, geom_area_m2, geom_area_mu,
                       vertex_count, coord_source_grade, qa_flag, drift_from_base_m,
                       valid_from, valid_to, change_source, change_reason, batch_id
                FROM parcel_versions
                WHERE parcel_uid = ?
                ORDER BY version_no DESC
                """,
                (parcel_uid,),
            ).fetchall()
            v_ids = [r["version_id"] for r in v_rows]
            lineage: list[dict[str, Any]] = []
            if v_ids:
                ph = ",".join("?" for _ in v_ids)
                l_rows = conn.execute(
                    f"""
                    SELECT lineage_id, from_version_id, to_version_id, relation_type, batch_id, created_at
                    FROM parcel_lineage
                    WHERE from_version_id IN ({ph}) OR to_version_id IN ({ph})
                    ORDER BY created_at DESC
                    """,
                    [*v_ids, *v_ids],
                ).fetchall()
                lineage = [dict(r) for r in l_rows]

            return {
                "parcel": dict(p_row),
                "versions": [dict(r) for r in v_rows],
                "lineage": lineage,
            }

    def get_season_reconciliation(self, season_id: str, *, include_exact_union: bool = False) -> dict[str, Any]:
        with self.db.read_tx() as conn:
            if conn is None:
                raise AgriStorageError("作季不存在", code="season_not_found", status=404)
            row = conn.execute(
                "SELECT * FROM v_season_area_reconciliation WHERE season_id = ?",
                (season_id,),
            ).fetchone()
            if row is None:
                raise AgriStorageError("作季不存在", code="season_not_found", status=404)
            data = dict(row)
            confirmed = float(data["confirmed_geom_area_mu"] or 0.0)
            eff_mu, eff_src = compute_effective_season_area(
                data["area_basis_policy"],
                data["ledger_area_mu"],
                confirmed,
                data["manual_override_mu"],
            )

            gap_pct = data["area_gap_pct"]
            gap_warning = gap_pct is not None and abs(float(gap_pct)) > 5.0

            result = {
                **data,
                "effective_area_mu": round(eff_mu, 4) if eff_mu is not None else None,
                "effective_area_source": eff_src,
                "area_gap_warning": gap_warning,
                "area_gap_pct_display": round(float(gap_pct), 2) if gap_pct is not None else None,
            }

            if include_exact_union and int(data["confirmed_parcel_cnt"] or 0) > 0:
                wkb_rows = conn.execute(
                    """
                    SELECT pv.geom_wkb
                    FROM season_parcels sp
                    JOIN parcel_versions pv ON pv.version_id = sp.parcel_version_id
                    WHERE sp.season_id = ? AND sp.superseded_at IS NULL AND sp.membership_role = 'confirmed'
                    """,
                    (season_id,),
                ).fetchall()
                if wkb_rows:
                    polys = list(shapely.from_wkb(np.array([bytes(r["geom_wkb"]) for r in wkb_rows], dtype=object)))
                    union_mu = m2_to_mu(compute_deduplicated_union_area_m2(polys))
                    result["confirmed_exact_union_mu"] = round(union_mu, 4)
                    result["confirmed_overlap_diff_mu"] = round(confirmed - union_mu, 6)
            return result

    # ------------------------------------------------------------------
    # Import / Check-in Preview & Edit Preview Plan Builders
    # ------------------------------------------------------------------

    def build_import_plan(
        self,
        *,
        session_id: str,
        plot_id: str,
        season_id: str | None = None,
        source_path: str | None = None,
        raw_features: list[dict[str, Any]] | None = None,
        source_name: str = "inline_features",
        layer: str | None = None,
        declared_crs: str | None = None,
        filter_expr: dict[str, Any] | None = None,
        default_status: str = "candidate",
        coord_source_grade: str = "survey_wgs84",
        sync_mode: str = "upsert_only",
        checkout_token: str | None = None,
    ) -> dict[str, Any]:
        if default_status not in ("candidate", "confirmed", "excluded"):
            raise AgriStorageError(f"不支持的默认入库角色：{default_status}", code="invalid_role")
        if sync_mode not in ("upsert_only", "full_sync"):
            raise AgriStorageError(f"不支持的同步模式：{sync_mode}", code="invalid_sync_mode")
        if coord_source_grade not in (
            "survey_wgs84", "external_wgs84_edit", "web_wgs84_edit", "gcj02_approx_edit", "gcj02_approx_sketch"
        ):
            raise AgriStorageError(f"不支持的坐标来源等级：{coord_source_grade}", code="invalid_coord_grade")

        self.db.ensure_initialized()
        if source_path is not None:
            parsed = read_and_clean_vector_file(
                source_path,
                layer=layer,
                declared_crs=declared_crs,
                filter_expr=filter_expr,
            )
            src_sha256 = sha256_file(source_path_obj) if (source_path_obj := _path_or_none(source_path)) else None
        elif raw_features is not None:
            parsed = self._clean_inline_features(raw_features, source_name=source_name)
            src_sha256 = sha256_hex(
                canonical_json([
                    (it["source_fid"], it["cleaned"].geom_sha256, it["properties"])
                    for it in parsed["items"]
                ]).encode("utf-8")
            )
        else:
            raise AgriStorageError("必须提供 source_path 或 raw_features", code="missing_source")

        if parsed["errors"] and not parsed["items"]:
            first_err = parsed["errors"][0]
            raise GeometryEngineError(
                f"全部要素几何校验失败：{first_err['message']}",
                code=first_err["code"],
                details={"errors": parsed["errors"][:20]},
            )
        if parsed["errors"]:
            # Atomic batch rule: do not silently half-save broken geometries!
            first_err = parsed["errors"][0]
            raise GeometryEngineError(
                f"批次内含 {len(parsed['errors'])} 个非法几何要素（首例 #{first_err['feature_index']}：{first_err['message']}），整批拒绝入库",
                code=first_err["code"],
                details={"errors": parsed["errors"][:20]},
            )

        items = parsed["items"]
        if not items:
            raise AgriStorageError("筛选后无可用多边形要素", code="empty_import_set")

        # Anti-reimport sentinel guard
        check_readonly_anti_reimport(parsed["collection_meta"], items)

        # Extract embedded checkout_token from collection_meta or feature properties if present
        detected_token = checkout_token or parsed["collection_meta"].get("checkout_token")
        if not detected_token:
            nested = parsed["collection_meta"].get("collection_meta")
            if isinstance(nested, dict):
                detected_token = nested.get("checkout_token")
        if not detected_token:
            for it in items:
                p_norm = _normalize_incoming_props(it["raw_properties"])
                if p_norm.get("checkout_token"):
                    detected_token = str(p_norm["checkout_token"])
                    break

        with self.db.read_tx() as conn:
            assert conn is not None
            plot_row = conn.execute("SELECT * FROM plots WHERE id = ? AND status != 'voided'", (plot_id,)).fetchone()
            if plot_row is None:
                raise AgriStorageError("目标农场不存在", code="plot_not_found", status=404)
            if plot_row["status"] == "archived":
                raise AgriStorageError("目标农场已归档，禁止写入空间数据", code="plot_archived", status=409)

            season_row = None
            if season_id:
                season_row = conn.execute(
                    "SELECT * FROM seasons WHERE id = ? AND status != 'voided'",
                    (season_id,),
                ).fetchone()
                if season_row is None or season_row["plot_id"] != plot_id:
                    raise AgriStorageError("目标作季不存在或不属于该农场", code="season_not_found", status=404)
                if season_row["status"] in ("locked", "archived"):
                    raise AgriStorageError("目标作季已封存，禁止修改空间绑定", code="season_locked", status=409)

            checkout_batch = None
            if detected_token:
                checkout_batch = conn.execute(
                    """
                    SELECT * FROM spatial_sync_batches
                    WHERE checkout_token = ? AND plot_id = ? AND direction = 'export_editable'
                    """,
                    (detected_token, plot_id),
                ).fetchone()

            if sync_mode == "full_sync" and checkout_batch is None:
                raise AgriStorageError(
                    "无有效的服务端签出凭据（checkout_token），禁止执行 full_sync 自动清退未包含田块；请改用 upsert_only 体检对齐",
                    code="missing_checkout_token",
                    status=400,
                )

            existing_rows = conn.execute(
                """
                SELECT p.parcel_uid, p.name, p.parcel_code, p.revision_no, p.default_role,
                       p.lifecycle_status, p.source_fid, p.base_survey_version_id,
                       pv.version_id, pv.version_no, pv.geom_sha256, pv.geom_wkb, pv.geom_area_m2, pv.qa_flag,
                       pv.coord_source_grade
                FROM parcels p
                JOIN parcel_versions pv ON pv.version_id = p.current_version_id
                WHERE p.plot_id = ? AND p.lifecycle_status = 'active'
                """,
                (plot_id,),
            ).fetchall()

            global_existing_uids = {
                str(r[0]) for r in conn.execute("SELECT parcel_uid FROM parcels").fetchall()
            }

            season_bindings: dict[str, dict[str, Any]] = {}
            if season_id:
                sp_rows = conn.execute(
                    """
                    SELECT parcel_uid, parcel_version_id, membership_role, snapshot_area_mu
                    FROM season_parcels
                    WHERE season_id = ? AND superseded_at IS NULL
                    """,
                    (season_id,),
                ).fetchall()
                season_bindings = {r["parcel_uid"]: dict(r) for r in sp_rows}

        existing_by_uid = {r["parcel_uid"]: dict(r) for r in existing_rows}
        if existing_rows:
            ex_wkbs = np.array([bytes(r["geom_wkb"]) for r in existing_rows], dtype=object)
            existing_polys_by_uid = dict(zip(
                [r["parcel_uid"] for r in existing_rows],
                shapely.from_wkb(ex_wkbs),
            ))
        else:
            existing_polys_by_uid = {}

        checkout_baseline: dict[str, int] = {}
        if checkout_batch and checkout_batch["checkout_scope_json"]:
            scope_doc = json.loads(checkout_batch["checkout_scope_json"])
            checkout_baseline = {str(k): int(v) for k, v in (scope_doc.get("parcel_versions") or {}).items()}

        # Align incoming features -> actions: unchanged | update_geometry | insert | split | merge | conflict
        uid_occurrences: dict[str, list[int]] = {}
        normalized_props_list: list[dict[str, Any]] = []
        for idx, it in enumerate(items):
            np_props = _normalize_incoming_props(it["raw_properties"])
            normalized_props_list.append(np_props)
            p_uid = str(np_props.get("parcel_uid") or "").strip()
            if p_uid and p_uid in existing_by_uid:
                uid_occurrences.setdefault(p_uid, []).append(idx)

        operations: list[dict[str, Any]] = []
        op_geom_by_uid: dict[str, Polygon] = {}
        occ_conflicts: list[dict[str, Any]] = []
        lineage_proposals: list[dict[str, Any]] = []
        drift_warnings: list[dict[str, Any]] = []
        matched_existing_uids: set[str] = set()
        handled_indices: set[int] = set()

        # 1. Handle duplicate parcel_uid occurrences (external GIS Split copied parent parcel_uid!)
        for dup_uid, indices in uid_occurrences.items():
            if len(indices) >= 2:
                parent_info = existing_by_uid[dup_uid]
                parent_poly = existing_polys_by_uid[dup_uid]
                parent_m2 = float(parent_info["geom_area_m2"])
                children_geoms = [items[i]["cleaned"] for i in indices]
                children_union = shapely.unary_union(np.array([c.geom for c in children_geoms], dtype=object))
                inter_m2, _ = compute_geodesic_area_perimeter(shapely.intersection(parent_poly, children_union))
                containment = inter_m2 / max(parent_m2, 1.0)
                if containment >= 0.85:
                    matched_existing_uids.add(dup_uid)
                    handled_indices.update(indices)
                    child_entries = []
                    for sub_k, c_idx in enumerate(indices, start=1):
                        new_uid = f"pcl_{uuid.uuid4().hex[:16]}"
                        c_clean = items[c_idx]["cleaned"]
                        c_props = normalized_props_list[c_idx]
                        role = "excluded" if c_clean.qa_flag == "sliver_quarantined" else default_status
                        child_entries.append({
                            "new_parcel_uid": new_uid,
                            "name": f"{parent_info['name']}-{sub_k}",
                            "geom_wkb_b64": base64.b64encode(c_clean.geom_wkb).decode("ascii"),
                            "geom_sha256": c_clean.geom_sha256,
                            "bbox": list(c_clean.bbox),
                            "area_m2": c_clean.area_m2,
                            "area_mu": c_clean.area_mu,
                            "vertex_count": c_clean.vertex_count,
                            "qa_flag": c_clean.qa_flag,
                            "membership_role": role,
                            "coord_source_grade": str(c_props.get("coord_source_grade") or coord_source_grade),
                            "source_fid": items[c_idx]["source_fid"],
                            "properties": items[c_idx]["properties"],
                        })
                        op_geom_by_uid[new_uid] = c_clean.geom
                    lineage_proposals.append({
                        "relation_type": "split",
                        "from_parcel_uids": [dup_uid],
                        "from_version_ids": [parent_info["version_id"]],
                        "child_count": len(child_entries),
                        "containment_ratio": round(containment, 4),
                    })
                    operations.append({
                        "op": "split",
                        "parent_parcel_uid": dup_uid,
                        "parent_version_id": parent_info["version_id"],
                        "parent_version_no": int(parent_info["version_no"]),
                        "children": child_entries,
                    })

        # 2. Handle 1:1 parcel_uid matches
        for p_uid, indices in uid_occurrences.items():
            if len(indices) != 1 or indices[0] in handled_indices:
                continue
            idx = indices[0]
            handled_indices.add(idx)
            matched_existing_uids.add(p_uid)
            ex = existing_by_uid[p_uid]
            inc_clean: CleanedParcelGeometry = items[idx]["cleaned"]
            inc_props = normalized_props_list[idx]

            # Check single-parcel OCC version conflict against checkout baseline or incoming version_no
            inc_ver = inc_props.get("version_no")
            base_ver = checkout_baseline.get(p_uid) or (int(inc_ver) if inc_ver is not None and str(inc_ver).isdigit() else None)
            if base_ver is not None and base_ver != int(ex["version_no"]) and inc_clean.geom_sha256 != ex["geom_sha256"]:
                occ_conflicts.append({
                    "parcel_uid": p_uid,
                    "name": ex["name"],
                    "baseline_version_no": base_ver,
                    "current_db_version_no": int(ex["version_no"]),
                    "current_area_mu": round(m2_to_mu(float(ex["geom_area_m2"])), 4),
                    "incoming_area_mu": round(inc_clean.area_mu, 4),
                })
                continue

            desired_role = str(inc_props.get("pool_status") or inc_props.get("membership_role") or default_status)
            if desired_role not in ("candidate", "confirmed", "excluded"):
                desired_role = default_status
            if inc_clean.qa_flag == "sliver_quarantined":
                desired_role = "excluded"

            new_name = _pick_parcel_name(inc_props, idx + 1) if inc_props.get("name") else ex["name"]
            if inc_clean.geom_sha256 == ex["geom_sha256"]:
                operations.append({
                    "op": "unchanged",
                    "parcel_uid": p_uid,
                    "version_id": ex["version_id"],
                    "version_no": int(ex["version_no"]),
                    "revision_no": int(ex["revision_no"]),
                    "name": new_name,
                    "name_changed": new_name != ex["name"],
                    "membership_role": desired_role,
                    "area_m2": float(ex["geom_area_m2"]),
                    "area_mu": m2_to_mu(float(ex["geom_area_m2"])),
                    "qa_flag": ex["qa_flag"],
                })
            else:
                drift_m = round(compute_metric_hausdorff_m(existing_polys_by_uid[p_uid], inc_clean.geom), 3)
                ex_area_m2 = float(ex["geom_area_m2"])
                area_drift_pct = abs(inc_clean.area_m2 - ex_area_m2) / max(ex_area_m2, 1.0) * 100.0
                if 200.0 <= drift_m <= 900.0 and area_drift_pct < 10.0:
                    drift_warnings.append({
                        "code": "suspected_gcj02_datum_shift",
                        "parcel_uid": p_uid,
                        "estimated_shift_m": drift_m,
                        "message": f"田块 {new_name}（{p_uid}）相对既有实测边界整体偏移 {drift_m:.1f} m，疑似 GCJ-02 / 火星坐标系偏移数据未纠偏导入！",
                    })
                elif drift_m > 15.0 or area_drift_pct > 10.0:
                    drift_warnings.append({
                        "code": "amap_drift_exceeded",
                        "parcel_uid": p_uid,
                        "drift_from_base_m": drift_m,
                        "area_drift_pct": round(area_drift_pct, 2),
                        "message": f"田块 {new_name}（{p_uid}）相对既有边界偏移 {drift_m:.1f} m（面积变化 {area_drift_pct:.1f}%），超过 15 m / 10% 安全阈值！",
                    })
                operations.append({
                    "op": "update_geometry",
                    "parcel_uid": p_uid,
                    "base_version_id": ex["version_id"],
                    "expected_version_no": int(ex["version_no"]),
                    "expected_revision_no": int(ex["revision_no"]),
                    "name": new_name,
                    "geom_wkb_b64": base64.b64encode(inc_clean.geom_wkb).decode("ascii"),
                    "geom_sha256": inc_clean.geom_sha256,
                    "bbox": list(inc_clean.bbox),
                    "area_m2": inc_clean.area_m2,
                    "area_mu": inc_clean.area_mu,
                    "vertex_count": inc_clean.vertex_count,
                    "qa_flag": inc_clean.qa_flag,
                    "coord_source_grade": str(inc_props.get("coord_source_grade") or coord_source_grade),
                    "drift_from_base_m": drift_m,
                    "membership_role": desired_role,
                    "properties": items[idx]["properties"],
                })
                op_geom_by_uid[p_uid] = inc_clean.geom

        # 3. Spatial alignment (IoU & asymmetric containment >= 0.85) for features missing parcel_uid
        unmatched_existing_uids = [u for u in existing_by_uid if u not in matched_existing_uids]
        unhandled_inc_indices = [i for i in range(len(items)) if i not in handled_indices]

        if unmatched_existing_uids and unhandled_inc_indices:
            ex_arr = np.array([existing_polys_by_uid[u] for u in unmatched_existing_uids], dtype=object)
            ex_tree = shapely.STRtree(ex_arr)

            # First check exact geom_sha256 or high IoU (>= 0.90) 1:1 re-import without parcel_uid, plus merge (2+ ex -> 1 inc)
            ex_claimed: set[str] = set()
            inc_to_ex_contained: dict[int, list[str]] = {}
            ex_to_inc_contained: dict[str, list[int]] = {}

            for inc_idx in list(unhandled_inc_indices):
                inc_clean = items[inc_idx]["cleaned"]
                cand_ex_pos = ex_tree.query(inc_clean.geom, predicate="intersects")
                best_1to1: tuple[float, str] | None = None
                contained_parents: list[str] = []
                for pos in cand_ex_pos.tolist():
                    ex_uid = unmatched_existing_uids[pos]
                    if ex_uid in ex_claimed:
                        continue
                    ex_row = existing_by_uid[ex_uid]
                    if ex_row["geom_sha256"] == inc_clean.geom_sha256:
                        best_1to1 = (1.0, ex_uid)
                        break
                    ex_poly = existing_polys_by_uid[ex_uid]
                    inter_m2, _ = compute_geodesic_area_perimeter(shapely.intersection(inc_clean.geom, ex_poly))
                    if inter_m2 <= 0.0:
                        continue
                    ex_m2 = float(ex_row["geom_area_m2"])
                    union_m2 = inc_clean.area_m2 + ex_m2 - inter_m2
                    iou = inter_m2 / max(union_m2, 1.0)
                    if iou >= 0.90 and (best_1to1 is None or iou > best_1to1[0]):
                        best_1to1 = (iou, ex_uid)
                    elif inter_m2 / max(ex_m2, 1.0) >= 0.85:
                        contained_parents.append(ex_uid)
                    elif inter_m2 / max(inc_clean.area_m2, 1.0) >= 0.85:
                        ex_to_inc_contained.setdefault(ex_uid, []).append(inc_idx)

                if best_1to1 is not None:
                    _, ex_uid = best_1to1
                    ex_claimed.add(ex_uid)
                    matched_existing_uids.add(ex_uid)
                    handled_indices.add(inc_idx)
                    ex = existing_by_uid[ex_uid]
                    role = "excluded" if inc_clean.qa_flag == "sliver_quarantined" else default_status
                    if inc_clean.geom_sha256 == ex["geom_sha256"]:
                        operations.append({
                            "op": "unchanged",
                            "parcel_uid": ex_uid,
                            "version_id": ex["version_id"],
                            "version_no": int(ex["version_no"]),
                            "revision_no": int(ex["revision_no"]),
                            "name": ex["name"],
                            "name_changed": False,
                            "membership_role": role,
                            "area_m2": float(ex["geom_area_m2"]),
                            "area_mu": m2_to_mu(float(ex["geom_area_m2"])),
                            "qa_flag": ex["qa_flag"],
                        })
                    else:
                        operations.append({
                            "op": "update_geometry",
                            "parcel_uid": ex_uid,
                            "base_version_id": ex["version_id"],
                            "expected_version_no": int(ex["version_no"]),
                            "expected_revision_no": int(ex["revision_no"]),
                            "name": ex["name"],
                            "geom_wkb_b64": base64.b64encode(inc_clean.geom_wkb).decode("ascii"),
                            "geom_sha256": inc_clean.geom_sha256,
                            "bbox": list(inc_clean.bbox),
                            "area_m2": inc_clean.area_m2,
                            "area_mu": inc_clean.area_mu,
                            "vertex_count": inc_clean.vertex_count,
                            "qa_flag": inc_clean.qa_flag,
                            "coord_source_grade": coord_source_grade,
                            "membership_role": role,
                            "properties": items[inc_idx]["properties"],
                        })
                        op_geom_by_uid[ex_uid] = inc_clean.geom
                elif len(contained_parents) >= 2:
                    inc_to_ex_contained[inc_idx] = contained_parents

            # Detect Merge (2+ existing parcels contained >=0.85 inside 1 incoming polygon)
            for inc_idx, parent_uids in inc_to_ex_contained.items():
                avail_parents = [u for u in parent_uids if u not in ex_claimed]
                if len(avail_parents) >= 2 and inc_idx not in handled_indices:
                    inc_clean = items[inc_idx]["cleaned"]
                    sum_parent_m2 = sum(float(existing_by_uid[u]["geom_area_m2"]) for u in avail_parents)
                    if abs(inc_clean.area_m2 - sum_parent_m2) / max(sum_parent_m2, 1.0) <= 0.15:
                        handled_indices.add(inc_idx)
                        ex_claimed.update(avail_parents)
                        matched_existing_uids.update(avail_parents)
                        new_uid = f"pcl_{uuid.uuid4().hex[:16]}"
                        inc_props = normalized_props_list[inc_idx]
                        role = "excluded" if inc_clean.qa_flag == "sliver_quarantined" else default_status
                        lineage_proposals.append({
                            "relation_type": "merge",
                            "from_parcel_uids": avail_parents,
                            "from_version_ids": [existing_by_uid[u]["version_id"] for u in avail_parents],
                            "to_parcel_uid": new_uid,
                        })
                        operations.append({
                            "op": "merge",
                            "parent_parcel_uids": avail_parents,
                            "parent_version_ids": [existing_by_uid[u]["version_id"] for u in avail_parents],
                            "child": {
                                "new_parcel_uid": new_uid,
                                "name": _pick_parcel_name(inc_props, inc_idx + 1),
                                "geom_wkb_b64": base64.b64encode(inc_clean.geom_wkb).decode("ascii"),
                                "geom_sha256": inc_clean.geom_sha256,
                                "bbox": list(inc_clean.bbox),
                                "area_m2": inc_clean.area_m2,
                                "area_mu": inc_clean.area_mu,
                                "vertex_count": inc_clean.vertex_count,
                                "qa_flag": inc_clean.qa_flag,
                                "membership_role": role,
                                "coord_source_grade": str(inc_props.get("coord_source_grade") or coord_source_grade),
                                "source_fid": items[inc_idx]["source_fid"],
                                "properties": items[inc_idx]["properties"],
                            },
                        })
                        op_geom_by_uid[new_uid] = inc_clean.geom

            # Detect Split without parcel_uid (1 existing parcel -> 2+ incoming polygons each >=0.85 inside parent)
            for ex_uid, c_indices in ex_to_inc_contained.items():
                avail_inc = [i for i in c_indices if i not in handled_indices]
                if ex_uid not in ex_claimed and len(avail_inc) >= 2:
                    parent_info = existing_by_uid[ex_uid]
                    parent_m2 = float(parent_info["geom_area_m2"])
                    sum_c_m2 = sum(items[i]["cleaned"].area_m2 for i in avail_inc)
                    if abs(sum_c_m2 - parent_m2) / max(parent_m2, 1.0) <= 0.15:
                        ex_claimed.add(ex_uid)
                        matched_existing_uids.add(ex_uid)
                        handled_indices.update(avail_inc)
                        child_entries = []
                        for sub_k, c_idx in enumerate(avail_inc, start=1):
                            c_clean = items[c_idx]["cleaned"]
                            c_props = normalized_props_list[c_idx]
                            new_uid = f"pcl_{uuid.uuid4().hex[:16]}"
                            role = "excluded" if c_clean.qa_flag == "sliver_quarantined" else default_status
                            child_entries.append({
                                "new_parcel_uid": new_uid,
                                "name": _pick_parcel_name(c_props, c_idx + 1) if c_props.get("name") else f"{parent_info['name']}-{sub_k}",
                                "geom_wkb_b64": base64.b64encode(c_clean.geom_wkb).decode("ascii"),
                                "geom_sha256": c_clean.geom_sha256,
                                "bbox": list(c_clean.bbox),
                                "area_m2": c_clean.area_m2,
                                "area_mu": c_clean.area_mu,
                                "vertex_count": c_clean.vertex_count,
                                "qa_flag": c_clean.qa_flag,
                                "membership_role": role,
                                "coord_source_grade": str(c_props.get("coord_source_grade") or coord_source_grade),
                                "source_fid": items[c_idx]["source_fid"],
                                "properties": items[c_idx]["properties"],
                            })
                            op_geom_by_uid[new_uid] = c_clean.geom
                        lineage_proposals.append({
                            "relation_type": "split",
                            "from_parcel_uids": [ex_uid],
                            "from_version_ids": [parent_info["version_id"]],
                            "child_count": len(child_entries),
                        })
                        operations.append({
                            "op": "split",
                            "parent_parcel_uid": ex_uid,
                            "parent_version_id": parent_info["version_id"],
                            "parent_version_no": int(parent_info["version_no"]),
                            "children": child_entries,
                        })

        # 4. Remaining unhandled incoming features -> pure INSERT
        for idx in range(len(items)):
            if idx in handled_indices:
                continue
            inc_clean = items[idx]["cleaned"]
            inc_props = normalized_props_list[idx]
            raw_uid = str(inc_props.get("parcel_uid") or "").strip()
            new_uid = (
                raw_uid
                if (raw_uid and raw_uid.startswith("pcl_") and raw_uid not in global_existing_uids)
                else f"pcl_{uuid.uuid4().hex[:16]}"
            )
            global_existing_uids.add(new_uid)
            desired_role = str(inc_props.get("pool_status") or inc_props.get("membership_role") or default_status)
            if desired_role not in ("candidate", "confirmed", "excluded"):
                desired_role = default_status
            if inc_clean.qa_flag == "sliver_quarantined":
                desired_role = "excluded"

            operations.append({
                "op": "insert",
                "new_parcel_uid": new_uid,
                "name": _pick_parcel_name(inc_props, idx + 1),
                "parcel_code": str(inc_props.get("parcel_code") or inc_props.get("dkbh") or "").strip() or None,
                "geom_wkb_b64": base64.b64encode(inc_clean.geom_wkb).decode("ascii"),
                "geom_sha256": inc_clean.geom_sha256,
                "bbox": list(inc_clean.bbox),
                "area_m2": inc_clean.area_m2,
                "area_mu": inc_clean.area_mu,
                "vertex_count": inc_clean.vertex_count,
                "qa_flag": inc_clean.qa_flag,
                "coord_source_grade": str(inc_props.get("coord_source_grade") or coord_source_grade),
                "membership_role": desired_role,
                "source_dataset": parsed["source_name"],
                "source_fid": items[idx]["source_fid"],
                "properties": items[idx]["properties"],
            })
            op_geom_by_uid[new_uid] = inc_clean.geom

        # 5. Handle full_sync retirements (strictly limited to checkout baseline scope!)
        if sync_mode == "full_sync" and checkout_baseline:
            for scoped_uid in checkout_baseline:
                if scoped_uid in existing_by_uid and scoped_uid not in matched_existing_uids:
                    operations.append({
                        "op": "retire",
                        "parcel_uid": scoped_uid,
                        "version_id": existing_by_uid[scoped_uid]["version_id"],
                        "name": existing_by_uid[scoped_uid]["name"],
                    })

        # Evaluate overlaps across incoming batch & final target confirmed set
        inc_geoms = [it["cleaned"].geom for it in items]
        inc_labels = [
            _pick_parcel_name(normalized_props_list[i], i + 1)
            for i in range(len(items))
        ]
        batch_overlaps = detect_pairwise_overlaps(inc_geoms, inc_labels)
        if inc_geoms:
            inc_union = shapely.unary_union(np.array(inc_geoms, dtype=object))
            union_m2, _ = compute_geodesic_area_perimeter(inc_union)
            precomputed_inc = (inc_union, union_m2)
        else:
            union_m2 = 0.0
            precomputed_inc = None

        ref_geoms = list(existing_polys_by_uid.values()) if existing_polys_by_uid else None
        datum_warnings = check_datum_shift_sentinel(
            inc_geoms,
            ref_geoms,
            coord_source_declared=(coord_source_grade == "survey_wgs84" or bool(declared_crs)),
            precomputed_incoming_union=precomputed_inc,
        )

        # Simulate final confirmed set if season_id or default_status=='confirmed'
        confirmed_sim_geoms: list[Polygon] = []
        confirmed_sim_labels: list[str] = []
        touched_uids = set(matched_existing_uids)
        for ex_uid, ex_poly in existing_polys_by_uid.items():
            if ex_uid in touched_uids:
                continue
            ex_role = season_bindings.get(ex_uid, {}).get("membership_role", existing_by_uid[ex_uid]["default_role"])
            if ex_role == "confirmed":
                confirmed_sim_geoms.append(ex_poly)
                confirmed_sim_labels.append(ex_uid)

        for op_item in operations:
            op_type = op_item["op"]
            if op_type in ("insert", "update_geometry"):
                if op_item["membership_role"] == "confirmed":
                    uid_key = op_item.get("parcel_uid") or op_item.get("new_parcel_uid")
                    g = op_geom_by_uid[uid_key]
                    confirmed_sim_geoms.append(g)
                    confirmed_sim_labels.append(uid_key)
            elif op_type == "unchanged":
                if op_item["membership_role"] == "confirmed":
                    confirmed_sim_geoms.append(existing_polys_by_uid[op_item["parcel_uid"]])
                    confirmed_sim_labels.append(op_item["parcel_uid"])
            elif op_type == "split":
                for ch in op_item["children"]:
                    if ch["membership_role"] == "confirmed":
                        confirmed_sim_geoms.append(op_geom_by_uid[ch["new_parcel_uid"]])
                        confirmed_sim_labels.append(ch["new_parcel_uid"])
            elif op_type == "merge":
                ch = op_item["child"]
                if ch["membership_role"] == "confirmed":
                    confirmed_sim_geoms.append(op_geom_by_uid[ch["new_parcel_uid"]])
                    confirmed_sim_labels.append(ch["new_parcel_uid"])

        confirmed_overlaps = detect_pairwise_overlaps(confirmed_sim_geoms, confirmed_sim_labels)

        warnings: list[dict[str, Any]] = [*datum_warnings, *drift_warnings]
        for it in items:
            for w in it["cleaned"].warnings:
                if w["code"] in ("sliver_quarantined", "small_parcel_warning", "geometry_collection_extracted"):
                    warnings.append(w)

        if lineage_proposals:
            warnings.append({
                "code": "lineage_confirmation_required",
                "message": f"识别到 {len(lineage_proposals)} 处田块拆分/合并血缘变更，请核对确认后提交",
                "proposals": lineage_proposals,
            })
        if sync_mode == "full_sync" and any(o["op"] == "retire" for o in operations):
            retire_cnt = sum(1 for o in operations if o["op"] == "retire")
            warnings.append({
                "code": "full_sync_retire_confirmation",
                "message": f"full_sync 模式将退出现有未包含的 {retire_cnt} 块田，请逐项核对确认",
                "retire_count": retire_cnt,
            })
        if batch_overlaps["pairs"]:
            warnings.append({
                "code": "batch_overlap_detected",
                "message": f"导入集合内检测到 {len(batch_overlaps['pairs'])} 对交叠图斑（累计交叠 {batch_overlaps['total_overlap_m2']:.2f} m²）",
                "pairs_count": len(batch_overlaps["pairs"]),
                "total_overlap_m2": batch_overlaps["total_overlap_m2"],
            })

        raw_sum_m2 = sum(it["cleaned"].area_m2 for it in items)
        quarantined_cnt = sum(1 for it in items if it["cleaned"].qa_flag == "sliver_quarantined")
        eligible_m2 = sum(it["cleaned"].area_m2 for it in items if it["cleaned"].qa_flag == "ok")

        diff_summary = {
            "insert_count": sum(1 for o in operations if o["op"] == "insert"),
            "update_geometry_count": sum(1 for o in operations if o["op"] == "update_geometry"),
            "unchanged_count": sum(1 for o in operations if o["op"] == "unchanged"),
            "split_count": sum(1 for o in operations if o["op"] == "split"),
            "merge_count": sum(1 for o in operations if o["op"] == "merge"),
            "retire_count": sum(1 for o in operations if o["op"] == "retire"),
            "occ_conflict_count": len(occ_conflicts),
            "sliver_quarantined_count": quarantined_cnt,
            "duplicate_vertices_cleaned": sum(it["cleaned"].duplicate_vertices_removed for it in items),
            "raw_sum_mu": round(m2_to_mu(raw_sum_m2), 4),
            "deduplicated_union_mu": round(m2_to_mu(union_m2), 4),
            "eligible_candidate_mu": round(m2_to_mu(eligible_m2), 4),
            "batch_overlaps": batch_overlaps,
            "confirmed_overlaps": confirmed_overlaps,
        }

        can_commit = (
            len(occ_conflicts) == 0
            and confirmed_overlaps["blocking_pairs_count"] == 0
        )
        blocking_reasons: list[str] = []
        if occ_conflicts:
            blocking_reasons.append(f"存在 {len(occ_conflicts)} 块田版本冲突（签出后库内已被修改），请先裁决三方差异")
        if confirmed_overlaps["blocking_pairs_count"] > 0:
            blocking_reasons.append(
                f"目标实种（confirmed）集合存在 {confirmed_overlaps['blocking_pairs_count']} 对重叠 >1.0 m²，禁止同时设为实种"
            )

        requires_warning_ack = any(
            w["code"] in (
                "suspected_gcj02_datum_shift",
                "amap_drift_exceeded",
                "lineage_confirmation_required",
                "full_sync_retire_confirmation",
                "small_parcel_warning",
            )
            for w in warnings
        )

        plan_id = f"splan_{uuid.uuid4().hex}"
        plan_core = {
            "plan_id": plan_id,
            "kind": "spatial_import",
            "direction": "checkin" if detected_token else "import",
            "session_id": session_id,
            "plot_id": plot_id,
            "season_id": season_id,
            "sync_mode": sync_mode,
            "checkout_token": detected_token,
            "source_name": parsed["source_name"],
            "source_crs": parsed["source_crs"],
            "source_file_sha256": src_sha256,
            "operations": operations,
            "diff_summary": diff_summary,
            "occ_conflicts": occ_conflicts,
            "lineage_proposals": lineage_proposals,
            "warnings": warnings,
            "requires_warning_ack": requires_warning_ack,
            "can_commit": can_commit,
            "blocking_reasons": blocking_reasons,
        }
        plan_core["digest"] = sha256_hex(canonical_json({
            "plan_id": plan_id,
            "plot_id": plot_id,
            "season_id": season_id,
            "operations": operations,
            "can_commit": can_commit,
        }).encode("utf-8"))
        return plan_core

    def _clean_inline_features(self, raw_features: list[dict[str, Any]], *, source_name: str) -> dict[str, Any]:
        records: list[tuple[int, Any, dict[str, Any]]] = []
        for idx, item in enumerate(raw_features):
            if not isinstance(item, dict):
                continue
            if item.get("type") == "Feature":
                geom = item.get("geometry")
                props = dict(item.get("properties") or {})
                if item.get("id") is not None and "_feature_id" not in props:
                    props["_feature_id"] = item.get("id")
            elif "geometry" in item:
                geom = item.get("geometry")
                props = {k: v for k, v in item.items() if k != "geometry"}
            else:
                geom = item
                props = {}

            # Unwrap top-level multi-part MultiPolygon ONLY if explicitly sent as legacy drawn array?
            # No: strict zero-silent-merge rule — single-part MultiPolygon unwraps automatically in clean_parcel_geometry;
            # multi-island MultiPolygon rejects explicitly!
            records.append((idx, geom, props))

        from pyproj import CRS
        from .geometry_engine import _process_raw_records
        return _process_raw_records(
            records,
            src_crs=CRS.from_epsg(4326),
            source_name=source_name,
            layer_name=source_name,
            collection_meta={},
        )

    def build_edit_plan(
        self,
        *,
        session_id: str,
        action: str,
        plot_id: str,
        targets: list[str],
        payload: dict[str, Any] | None = None,
        season_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Preview controlled parcel mutations:
          set_status | rename | archive | update_geometry | update_amap_vertices |
          clip_overlap | split | merge | revert_to_survey
        """
        payload = payload or {}
        allowed_actions = {
            "set_status", "rename", "archive", "update_geometry",
            "update_amap_vertices", "clip_overlap", "split", "merge", "revert_to_survey", "revert_to_version",
        }
        if action not in allowed_actions:
            raise AgriStorageError(f"不支持的空间编辑动作：{action}", code="invalid_edit_action")
        if not targets:
            raise AgriStorageError("targets 田块列表不能为空", code="empty_targets")

        new_role: str | None = None
        if action == "set_status":
            new_role = str(payload.get("membership_role") or payload.get("status") or "").strip()
            if new_role not in ("candidate", "confirmed", "excluded"):
                raise AgriStorageError("角色必须为 candidate、confirmed 或 excluded", code="invalid_role")
            if new_role == "confirmed" and not season_id:
                raise AgriStorageError("实种（confirmed）状态必须绑定到具体作季（season_id）", code="season_required_for_confirm")

        needs_overlap_check = not (
            action in ("rename", "archive") or (action == "set_status" and new_role != "confirmed")
        )
        needs_base_versions = action in ("update_geometry", "update_amap_vertices", "clip_overlap", "revert_to_survey", "revert_to_version")

        self.db.ensure_initialized()
        with self.db.read_tx() as conn:
            assert conn is not None
            plot_row = conn.execute("SELECT * FROM plots WHERE id = ? AND status != 'voided'", (plot_id,)).fetchone()
            if plot_row is None:
                raise AgriStorageError("农场不存在", code="plot_not_found", status=404)

            if season_id:
                s_row = conn.execute("SELECT * FROM seasons WHERE id = ? AND status != 'voided'", (season_id,)).fetchone()
                if s_row is None or s_row["plot_id"] != plot_id:
                    raise AgriStorageError("作季不存在或不属于该农场", code="season_not_found", status=404)
                if s_row["status"] in ("locked", "archived"):
                    raise AgriStorageError("作季已封存，禁止修改田块绑定或边界", code="season_locked", status=409)

            ph = ",".join("?" for _ in targets)
            t_rows = conn.execute(
                f"""
                SELECT p.*, pv.version_id, pv.version_no, pv.geom_wkb, pv.geom_sha256,
                       pv.geom_area_m2, pv.geom_area_mu, pv.qa_flag, pv.coord_source_grade, pv.drift_from_base_m
                FROM parcels p
                JOIN parcel_versions pv ON pv.version_id = p.current_version_id
                WHERE p.plot_id = ? AND p.parcel_uid IN ({ph})
                """,
                [plot_id, *targets],
            ).fetchall()
            if len(t_rows) != len(set(targets)):
                raise AgriStorageError("部分目标 parcel_uid 不存在或不属于该农场", code="parcel_not_found", status=404)
            target_map = {r["parcel_uid"]: dict(r) for r in t_rows}

            all_active_rows = []
            season_roles: dict[str, str] = {}
            if needs_overlap_check:
                all_active_rows = conn.execute(
                    """
                    SELECT p.parcel_uid, p.default_role, pv.version_id, pv.geom_wkb, pv.qa_flag
                    FROM parcels p
                    JOIN parcel_versions pv ON pv.version_id = p.current_version_id
                    WHERE p.plot_id = ? AND p.lifecycle_status = 'active'
                    """,
                    (plot_id,),
                ).fetchall()
                if season_id:
                    sp_rows = conn.execute(
                        "SELECT parcel_uid, membership_role FROM season_parcels WHERE season_id = ? AND superseded_at IS NULL",
                        (season_id,),
                    ).fetchall()
                    season_roles = {r["parcel_uid"]: r["membership_role"] for r in sp_rows}

            base_versions: dict[str, bytes] = {}
            if needs_base_versions:
                base_ids = [r["base_survey_version_id"] for r in t_rows if r["base_survey_version_id"]]
                if base_ids:
                    bph = ",".join("?" for _ in base_ids)
                    for brow in conn.execute(f"SELECT version_id, geom_wkb FROM parcel_versions WHERE version_id IN ({bph})", base_ids):
                        base_versions[brow["version_id"]] = bytes(brow["geom_wkb"])

            revert_target_version: dict[str, Any] | None = None
            if action == "revert_to_version":
                if len(targets) != 1:
                    raise AgriStorageError("恢复历史版本一次仅限 1 块田", code="single_target_required")
                req_vid = str(payload.get("version_id") or "").strip()
                if not req_vid:
                    raise AgriStorageError("请指定要恢复的目标版本 version_id", code="missing_version_id")
                v_row = conn.execute(
                    "SELECT * FROM parcel_versions WHERE version_id = ? AND parcel_uid = ?",
                    (req_vid, targets[0]),
                ).fetchone()
                if v_row is None:
                    raise AgriStorageError("指定的历史版本不存在或不属于该田块", code="version_not_found", status=404)
                revert_target_version = dict(v_row)

        warnings: list[dict[str, Any]] = []
        operations: list[dict[str, Any]] = []
        blocking_reasons: list[str] = []
        overlap_highlights: list[dict[str, Any]] = []

        # Build simulated geometry/role map only when overlap check is needed
        if needs_overlap_check and all_active_rows:
            active_wkbs = np.array([bytes(r["geom_wkb"]) for r in all_active_rows], dtype=object)
            sim_polys: dict[str, Polygon] = dict(zip(
                [r["parcel_uid"] for r in all_active_rows],
                shapely.from_wkb(active_wkbs),
            ))
            sim_roles: dict[str, str] = {
                r["parcel_uid"]: season_roles.get(r["parcel_uid"], r["default_role"])
                for r in all_active_rows
            }
        else:
            sim_polys = {}
            sim_roles = {}

        if action == "set_status":
            assert new_role is not None
            for uid in targets:
                t = target_map[uid]
                if t["lifecycle_status"] != "active":
                    raise AgriStorageError(f"田块 {t['name']} 非活跃状态，无法切换角色", code="parcel_inactive", status=409)
                if new_role == "confirmed" and t["qa_flag"] != "ok":
                    raise AgriStorageError(
                        f"田块 {t['name']} 处于碎面隔离状态（{t['geom_area_m2']:.4f} m² < 10 m²），禁止设为实种！",
                        code="sliver_confirm_forbidden",
                        status=400,
                    )
                sim_roles[uid] = new_role
                operations.append({
                    "op": "set_status",
                    "parcel_uid": uid,
                    "version_id": t["version_id"],
                    "expected_revision_no": int(t["revision_no"]),
                    "membership_role": new_role,
                    "snapshot_area_mu": float(t["geom_area_mu"]),
                })

        elif action == "rename":
            if len(targets) != 1:
                raise AgriStorageError("改名操作一次仅限 1 块田", code="single_target_required")
            uid = targets[0]
            t = target_map[uid]
            new_name = str(payload.get("name") or "").strip()
            if not new_name or len(new_name) > 120:
                raise AgriStorageError("田块名称不能为空且不超过 120 字符", code="invalid_name")
            exp_rev = payload.get("expected_revision_no")
            if exp_rev is not None and int(exp_rev) != int(t["revision_no"]):
                raise AgriStorageError("田块元数据版本已变化，请刷新后重试", code="occ_conflict", status=409)
            operations.append({
                "op": "rename",
                "parcel_uid": uid,
                "expected_revision_no": int(t["revision_no"]),
                "old_name": t["name"],
                "new_name": new_name,
            })

        elif action == "archive":
            for uid in targets:
                t = target_map[uid]
                sim_roles.pop(uid, None)
                sim_polys.pop(uid, None)
                operations.append({
                    "op": "retire",
                    "parcel_uid": uid,
                    "version_id": t["version_id"],
                    "expected_revision_no": int(t["revision_no"]),
                    "name": t["name"],
                })

        elif action in ("update_geometry", "update_amap_vertices", "clip_overlap"):
            if len(targets) != 1:
                raise AgriStorageError("单块几何编辑一次仅限 1 个 parcel_uid", code="single_target_required")
            uid = targets[0]
            t = target_map[uid]
            exp_ver = payload.get("expected_version_no")
            if exp_ver is not None and int(exp_ver) != int(t["version_no"]):
                raise AgriStorageError("田块几何版本已变化，请刷新地图后重新编辑", code="occ_conflict", status=409)

            cur_poly = shapely.from_wkb(bytes(t["geom_wkb"]))
            is_amap = action == "update_amap_vertices" or payload.get("editor_crs") == "GCJ02"
            if is_amap and not payload.get("amap_risk_confirmed"):
                raise AgriStorageError(
                    "高德 GCJ-02 降级编辑必须先经过二次偏移风险确认（amap_risk_confirmed=True）",
                    code="amap_confirmation_required",
                    status=400,
                )

            preserved_exact: set[tuple[float, float]] | None = None
            if action == "update_amap_vertices":
                vertex_deltas = payload.get("vertex_deltas")
                if not isinstance(vertex_deltas, list) or not vertex_deltas:
                    raise AgriStorageError("高德增量编辑必须提供 vertex_deltas", code="missing_vertex_deltas")
                orig_ring = [(float(x), float(y)) for x, y in cur_poly.exterior.coords]
                moved_indices = {int(op["index"]) for op in vertex_deltas if op.get("op") in ("move", "delete")}
                preserved_exact = {pt for idx, pt in enumerate(orig_ring[:-1]) if idx not in moved_indices}
                new_ext_ring = apply_gcj02_vertex_delta(orig_ring, vertex_deltas)
                holes = [list(ring.coords) for ring in cur_poly.interiors]
                cleaned = clean_parcel_geometry(
                    Polygon(new_ext_ring, holes),
                    already_wgs84=True,
                    preserved_exact_vertices=preserved_exact,
                )
                grade = "gcj02_approx_edit"
                chg_src = "web_amap_edit"
            elif action == "clip_overlap":
                # Single-sided ST_Difference against active confirmed neighbors (NEVER mutates neighbors!)
                raw_geom = payload.get("geometry")
                target_for_clip = clean_parcel_geometry(raw_geom, already_wgs84=True).geom if raw_geom else cur_poly
                neighbor_polys = [
                    poly for n_uid, poly in sim_polys.items()
                    if n_uid != uid and sim_roles.get(n_uid) == "confirmed"
                ]
                cleaned = clip_polygon_against_neighbors(target_for_clip, neighbor_polys)
                grade = "gcj02_approx_edit" if is_amap else "web_wgs84_edit"
                chg_src = "web_amap_edit" if is_amap else "web_wgs84_edit"
            else:
                raw_geom = payload.get("geometry")
                if not raw_geom:
                    raise AgriStorageError("缺少编辑后的 geometry", code="missing_geometry")
                cleaned = clean_parcel_geometry(raw_geom, already_wgs84=True)
                grade = "gcj02_approx_edit" if is_amap else str(payload.get("coord_source_grade") or "web_wgs84_edit")
                chg_src = "web_amap_edit" if is_amap else "web_wgs84_edit"

            if cleaned.qa_flag == "sliver_quarantined":
                raise AgriStorageError("编辑后田块面积小于 10 m²，禁止保存退化碎面", code="sliver_edit_rejected")

            drift_m = None
            base_vid = t["base_survey_version_id"]
            if base_vid and base_vid in base_versions:
                base_poly = shapely.from_wkb(base_versions[base_vid])
                drift_m = round(compute_metric_hausdorff_m(base_poly, cleaned.geom), 3)
                base_area_m2, _ = compute_geodesic_area_perimeter(base_poly)
                area_drift_pct = abs(cleaned.area_m2 - base_area_m2) / max(base_area_m2, 1.0) * 100.0
                if drift_m > 15.0 or area_drift_pct > 10.0:
                    warnings.append({
                        "code": "amap_drift_exceeded",
                        "message": (
                            f"相对于原始实测边界累积最大偏移 {drift_m:.2f} m（面积漂移 {area_drift_pct:.2f}%），"
                            "已超过 15 m / 10% 安全阈值，请确认是否继续保存近似边界！"
                        ),
                        "drift_from_base_m": drift_m,
                        "area_drift_pct": round(area_drift_pct, 2),
                    })

            sim_polys[uid] = cleaned.geom
            operations.append({
                "op": "update_geometry",
                "parcel_uid": uid,
                "base_version_id": t["version_id"],
                "expected_version_no": int(t["version_no"]),
                "expected_revision_no": int(t["revision_no"]),
                "name": t["name"],
                "geom_wkb_b64": base64.b64encode(cleaned.geom_wkb).decode("ascii"),
                "geom_sha256": cleaned.geom_sha256,
                "bbox": list(cleaned.bbox),
                "area_m2": cleaned.area_m2,
                "area_mu": cleaned.area_mu,
                "vertex_count": cleaned.vertex_count,
                "qa_flag": cleaned.qa_flag,
                "coord_source_grade": grade,
                "change_source": chg_src,
                "drift_from_base_m": drift_m,
                "membership_role": sim_roles.get(uid, t["default_role"]),
                "change_reason": payload.get("change_reason"),
            })

        elif action == "revert_to_survey":
            if len(targets) != 1:
                raise AgriStorageError("回退实测版一次仅限 1 块田", code="single_target_required")
            uid = targets[0]
            t = target_map[uid]
            base_vid = t["base_survey_version_id"]
            if not base_vid or base_vid not in base_versions:
                raise AgriStorageError("该田块无原始实测基准版本（base_survey_version_id 为空），无法回退", code="no_survey_base", status=400)
            base_poly = shapely.from_wkb(base_versions[base_vid])
            cleaned = clean_parcel_geometry(base_poly, already_wgs84=True)
            sim_polys[uid] = cleaned.geom
            operations.append({
                "op": "update_geometry",
                "parcel_uid": uid,
                "base_version_id": t["version_id"],
                "reverted_from_survey_version_id": base_vid,
                "expected_version_no": int(t["version_no"]),
                "expected_revision_no": int(t["revision_no"]),
                "name": t["name"],
                "geom_wkb_b64": base64.b64encode(cleaned.geom_wkb).decode("ascii"),
                "geom_sha256": cleaned.geom_sha256,
                "bbox": list(cleaned.bbox),
                "area_m2": cleaned.area_m2,
                "area_mu": cleaned.area_mu,
                "vertex_count": cleaned.vertex_count,
                "qa_flag": "ok",
                "coord_source_grade": "survey_wgs84",
                "change_source": "revert_to_survey",
                "drift_from_base_m": 0.0,
                "membership_role": sim_roles.get(uid, t["default_role"]),
                "change_reason": payload.get("change_reason") or "一键回退至原始实测 WGS-84 边界",
            })

        elif action == "revert_to_version":
            assert revert_target_version is not None
            uid = targets[0]
            t = target_map[uid]
            if revert_target_version["version_id"] == t["version_id"]:
                raise AgriStorageError("当前已是该历史版本，无需恢复", code="already_current_version", status=400)
            rev_poly = shapely.from_wkb(bytes(revert_target_version["geom_wkb"]))
            cleaned = clean_parcel_geometry(rev_poly, already_wgs84=True)
            drift_m = None
            base_vid = t["base_survey_version_id"]
            if base_vid and base_vid in base_versions:
                base_poly = shapely.from_wkb(base_versions[base_vid])
                drift_m = round(compute_metric_hausdorff_m(base_poly, cleaned.geom), 3)
            sim_polys[uid] = cleaned.geom
            operations.append({
                "op": "update_geometry",
                "parcel_uid": uid,
                "base_version_id": t["version_id"],
                "expected_version_no": int(t["version_no"]),
                "expected_revision_no": int(t["revision_no"]),
                "name": t["name"],
                "geom_wkb_b64": base64.b64encode(cleaned.geom_wkb).decode("ascii"),
                "geom_sha256": cleaned.geom_sha256,
                "bbox": list(cleaned.bbox),
                "area_m2": cleaned.area_m2,
                "area_mu": cleaned.area_mu,
                "vertex_count": cleaned.vertex_count,
                "qa_flag": cleaned.qa_flag,
                "coord_source_grade": str(revert_target_version.get("coord_source_grade") or "web_wgs84_edit"),
                "change_source": (
                    "revert_to_survey"
                    if (base_vid and revert_target_version["version_id"] == base_vid)
                    else "web_wgs84_edit"
                ),
                "drift_from_base_m": drift_m,
                "membership_role": sim_roles.get(uid, t["default_role"]),
                "change_reason": payload.get("change_reason") or f"恢复至第 {revert_target_version['version_no']} 版边界",
            })

        elif action == "split":
            if len(targets) != 1:
                raise AgriStorageError("拆分操作必须指定单个父田块", code="single_target_required")
            uid = targets[0]
            t = target_map[uid]
            exp_ver = payload.get("expected_version_no")
            if exp_ver is not None and int(exp_ver) != int(t["version_no"]):
                raise AgriStorageError("父田块几何版本已变化，请刷新后重新拆分", code="occ_conflict", status=409)
            cut_line = payload.get("cut_line")
            if not isinstance(cut_line, list) or len(cut_line) < 2:
                raise AgriStorageError("必须提供至少 2 个坐标点的拆分切线 cut_line", code="invalid_cut_line")
            is_amap = payload.get("editor_crs") == "GCJ02"
            if is_amap:
                if not payload.get("amap_risk_confirmed"):
                    raise AgriStorageError("高德底图拆分须确认偏移风险", code="amap_confirmation_required")
                cut_line = [list(gcj02_to_wgs84(float(pt[0]), float(pt[1]))) for pt in cut_line]
            parent_poly = shapely.from_wkb(bytes(t["geom_wkb"]))
            children = split_polygon_by_line(parent_poly, cut_line)
            role = sim_roles.get(uid, t["default_role"])
            grade = "gcj02_approx_edit" if is_amap else ("survey_wgs84" if t["coord_source_grade"] == "survey_wgs84" else "web_wgs84_edit")
            sim_polys.pop(uid, None)
            sim_roles.pop(uid, None)
            child_entries = []
            for idx, ch in enumerate(children, start=1):
                new_uid = f"pcl_{uuid.uuid4().hex[:16]}"
                sim_polys[new_uid] = ch.geom
                sim_roles[new_uid] = role
                child_entries.append({
                    "new_parcel_uid": new_uid,
                    "name": f"{t['name']}-{idx}",
                    "geom_wkb_b64": base64.b64encode(ch.geom_wkb).decode("ascii"),
                    "geom_sha256": ch.geom_sha256,
                    "bbox": list(ch.bbox),
                    "area_m2": ch.area_m2,
                    "area_mu": ch.area_mu,
                    "vertex_count": ch.vertex_count,
                    "qa_flag": ch.qa_flag,
                    "membership_role": role,
                    "coord_source_grade": grade,
                    "geojson": ch.to_geojson_geometry(),
                })
            operations.append({
                "op": "split",
                "parent_parcel_uid": uid,
                "parent_version_id": t["version_id"],
                "parent_version_no": int(t["version_no"]),
                "children": child_entries,
            })

        elif action == "merge":
            if len(targets) < 2:
                raise AgriStorageError("合并至少需要 2 块田", code="merge_requires_multiple")
            polys = [shapely.from_wkb(bytes(target_map[u]["geom_wkb"])) for u in targets]
            merged_clean = merge_adjacent_polygons(polys)
            roles = {sim_roles.get(u, target_map[u]["default_role"]) for u in targets}
            merged_role = "confirmed" if "confirmed" in roles else ("candidate" if "candidate" in roles else "excluded")
            grades = {target_map[u]["coord_source_grade"] for u in targets}
            merged_grade = "gcj02_approx_edit" if any(g.startswith("gcj02_") for g in grades) else "web_wgs84_edit"
            for u in targets:
                sim_polys.pop(u, None)
                sim_roles.pop(u, None)
            new_uid = f"pcl_{uuid.uuid4().hex[:16]}"
            sim_polys[new_uid] = merged_clean.geom
            sim_roles[new_uid] = merged_role
            new_name = str(payload.get("name") or f"{target_map[targets[0]]['name']}-合并")[:120]
            operations.append({
                "op": "merge",
                "parent_parcel_uids": list(targets),
                "parent_version_ids": [target_map[u]["version_id"] for u in targets],
                "child": {
                    "new_parcel_uid": new_uid,
                    "name": new_name,
                    "geom_wkb_b64": base64.b64encode(merged_clean.geom_wkb).decode("ascii"),
                    "geom_sha256": merged_clean.geom_sha256,
                    "bbox": list(merged_clean.bbox),
                    "area_m2": merged_clean.area_m2,
                    "area_mu": merged_clean.area_mu,
                    "vertex_count": merged_clean.vertex_count,
                    "qa_flag": merged_clean.qa_flag,
                    "membership_role": merged_role,
                    "coord_source_grade": merged_grade,
                    "geojson": merged_clean.to_geojson_geometry(),
                },
            })

        # Final simulated confirmed overlap check
        if needs_overlap_check:
            conf_uids = [u for u, r in sim_roles.items() if r == "confirmed" and u in sim_polys]
            conf_geoms = [sim_polys[u] for u in conf_uids]
            confirmed_overlaps = detect_pairwise_overlaps(conf_geoms, conf_uids)
            if confirmed_overlaps["blocking_pairs_count"] > 0:
                overlap_highlights = [p for p in confirmed_overlaps["pairs"] if p["blocking"]]
                blocking_reasons.append(
                    f"实种（confirmed）田块间存在 {confirmed_overlaps['blocking_pairs_count']} 对交叠 >1.0 m²，"
                    "禁止直接提交；可排除冲突块或执行单向沿邻块边界裁剪预演"
                )
        else:
            confirmed_overlaps = {"pairs": [], "total_overlap_m2": 0.0, "total_overlap_mu": 0.0, "blocking_pairs_count": 0}

        can_commit = len(blocking_reasons) == 0
        requires_warning_ack = any(w["code"] == "amap_drift_exceeded" for w in warnings)

        plan_id = f"splan_{uuid.uuid4().hex}"
        plan_doc = {
            "plan_id": plan_id,
            "kind": "spatial_edit",
            "action": action,
            "direction": "web_edit",
            "session_id": session_id,
            "plot_id": plot_id,
            "season_id": season_id,
            "targets": list(targets),
            "operations": operations,
            "warnings": warnings,
            "requires_warning_ack": requires_warning_ack,
            "confirmed_overlaps": confirmed_overlaps,
            "overlap_highlights": overlap_highlights,
            "can_commit": can_commit,
            "blocking_reasons": blocking_reasons,
        }
        plan_doc["digest"] = sha256_hex(canonical_json({
            "plan_id": plan_id,
            "action": action,
            "plot_id": plot_id,
            "season_id": season_id,
            "operations": operations,
            "can_commit": can_commit,
        }).encode("utf-8"))
        return plan_doc

    # ------------------------------------------------------------------
    # Atomic Spatial Plan Commit (6-state plan_id + digest idempotency)
    # ------------------------------------------------------------------

    def commit_plan(
        self,
        plan: dict[str, Any],
        *,
        expected_digest: str,
        acknowledge_warnings: bool = False,
        confirmation_token: str | None = None,
    ) -> dict[str, Any]:
        plan_id = str(plan.get("plan_id") or "").strip()
        if not plan_id:
            raise AgriStorageError("缺少 plan_id", code="missing_plan_id")

        # 1. Pre-check existing commit_batches for 6-state idempotency
        with self.db.read_tx() as rconn:
            if rconn is not None:
                existing = rconn.execute(
                    "SELECT * FROM commit_batches WHERE plan_id = ?",
                    (plan_id,),
                ).fetchone()
                if existing is not None:
                    if existing["plan_digest"] != expected_digest:
                        raise AgriStorageError(
                            "plan_id 已存在但摘要（digest）不一致，拒绝重放",
                            code="plan_digest_mismatch",
                            status=409,
                        )
                    if existing["reverted_at"] is not None:
                        raise AgriStorageError(
                            "该空间计划已被回滚，禁止重复自动提交，请重新发起预演",
                            code="plan_already_reverted",
                            status=409,
                        )
                    return {**json.loads(existing["receipt_json"]), "idempotent_replay": True}

        if plan.get("digest") != expected_digest:
            raise AgriStorageError("计划摘要已失效或不匹配，请重新预演", code="plan_digest_mismatch", status=409)
        if not plan.get("can_commit", False):
            reasons = "；".join(plan.get("blocking_reasons") or ["存在阻断性空间冲突"])
            raise AgriStorageError(f"空间计划包含阻断性冲突，禁止提交：{reasons}", code="plan_blocked", status=409)
        if plan.get("requires_warning_ack") and not acknowledge_warnings:
            raise AgriStorageError(
                "空间计划包含高风险告警（如漂移超限、拆并血缘或小图斑），须显式确认 acknowledge_warnings=True",
                code="warning_acknowledgement_required",
                status=409,
            )

        is_heavy_batch = (
            plan.get("kind") == "spatial_import"
            or plan.get("action") in ("split", "merge", "archive")
            or len(plan.get("operations") or []) > 5
        )
        durability = "full_with_backup" if is_heavy_batch else "normal"
        plot_id = plan["plot_id"]
        season_id = plan.get("season_id")
        session_id = plan.get("session_id")
        conf_digest = sha256_hex(str(confirmation_token).encode("utf-8")) if confirmation_token else None

        with self.db.write_tx(durability=durability, reason=f"spatial_{plan.get('action') or plan.get('direction')}") as conn:
            # Double-check idempotency under write lock
            existing = conn.execute("SELECT * FROM commit_batches WHERE plan_id = ?", (plan_id,)).fetchone()
            if existing is not None:
                if existing["plan_digest"] != expected_digest:
                    raise AgriStorageError("plan_id 摘要冲突", code="plan_digest_mismatch", status=409)
                if existing["reverted_at"] is not None:
                    raise AgriStorageError("该空间计划已回滚", code="plan_already_reverted", status=409)
                return {**json.loads(existing["receipt_json"]), "idempotent_replay": True}

            if season_id:
                s_row = conn.execute("SELECT status FROM seasons WHERE id = ?", (season_id,)).fetchone()
                if s_row is None or s_row["status"] in ("locked", "archived", "voided"):
                    raise AgriStorageError("目标作季不存在或已封存", code="season_locked", status=409)

            now = utc_now_iso()
            now_ts = time.time()
            commit_id = f"cbat_{uuid.uuid4().hex}"
            batch_id = f"ssync_{uuid.uuid4().hex}"

            conn.execute(
                """
                INSERT INTO commit_batches(
                    commit_id, session_id, plan_id, plan_digest, confirmation_digest,
                    kind, plot_id, season_id, summary, receipt_json, created_at, created_ts
                ) VALUES (?, ?, ?, ?, ?, 'spatial_sync', ?, ?, ?, '{}', ?, ?)
                """,
                (
                    commit_id,
                    session_id,
                    plan_id,
                    expected_digest,
                    conf_digest,
                    plot_id,
                    season_id,
                    f"空间变更：{plan.get('action') or plan.get('direction')}",
                    now,
                    now_ts,
                ),
            )

            conn.execute(
                """
                INSERT INTO spatial_sync_batches(
                    batch_id, commit_id, session_id, direction, plot_id, season_id,
                    sync_mode, source_file_sha256, diff_summary_json, status, created_at, created_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'committed', ?, ?)
                """,
                (
                    batch_id,
                    commit_id,
                    session_id,
                    plan.get("direction", "web_edit"),
                    plot_id,
                    season_id,
                    plan.get("sync_mode", "upsert_only"),
                    plan.get("source_file_sha256"),
                    canonical_json(plan.get("diff_summary") or {"action": plan.get("action")}),
                    now,
                    now_ts,
                ),
            )

            affected_uids: list[str] = []
            for op in plan.get("operations") or []:
                kind = op["op"]
                if kind == "insert":
                    uid = self._exec_insert_parcel(conn, commit_id, batch_id, plot_id, season_id, op, now)
                    affected_uids.append(uid)
                elif kind == "update_geometry":
                    uid = self._exec_update_parcel_geom(conn, commit_id, batch_id, plot_id, season_id, op, now)
                    affected_uids.append(uid)
                elif kind == "unchanged":
                    if op.get("name_changed"):
                        self._exec_rename_parcel(conn, commit_id, op["parcel_uid"], op["revision_no"], op["name"], now)
                    if season_id:
                        self._upsert_season_binding(
                            conn, commit_id, season_id, plot_id, op["parcel_uid"],
                            op["version_id"], op["membership_role"], float(op["area_mu"]), now,
                        )
                    affected_uids.append(op["parcel_uid"])
                elif kind == "set_status":
                    self._exec_set_status(conn, commit_id, plot_id, season_id, op, now)
                    affected_uids.append(op["parcel_uid"])
                elif kind == "rename":
                    self._exec_rename_parcel(conn, commit_id, op["parcel_uid"], op["expected_revision_no"], op["new_name"], now)
                    affected_uids.append(op["parcel_uid"])
                elif kind == "retire":
                    self._exec_retire_parcel(conn, commit_id, batch_id, season_id, op, now)
                    affected_uids.append(op["parcel_uid"])
                elif kind == "split":
                    new_uids = self._exec_split_parcel(conn, commit_id, batch_id, plot_id, season_id, op, now)
                    affected_uids.extend(new_uids)
                elif kind == "merge":
                    new_uid = self._exec_merge_parcels(conn, commit_id, batch_id, plot_id, season_id, op, now)
                    affected_uids.append(new_uid)

            # In-transaction final confirmed overlap re-verification (prevents TOCTOU concurrent confirm collisions!)
            ops_list = plan.get("operations") or []
            needs_tx_overlap_check = any(
                not (o["op"] in ("rename", "retire") or (o["op"] == "set_status" and o.get("membership_role") != "confirmed"))
                for o in ops_list
            )
            if needs_tx_overlap_check:
                self._verify_no_confirmed_overlaps_in_tx(conn, plot_id, season_id)

            receipt = {
                "status": "committed",
                "commit_id": commit_id,
                "batch_id": batch_id,
                "plan_id": plan_id,
                "plot_id": plot_id,
                "season_id": season_id,
                "affected_parcel_count": len(affected_uids),
                "affected_parcel_uids": affected_uids[:200],
                "committed_at": now,
            }
            conn.execute(
                "UPDATE commit_batches SET receipt_json = ? WHERE commit_id = ?",
                (canonical_json(receipt), commit_id),
            )
            needs_env_sync = any(o["op"] != "rename" for o in ops_list)
            open_sids = (
                []
                if not needs_env_sync
                else (
                    [season_id]
                    if season_id
                    else [
                        str(r["id"])
                        for r in conn.execute(
                            "SELECT id FROM seasons WHERE plot_id = ? AND status = 'open'",
                            (plot_id,),
                        ).fetchall()
                    ]
                )
            )

        from . import env_sync
        for target_sid in open_sids:
            env_sync.schedule(self.db, target_sid)
        return receipt

    def _verify_no_confirmed_overlaps_in_tx(self, conn: Any, plot_id: str, season_id: str | None) -> None:
        if season_id:
            rows = conn.execute(
                """
                SELECT sp.parcel_uid, pv.geom_wkb
                FROM season_parcels sp
                JOIN parcel_versions pv ON pv.version_id = sp.parcel_version_id
                WHERE sp.season_id = ? AND sp.superseded_at IS NULL AND sp.membership_role = 'confirmed'
                """,
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT p.parcel_uid, pv.geom_wkb
                FROM parcels p
                JOIN parcel_versions pv ON pv.version_id = p.current_version_id
                WHERE p.plot_id = ? AND p.lifecycle_status = 'active' AND p.default_role = 'confirmed' AND pv.qa_flag = 'ok'
                """,
                (plot_id,),
            ).fetchall()

        if len(rows) < 2:
            return
        wkbs = np.array([bytes(r["geom_wkb"]) for r in rows], dtype=object)
        polys = list(shapely.from_wkb(wkbs))
        labels = [r["parcel_uid"] for r in rows]
        ov = detect_pairwise_overlaps(polys, labels, block_threshold_m2=CONFIRMED_OVERLAP_BLOCK_M2)
        if ov["blocking_pairs_count"] > 0:
            first = next(p for p in ov["pairs"] if p["blocking"])
            raise AgriStorageError(
                f"事务复核阻断：实种田块 {first['id_a']} 与 {first['id_b']} 存在 {first['overlap_m2']:.2f} m² 重叠（>1.0 m²）",
                code="confirmed_overlap_blocked",
                status=409,
                details={"overlaps": ov},
            )

    def _record_mutation(
        self,
        conn: Any,
        commit_id: str,
        table_name: str,
        entity_id: str,
        op: str,
        before_obj: dict[str, Any] | None,
        after_obj: dict[str, Any] | None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO commit_mutations(commit_id, table_name, entity_id, op, before_json, after_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                commit_id,
                table_name,
                entity_id,
                op,
                canonical_json(before_obj) if before_obj is not None else None,
                canonical_json(after_obj) if after_obj is not None else None,
            ),
        )

    def _exec_insert_parcel(
        self,
        conn: Any,
        commit_id: str,
        batch_id: str,
        plot_id: str,
        season_id: str | None,
        op: dict[str, Any],
        now: str,
    ) -> str:
        uid = op["new_parcel_uid"]
        vid = f"pver_{uuid.uuid4().hex}"
        wkb = base64.b64decode(op["geom_wkb_b64"])
        min_x, min_y, max_x, max_y = op["bbox"]
        grade = op["coord_source_grade"]
        base_survey_vid = vid if grade == "survey_wgs84" else None
        role = op["membership_role"]
        default_role = "excluded" if role == "excluded" else "candidate"
        props_str = canonical_json(op.get("properties") or {})

        conn.execute(
            """
            INSERT INTO parcels(
                parcel_uid, plot_id, parcel_code, name, current_version_id, base_survey_version_id,
                revision_no, default_role, lifecycle_status, source_dataset, source_fid, props_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, 'active', ?, ?, ?, ?, ?)
            """,
            (
                uid, plot_id, op.get("parcel_code"), op["name"], vid, base_survey_vid,
                default_role, op.get("source_dataset"), op.get("source_fid"), props_str, now, now,
            ),
        )
        conn.execute(
            """
            INSERT INTO parcel_versions(
                version_id, parcel_uid, version_no, geom_wkb, geom_sha256,
                min_x, max_x, min_y, max_y, geom_area_m2, vertex_count,
                coord_source_grade, qa_flag, drift_from_base_m,
                valid_from, valid_to, change_source, change_reason, batch_id
            ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'import', NULL, ?)
            """,
            (
                vid, uid, wkb, op["geom_sha256"],
                min_x, max_x, min_y, max_y, float(op["area_m2"]), int(op["vertex_count"]),
                grade, op["qa_flag"], 0.0 if base_survey_vid else None, now, batch_id,
            ),
        )
        after_p = dict(conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (uid,)).fetchone())
        self._record_mutation(conn, commit_id, "parcels", uid, "insert", None, after_p)

        if season_id:
            self._upsert_season_binding(
                conn, commit_id, season_id, plot_id, uid, vid, role, float(op["area_mu"]), now,
            )
        elif role == "confirmed" and op["qa_flag"] == "ok":
            # Farm-level default remains candidate/excluded per contract; open seasons bind confirmed explicitly
            pass
        return uid

    def _exec_update_parcel_geom(
        self,
        conn: Any,
        commit_id: str,
        batch_id: str,
        plot_id: str,
        season_id: str | None,
        op: dict[str, Any],
        now: str,
    ) -> str:
        uid = op["parcel_uid"]
        before_p = conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (uid,)).fetchone()
        if before_p is None:
            raise AgriStorageError("目标田块不存在", code="parcel_not_found", status=404)
        cur_v = conn.execute("SELECT * FROM parcel_versions WHERE version_id = ?", (before_p["current_version_id"],)).fetchone()
        if int(cur_v["version_no"]) != int(op["expected_version_no"]):
            raise AgriStorageError("并发修改冲突：田块几何版本已变化", code="plan_stale_version", status=409)

        new_ver_no = int(cur_v["version_no"]) + 1
        new_vid = f"pver_{uuid.uuid4().hex}"
        wkb = base64.b64decode(op["geom_wkb_b64"])
        min_x, min_y, max_x, max_y = op["bbox"]
        chg_src = op.get("change_source") or "external_checkin"

        # Close previous version (T2 allows valid_to NULL -> non-null)
        conn.execute("UPDATE parcel_versions SET valid_to = ? WHERE version_id = ?", (now, cur_v["version_id"]))
        conn.execute(
            """
            INSERT INTO parcel_versions(
                version_id, parcel_uid, version_no, geom_wkb, geom_sha256,
                min_x, max_x, min_y, max_y, geom_area_m2, vertex_count,
                coord_source_grade, qa_flag, drift_from_base_m,
                valid_from, valid_to, change_source, change_reason, batch_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
            """,
            (
                new_vid, uid, new_ver_no, wkb, op["geom_sha256"],
                min_x, max_x, min_y, max_y, float(op["area_m2"]), int(op["vertex_count"]),
                op["coord_source_grade"], op["qa_flag"], op.get("drift_from_base_m"),
                now, chg_src, op.get("change_reason"), batch_id,
            ),
        )

        base_survey_vid = before_p["base_survey_version_id"]
        if base_survey_vid is None and op["coord_source_grade"] == "survey_wgs84":
            base_survey_vid = new_vid

        new_rev = int(before_p["revision_no"]) + 1
        conn.execute(
            """
            UPDATE parcels
            SET name = ?, current_version_id = ?, base_survey_version_id = ?, revision_no = ?, updated_at = ?
            WHERE parcel_uid = ?
            """,
            (op.get("name") or before_p["name"], new_vid, base_survey_vid, new_rev, now, uid),
        )

        rel_type = "revert" if chg_src == "revert_to_survey" else "edit"
        conn.execute(
            """
            INSERT INTO parcel_lineage(lineage_id, from_version_id, to_version_id, relation_type, batch_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (f"plin_{uuid.uuid4().hex}", cur_v["version_id"], new_vid, rel_type, batch_id, now),
        )

        after_p = dict(conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (uid,)).fetchone())
        self._record_mutation(conn, commit_id, "parcels", uid, "update", dict(before_p), after_p)

        if season_id:
            self._upsert_season_binding(
                conn, commit_id, season_id, plot_id, uid, new_vid,
                op["membership_role"], float(op["area_mu"]), now,
            )
        return uid

    def _exec_rename_parcel(
        self,
        conn: Any,
        commit_id: str,
        parcel_uid: str,
        expected_revision_no: int,
        new_name: str,
        now: str,
    ) -> None:
        before_p = conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (parcel_uid,)).fetchone()
        if before_p is None:
            raise AgriStorageError("田块不存在", code="parcel_not_found", status=404)
        if int(before_p["revision_no"]) != int(expected_revision_no):
            raise AgriStorageError("田块元数据版本冲突", code="plan_stale_version", status=409)
        conn.execute(
            "UPDATE parcels SET name = ?, revision_no = ?, updated_at = ? WHERE parcel_uid = ?",
            (new_name, int(before_p["revision_no"]) + 1, now, parcel_uid),
        )
        after_p = dict(conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (parcel_uid,)).fetchone())
        self._record_mutation(conn, commit_id, "parcels", parcel_uid, "update", dict(before_p), after_p)

    def _exec_set_status(
        self,
        conn: Any,
        commit_id: str,
        plot_id: str,
        season_id: str | None,
        op: dict[str, Any],
        now: str,
    ) -> None:
        uid = op["parcel_uid"]
        role = op["membership_role"]
        if season_id:
            self._upsert_season_binding(
                conn, commit_id, season_id, plot_id, uid, op["version_id"],
                role, float(op["snapshot_area_mu"]), now,
            )
        else:
            if role == "confirmed":
                raise AgriStorageError("实种（confirmed）状态必须绑定到具体作季（season_id）", code="season_required_for_confirm")
            before_p = conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (uid,)).fetchone()
            if int(before_p["revision_no"]) != int(op["expected_revision_no"]):
                raise AgriStorageError("田块元数据版本冲突", code="plan_stale_version", status=409)
            conn.execute(
                "UPDATE parcels SET default_role = ?, revision_no = ?, updated_at = ? WHERE parcel_uid = ?",
                (role, int(before_p["revision_no"]) + 1, now, uid),
            )
            after_p = dict(conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (uid,)).fetchone())
            self._record_mutation(conn, commit_id, "parcels", uid, "update", dict(before_p), after_p)

    def _exec_retire_parcel(
        self,
        conn: Any,
        commit_id: str,
        batch_id: str,
        season_id: str | None,
        op: dict[str, Any],
        now: str,
    ) -> None:
        uid = op["parcel_uid"]
        before_p = conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (uid,)).fetchone()
        if before_p is None:
            return
        conn.execute(
            "UPDATE parcels SET lifecycle_status = 'retired', revision_no = ?, updated_at = ? WHERE parcel_uid = ?",
            (int(before_p["revision_no"]) + 1, now, uid),
        )
        after_p = dict(conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (uid,)).fetchone())
        self._record_mutation(conn, commit_id, "parcels", uid, "void", dict(before_p), after_p)
        if season_id:
            cur_sp = conn.execute(
                "SELECT * FROM season_parcels WHERE season_id = ? AND parcel_uid = ? AND superseded_at IS NULL",
                (season_id, uid),
            ).fetchone()
            if cur_sp is not None:
                conn.execute(
                    "UPDATE season_parcels SET superseded_at = ? WHERE season_parcel_id = ?",
                    (now, cur_sp["season_parcel_id"]),
                )
                after_sp = dict(conn.execute("SELECT * FROM season_parcels WHERE season_parcel_id = ?", (cur_sp["season_parcel_id"],)).fetchone())
                self._record_mutation(conn, commit_id, "season_parcels", cur_sp["season_parcel_id"], "supersede_binding", dict(cur_sp), after_sp)

    def _exec_split_parcel(
        self,
        conn: Any,
        commit_id: str,
        batch_id: str,
        plot_id: str,
        season_id: str | None,
        op: dict[str, Any],
        now: str,
    ) -> list[str]:
        p_uid = op["parent_parcel_uid"]
        before_p = conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (p_uid,)).fetchone()
        if before_p is None or before_p["lifecycle_status"] != "active":
            raise AgriStorageError("待拆分父田块不存在或已非活跃状态", code="plan_stale_version", status=409)
        parent_vid = before_p["current_version_id"]
        if parent_vid != op["parent_version_id"]:
            raise AgriStorageError("待拆分父田块版本已变化", code="plan_stale_version", status=409)

        conn.execute(
            "UPDATE parcels SET lifecycle_status = 'split', revision_no = ?, updated_at = ? WHERE parcel_uid = ?",
            (int(before_p["revision_no"]) + 1, now, p_uid),
        )
        after_p = dict(conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (p_uid,)).fetchone())
        self._record_mutation(conn, commit_id, "parcels", p_uid, "update", dict(before_p), after_p)

        if season_id:
            cur_sp = conn.execute(
                "SELECT * FROM season_parcels WHERE season_id = ? AND parcel_uid = ? AND superseded_at IS NULL",
                (season_id, p_uid),
            ).fetchone()
            if cur_sp is not None:
                conn.execute(
                    "UPDATE season_parcels SET superseded_at = ? WHERE season_parcel_id = ?",
                    (now, cur_sp["season_parcel_id"]),
                )
                after_sp = dict(conn.execute("SELECT * FROM season_parcels WHERE season_parcel_id = ?", (cur_sp["season_parcel_id"],)).fetchone())
                self._record_mutation(conn, commit_id, "season_parcels", cur_sp["season_parcel_id"], "supersede_binding", dict(cur_sp), after_sp)

        child_uids: list[str] = []
        for ch in op["children"]:
            c_uid = self._exec_insert_parcel(conn, commit_id, batch_id, plot_id, season_id, ch, now)
            c_vid = conn.execute("SELECT current_version_id FROM parcels WHERE parcel_uid = ?", (c_uid,)).fetchone()[0]
            conn.execute(
                """
                INSERT INTO parcel_lineage(lineage_id, from_version_id, to_version_id, relation_type, batch_id, created_at)
                VALUES (?, ?, ?, 'split', ?, ?)
                """,
                (f"plin_{uuid.uuid4().hex}", parent_vid, c_vid, batch_id, now),
            )
            child_uids.append(c_uid)
        return child_uids

    def _exec_merge_parcels(
        self,
        conn: Any,
        commit_id: str,
        batch_id: str,
        plot_id: str,
        season_id: str | None,
        op: dict[str, Any],
        now: str,
    ) -> str:
        parent_uids = op["parent_parcel_uids"]
        parent_vids = op["parent_version_ids"]
        for p_uid, exp_vid in zip(parent_uids, parent_vids):
            before_p = conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (p_uid,)).fetchone()
            if before_p is None or before_p["lifecycle_status"] != "active" or before_p["current_version_id"] != exp_vid:
                raise AgriStorageError("待合并父田块状态或版本已变化", code="plan_stale_version", status=409)
            conn.execute(
                "UPDATE parcels SET lifecycle_status = 'merged', revision_no = ?, updated_at = ? WHERE parcel_uid = ?",
                (int(before_p["revision_no"]) + 1, now, p_uid),
            )
            after_p = dict(conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (p_uid,)).fetchone())
            self._record_mutation(conn, commit_id, "parcels", p_uid, "update", dict(before_p), after_p)

            if season_id:
                cur_sp = conn.execute(
                    "SELECT * FROM season_parcels WHERE season_id = ? AND parcel_uid = ? AND superseded_at IS NULL",
                    (season_id, p_uid),
                ).fetchone()
                if cur_sp is not None:
                    conn.execute(
                        "UPDATE season_parcels SET superseded_at = ? WHERE season_parcel_id = ?",
                        (now, cur_sp["season_parcel_id"]),
                    )
                    after_sp = dict(conn.execute("SELECT * FROM season_parcels WHERE season_parcel_id = ?", (cur_sp["season_parcel_id"],)).fetchone())
                    self._record_mutation(conn, commit_id, "season_parcels", cur_sp["season_parcel_id"], "supersede_binding", dict(cur_sp), after_sp)

        ch = op["child"]
        new_uid = self._exec_insert_parcel(conn, commit_id, batch_id, plot_id, season_id, ch, now)
        new_vid = conn.execute("SELECT current_version_id FROM parcels WHERE parcel_uid = ?", (new_uid,)).fetchone()[0]
        for exp_vid in parent_vids:
            conn.execute(
                """
                INSERT INTO parcel_lineage(lineage_id, from_version_id, to_version_id, relation_type, batch_id, created_at)
                VALUES (?, ?, ?, 'merge', ?, ?)
                """,
                (f"plin_{uuid.uuid4().hex}", exp_vid, new_vid, batch_id, now),
            )
        return new_uid

    def _upsert_season_binding(
        self,
        conn: Any,
        commit_id: str,
        season_id: str,
        plot_id: str,
        parcel_uid: str,
        parcel_version_id: str,
        membership_role: str,
        snapshot_area_mu: float,
        now: str,
    ) -> str:
        """Append-only season_parcels binding update preserving historical event_parcels FKs."""
        cur = conn.execute(
            """
            SELECT * FROM season_parcels
            WHERE season_id = ? AND parcel_uid = ? AND superseded_at IS NULL
            """,
            (season_id, parcel_uid),
        ).fetchone()
        if cur is not None:
            if cur["parcel_version_id"] == parcel_version_id and cur["membership_role"] == membership_role:
                return str(cur["season_parcel_id"])
            conn.execute(
                "UPDATE season_parcels SET superseded_at = ? WHERE season_parcel_id = ?",
                (now, cur["season_parcel_id"]),
            )
            after_old = dict(conn.execute("SELECT * FROM season_parcels WHERE season_parcel_id = ?", (cur["season_parcel_id"],)).fetchone())
            self._record_mutation(conn, commit_id, "season_parcels", cur["season_parcel_id"], "supersede_binding", dict(cur), after_old)

        max_bno = conn.execute(
            "SELECT COALESCE(MAX(binding_no), 0) FROM season_parcels WHERE season_id = ? AND parcel_uid = ?",
            (season_id, parcel_uid),
        ).fetchone()[0]
        # Fetch exact stored generated geom_area_mu from parcel_versions to satisfy T2 trigger strictly
        exact_mu = float(
            conn.execute("SELECT geom_area_mu FROM parcel_versions WHERE version_id = ?", (parcel_version_id,)).fetchone()[0]
        )
        new_sp_id = f"spb_{uuid.uuid4().hex}"
        conn.execute(
            """
            INSERT INTO season_parcels(
                season_parcel_id, season_id, plot_id, parcel_uid, parcel_version_id,
                binding_no, membership_role, snapshot_area_mu, effective_from, superseded_at, commit_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                new_sp_id, season_id, plot_id, parcel_uid, parcel_version_id,
                int(max_bno) + 1, membership_role, exact_mu, now, commit_id,
            ),
        )
        after_new = dict(conn.execute("SELECT * FROM season_parcels WHERE season_parcel_id = ?", (new_sp_id,)).fetchone())
        self._record_mutation(conn, commit_id, "season_parcels", new_sp_id, "insert", None, after_new)
        return new_sp_id

    def initialize_season_bindings_from_farm_pool(
        self,
        conn: Any,
        *,
        commit_id: str,
        season_id: str,
        plot_id: str,
        now: str,
    ) -> int:
        """Populate initial candidate/excluded bindings for a newly created open season."""
        rows = conn.execute(
            """
            SELECT p.parcel_uid, p.default_role, pv.version_id, pv.geom_area_mu, pv.qa_flag
            FROM parcels p
            JOIN parcel_versions pv ON pv.version_id = p.current_version_id
            WHERE p.plot_id = ? AND p.lifecycle_status = 'active'
            """,
            (plot_id,),
        ).fetchall()
        count = 0
        for r in rows:
            role = "excluded" if r["qa_flag"] == "sliver_quarantined" else r["default_role"]
            self._upsert_season_binding(
                conn, commit_id, season_id, plot_id, r["parcel_uid"],
                r["version_id"], role, float(r["geom_area_mu"]), now,
            )
            count += 1
        return count


def _path_or_none(p: str | None):
    if not p:
        return None
    from pathlib import Path
    po = Path(p)
    return po if po.is_file() else None
