"""Normalized v7 agronomy storage, immutable season locks, and non-destructive compensation undo."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import hmac
import json
import math
import time
from typing import Any
import uuid

from . import env_sync
from .db import (
    AgriDatabase,
    AgriStorageError,
    canonical_json,
    compute_effective_season_area,
    sha256_file,
    sha256_hex,
    utc_now_iso,
)
from .delta import (
    DRAFT_SCHEMA_VERSION,
    apply_profile_patch,
    capture_base_profile_values,
    collect_explicit_null_paths,
    detect_rebase_conflicts,
    extract_profile_patch,
    iter_profile_patch_leaves,
    merge_profile_patch,
)
from .schema import RECORD_SCHEMA_VERSION, BasicInfo, SeasonInfo, SourceReference, crop_identity, season_year
from .spatial_store import SpatialStore
from .validation import (
    MODELS,
    SECTIONS,
    RecordError,
    bind_event_fields,
    calculated_view,
    event_path,
    events_from_record,
    field_value,
    is_measurement,
    iter_fields,
    known_field,
    meaningful,
    merge_events,
    normalize_events,
    optional_questions,
    path_parts,
    question_suppressed,
    record_with_events,
    resolve_field_issues,
    agronomy_warnings,
    validate_fact_model,
    validate_field_meta,
    validate_record,
    validation_warnings,
    without_events,
)

PREVIEW_SECONDS = 24 * 3600
_UNSET = object()

_EVENT_PRIMARY_LABEL_FIELD = {
    "fertilization": "fertilizer_name",
    "protection": "pesticide_name",
    "irrigation": "operation",
    "tillage": "operation",
    "observation": "observation",
    "phenology": "stage",
    "cost": "cost_category",
    "harvest": "harvest_method",
    "sale": "notes",
}

_EVENT_QUANTITY_FIELD = {
    "fertilization": "quantity",
    "irrigation": "water_quantity",
    "protection": "dosage",
    "harvest": "quantity",
    "cost": "amount",
    "sale": "reported_revenue",
}

EVENT_CATEGORY_LABELS = {
    "fertilization": "施肥",
    "irrigation": "灌排",
    "protection": "植保",
    "observation": "巡田",
    "phenology": "生育期",
    "harvest": "收获",
    "tillage": "整地作业",
    "cost": "费用",
    "sale": "销售",
}

LABELS = {
    "basic_info": "地块",
    "plot_name": "管理分区",
    "field_location": "位置",
    "area_mu": "面积（亩）",
    "season_info": "作季",
    "season_label": "作季名称",
    "crop_type": "作物",
    "wheat_type": "小麦亚类",
    "crop_year": "收获年份",
    "season_role": "季别",
    "cropping_system": "种植制度",
    "variety_name": "品种",
    "tillage_info": "整地",
    "previous_crop": "前茬",
    "straw_management": "秸秆处理",
    "straw_quantity": "秸秆数量",
    "sowing_info": "建植",
    "planting_method": "种植方式",
    "nursery_method": "育秧方式",
    "nursery_sowing_date": "育秧落谷日期",
    "field_sowing_date": "大田直播日期",
    "transplanting_date": "移栽日期",
    "seed_quantity": "播种用量",
    "seed_quantity_scope": "播量面积范围",
    "sowing_depth_cm": "播深（cm）",
    "transplanting_depth_cm": "插秧深度（cm）",
    "row_spacing_cm": "行距（cm）",
    "plant_spacing_cm": "穴距（cm）",
    "plants_per_hill": "每穴株数",
    "hills_per_sqm": "穴数/平方米",
    "base_seedlings_wan_per_mu": "基本苗（万株/亩）",
    "water_management": "水浆",
    "irrigation_mode": "全季灌溉模式",
    "management_notes": "水浆管理描述",
    "fertilization": "施肥",
    "irrigation": "灌排",
    "protection": "植保",
    "phenology": "生育期",
    "harvest": "收获",
    "tillage": "整地作业",
    "cost": "费用",
    "sale": "销售",
    "date": "日期",
    "date_raw": "时间原述",
    "start_date": "开始日期",
    "end_date": "结束日期",
    "growth_stage": "作业时生育期",
    "parcel_scope": "作业范围",
    "covered_area_mu": "实际覆盖面积（亩）",
    "notes": "备注",
    "period": "施肥时期",
    "fertilizer_name": "肥料",
    "quantity": "数量",
    "application_method": "作业方式",
    "npk_ratio": "N-P₂O₅-K₂O配比",
    "operation": "操作",
    "method": "方式",
    "depth_cm": "深度（cm）",
    "water_depth_description": "灌排水深描述",
    "water_layer_after_cm": "操作后水层（cm）",
    "water_quantity": "灌排水量",
    "duration_days": "持续天数",
    "purpose": "防治用途",
    "target": "对象",
    "pesticide_name": "药剂",
    "dosage": "药剂用量",
    "spray_water_quantity": "配药水量",
    "leaf_age": "叶龄",
    "observation": "巡田记录",
    "issue_type": "问题类别",
    "stage": "生育阶段",
    "harvest_method": "收获方式",
    "harvested_area_mu": "本次收获面积（亩）",
    "moisture_content_pct": "含水量（%）",
    "category": "类别",
    "amount": "金额",
    "unit_price": "单价",
    "cost_category": "费用类别",
    "reported_revenue": "报告收入",
    "extensions": "扩展",
    "soil_info": "土壤",
    "texture": "土质",
    "soil_test_available": "是否测土",
    "organic_matter_g_per_kg": "有机质（g/kg）",
    "available_n_mg_per_kg": "碱解氮（mg/kg）",
    "available_p_mg_per_kg": "有效磷（mg/kg）",
    "available_k_mg_per_kg": "速效钾（mg/kg）",
    "ph": "pH",
    "bulk_density_g_per_cm3": "容重（g/cm³）",
    "data_source": "来源",
    "sampling_location": "采样坐标",
}


def encode(value: Any) -> str:
    return canonical_json(value)


def _now() -> str:
    return utc_now_iso()


def _digest(preview: dict[str, Any]) -> str:
    return hashlib.sha256(
        encode({key: value for key, value in preview.items() if key not in {"digest", "markdown"}}).encode("utf-8")
    ).hexdigest()


def record_payload(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise RecordError("data 必须是农事对象", code="invalid_payload")
    envelope = {"record", "events", "field_meta", "sources", "raw_inputs"}
    result = dict(data) if set(data) & envelope else {"record": data}
    if set(result) - envelope:
        raise RecordError("记录载荷包含未知字段", code="invalid_payload")
    result.setdefault("record", {})
    if not isinstance(result["record"], dict):
        raise RecordError("record 必须是对象", code="invalid_payload")
    for name in ("basic_info", "season_info", "metadata"):
        if name in result["record"] and not isinstance(result["record"][name], dict):
            raise RecordError(f"{name} 必须是对象", code="invalid_payload")
    for name in ("events", "sources", "raw_inputs"):
        if name in result and not isinstance(result[name], list):
            raise RecordError(f"{name} 必须是数组", code="invalid_events" if name == "events" else "invalid_payload")
    return result


def _area_mismatch_warning(plot_name: str, archive_area: float, reported_area: float) -> dict[str, str]:
    return {
        "field": "basic_info.area_mu",
        "message": (
            f"本次记录面积（{reported_area:g} 亩）与「{plot_name}」当前作季台账面积（{archive_area:g} 亩）不一致；"
            f"本稿暂沿用台账面积 {archive_area:g} 亩，如需更改台账面积请在作季管理中单独更新。"
        ),
    }


def _sources(rows: list[dict]) -> list[dict]:
    unique: dict[str, dict] = {}
    for source in rows:
        try:
            value = SourceReference.model_validate(source).model_dump(mode="json", exclude_none=True)
        except ValueError as exc:
            raise RecordError("来源引用格式无效") from exc
        signature = encode({key: child for key, child in value.items() if key != "id"})
        value.setdefault("id", str(uuid.uuid5(uuid.NAMESPACE_URL, signature)))
        unique.setdefault(signature, value)
    return list(unique.values())


def _markdown(preview: dict[str, Any]) -> str:
    """Render a pure-delta review table containing ONLY target summary + this draft's changes."""
    def cell(value: Any) -> str:
        if isinstance(value, bool):
            value = "是" if value else "否"
        return str(value if value is not None else "未记录").replace("|", "\\|").replace("\n", " ")

    def label(location: tuple) -> str:
        return " · ".join(
            f"第{part + 1}项" if isinstance(part, int) else LABELS.get(part, part)
            for part in location
        )

    def rows(value: dict[str, Any]):
        hidden = {
            "metadata", "event_id", "source_ids", "plot_id", "season_id",
            "parent_season_id", "related_event_id", "parcel_uids", "rate_tiers",
            "operation_group", "bounds", "intent", "target_event_id", "base_revision_no",
        }
        for location, path, parent, key in iter_fields(value, skip=hidden):
            if key == "parcel_scope" and parent.get(key) == "unknown":
                continue
            child, field_meta = parent[key], preview["field_meta"].get(path, {})
            if is_measurement(parent):
                continue
            pending_raw_field = (
                ((location[0] == "sowing_info" and isinstance(key, str) and key.endswith("_date")) or key == "stage")
                and field_meta.get("raw") and field_meta["raw"] != child and not field_meta.get("issue")
            )
            if child is None:
                if pending_raw_field:
                    pending = "标准阶段待确定" if key == "stage" else "标准日期待确定"
                    raw_lbl = field_meta["raw"]
                    yield f"| {cell(label(location))} | {cell(f'{raw_lbl}（{pending}）')} |"
                elif field_meta.get("raw") == "用户明确清空" or location[0] in ("season_info", "sowing_info", "tillage_info", "basic_info", "water_management", "extensions"):
                    yield f"| {cell(label(location))} | （已清空） |"
                continue
            if is_measurement(child):
                text = child.get("raw") or f"{child.get('value', '未知')} {child.get('unit') or '单位未知'}"
                if child.get("bounds"):
                    lo, hi = child["bounds"]
                    text = f"{lo:g}–{hi:g} {child.get('unit') or '单位未知'}"
                if child.get("value") is not None:
                    approximate = "约" if field_meta.get("precision") == "approximate" else ""
                    normalized = f"{approximate}{child['value']:g} {child.get('unit') or '单位未知'}"
                    text = f"{text}；结构化候选：{normalized}" if child.get("raw") else normalized
                basis = {"per_mu": "每亩", "total": "总量", "unknown": "数量基准待补充"}[child.get("basis", "unknown")]
                if field_meta.get("source") == "tier_sum":
                    text = "分档汇总：" + text
                    if field_meta.get("raw"):
                        text += f"；原报：{field_meta['raw']}"
                if key != "unit_price" or child.get("basis") == "per_mu":
                    text += "；" + basis
            elif isinstance(child, (dict, list)):
                continue
            elif (
                ((location[0] == "sowing_info" and isinstance(key, str) and key.endswith("_date")) or key == "stage")
                and field_meta.get("raw") and field_meta["raw"] != child and not field_meta.get("issue")
            ):
                pending = "标准阶段待确定" if key == "stage" else "标准日期待确定"
                text = f"{child}；原述：{field_meta['raw']}" if child else f"{field_meta['raw']}（{pending}）"
            elif meaningful(child):
                text = {
                    "main_field": "大田", "nursery": "秧田",
                    "rice": "水稻", "wheat": "小麦", "winter": "冬小麦", "spring": "春小麦",
                    "whole_season": "整季全部田块", "selected_parcels": "指定田块", "partial_area": "局部区域",
                }.get(child, child) if isinstance(child, str) else child
            else:
                continue
            yield f"| {cell(label(location))} | {cell(text)} |"

    mode = "保存到地块作季档案" if preview["save_mode"] == "assigned" else "保存为待归属记录，不写入任何猜测的地块作季"
    ctx = preview.get("context") or {}
    target_parts = []
    if ctx.get("plot_name"):
        target_parts.append(f"地块：{ctx['plot_name']}")
    if ctx.get("season_label"):
        target_parts.append(f"作季：{ctx['season_label']}")
    if ctx.get("crop_type"):
        crop_disp = {"rice": "水稻", "wheat": "冬小麦" if ctx.get("wheat_type") == "winter" else "春小麦" if ctx.get("wheat_type") == "spring" else "小麦"}.get(ctx["crop_type"], ctx["crop_type"])
        target_parts.append(f"作物：{crop_disp}")
    if ctx.get("area_mu") is not None:
        target_parts.append(f"面积：{ctx['area_mu']:g} 亩")
    lines = ["### 农事记录核对（尚未保存 · 仅展示本稿增量）", f"本次保存方式：**{mode}**"]
    if target_parts:
        lines.append("目标归属：" + " · ".join(target_parts))
    lines.extend(["| 项目 | 内容 |", "|---|---|"])

    profile_patch = preview.get("profile_patch") or {}
    if profile_patch:
        lines.extend(rows(profile_patch))
    # Also surface raw-only pending sowing dates recorded in field_meta even when normalized date is None
    patched_sowing = profile_patch.get("sowing_info") if isinstance(profile_patch.get("sowing_info"), dict) else {}
    for mpath, minfo in (preview.get("field_meta") or {}).items():
        if (
            mpath.startswith("sowing_info.")
            and mpath.endswith("_date")
            and minfo.get("raw")
            and minfo.get("raw") != "用户明确清空"
            and not minfo.get("issue")
        ):
            skey = mpath.split(".", 1)[1]
            if skey not in patched_sowing:
                raw_lbl = minfo["raw"]
                lines.append(f"| {cell(label(('sowing_info', skey)))} | {cell(f'{raw_lbl}（标准日期待确定）')} |")

    inherited_set = set(preview.get("inherited_event_ids") or [])
    suggested_scopes = preview.get("suggested_scopes") or {}
    intent_labels = {"add": "新增", "supplement": "补充", "correct": "更正"}
    for event in preview.get("events") or []:
        eid = event.get("event_id")
        cat_label = EVENT_CATEGORY_LABELS.get(event["category"], LABELS.get(event["category"], event["category"]))
        tag = "上轮待保存" if eid in inherited_set else intent_labels.get(event.get("intent", "add"), "新增")
        lines.append(f"| **{cell(cat_label)}（{tag}）** | {cell(event.get('date') or event.get('date_raw') or '日期未提供')} |")
        lines.extend(rows({key: value for key, value in event.items() if key != "category"}))
        if eid and eid in suggested_scopes:
            s_raw = suggested_scopes[eid].get("raw")
            hint = f"模型建议整季全田（原述：{s_raw}），请在草稿卡确认范围" if s_raw else "模型建议整季全田，请在草稿卡确认范围"
            lines.append(f"| 作业范围建议 | {cell(hint)} |")

    calculations = preview["calculated"]
    for path, value in calculations["measurements"].items():
        basis = {"per_mu": "/亩", "total": "（总量）", "unknown": "（基准未知）"}[value["basis"]]
        approximate = "约" if value.get("precision") == "approximate" else ""
        lines.append(f"| 标准化计算 · {cell(path)} | {approximate}{value['value']:g} {cell(value['unit'])}{basis} |")
    for eid, metric in calculations.get("event_metrics", {}).items():
        parts_txt = []
        if metric.get("rate_per_covered_mu") is not None:
            parts_txt.append(f"作业面均值 {metric['rate_per_covered_mu']:g} {metric['rate_unit']}")
        if metric.get("total_value") is not None:
            parts_txt.append(f"总量 {metric['total_value']:g} {metric['total_unit']}")
        if parts_txt:
            lines.append(f"| 投入指标 · {cell(eid)} | {cell('；'.join(parts_txt))} |")
    for event_id, amounts in calculations["nutrients"].items():
        approximate = "约" if preview["field_meta"].get(event_path(event_id, "quantity"), {}).get("precision") == "approximate" else ""
        lines.append(
            f"| 施肥折纯计算 · {cell(event_id)} | "
            + cell("；".join(f"{key}={approximate}{value:g}" for key, value in amounts.items()))
            + " |"
        )
    if preview.get("notices"):
        lines.extend(["\n**说明：**", *[f"- {row['message']}" for row in preview["notices"]]])
    if preview["questions"]:
        lines.extend(["\n**可以补充（不回答也能保存当前事实）：**", *[f"- {row['message']}" for row in preview["questions"]]])
    if preview["warnings"]:
        lines.extend(["\n**请核对：**", *[f"- {row['message']}" for row in preview["warnings"]]])
    if preview["possible_duplicates"]:
        lines.append("\n**存在疑似重复事件，请确认确为另一次操作后再保存。**")
    lines.append(f"\n预览编号：`{preview['id']}`；明确确认后保存，未知项保持未知，可随后补充或纠错。")
    return "\n".join(lines)


class SQLiteStore:
    """Normalized v7 SQLite agronomy & spatial facade with zero legacy snapshot tables."""

    def __init__(self, base_dir=None):
        try:
            self.adb = AgriDatabase(base_dir)
        except AgriStorageError as exc:
            raise RecordError(str(exc), code=exc.code, status=exc.status) from exc
        self.base_dir = self.adb.base_dir
        self.db_path = self.adb.db_path
        self.attachments_dir = self.adb.attachments_dir
        self.spatial = SpatialStore(self.adb)

    def _ensure_initialized(self) -> None:
        try:
            self.adb.ensure_initialized()
        except AgriStorageError as exc:
            raise RecordError(str(exc), code=exc.code, status=exc.status) from exc

    @staticmethod
    def _normalize_crop(crop_type, wheat_type=None) -> tuple[str | None, str | None, str | None]:
        if crop_type in (None, ""):
            if wheat_type not in (None, ""):
                raise RecordError("指定冬小麦/春小麦时必须提供小麦作物类型", code="invalid_payload")
            return None, None, None
        base_crop, subtype = crop_identity(crop_type)
        if base_crop not in ("rice", "wheat"):
            raise RecordError("作物类型仅支持水稻（rice）或小麦（wheat）", code="invalid_payload")
        eff_sub = wheat_type if wheat_type not in (None, "") else subtype
        if base_crop == "rice" and eff_sub is not None:
            raise RecordError("水稻不适用冬小麦/春小麦亚类", code="invalid_payload")
        if eff_sub is not None and eff_sub not in ("winter", "spring"):
            raise RecordError("小麦亚类仅支持 winter 或 spring", code="invalid_payload")
        stored = f"{eff_sub}_wheat" if (base_crop == "wheat" and eff_sub) else base_crop
        return base_crop, eff_sub, stored

    # ------------------------------------------------------------------
    # Context & Normalized Season Aggregate Reader
    # ------------------------------------------------------------------

    def _read_context_conn(self, conn, *, include_archived: bool = False) -> dict[str, Any]:
        if conn is None:
            return {"plots": [], "seasons": [], "unassigned_count": 0}

        p_filter = "p.status != 'voided'" if include_archived else "p.status = 'active'"
        s_filter = "s.status != 'voided' AND p.status != 'voided'" if include_archived else "s.status IN ('open', 'locked') AND p.status = 'active'"

        plot_rows = conn.execute(
            f"""
            SELECT p.id, p.name, p.default_ledger_area_mu, p.status, p.created_at, p.updated_at,
                   COUNT(pc.parcel_uid) AS parcel_count,
                   COALESCE(SUM(CASE WHEN pv.qa_flag = 'ok' THEN pv.geom_area_mu ELSE 0.0 END), 0.0) AS pool_geom_area_mu,
                   COALESCE(SUM(CASE WHEN pv.qa_flag = 'sliver_quarantined' THEN 1 ELSE 0 END), 0) AS sliver_count,
                   COALESCE(SUM(CASE WHEN pv.coord_source_grade LIKE 'gcj02_%' THEN 1 ELSE 0 END), 0) AS approx_count
            FROM plots p
            LEFT JOIN parcels pc ON pc.plot_id = p.id AND pc.lifecycle_status = 'active'
            LEFT JOIN parcel_versions pv ON pv.version_id = pc.current_version_id
            WHERE {p_filter}
            GROUP BY p.id
            ORDER BY p.created_at ASC
            """
        ).fetchall()

        rec_map: dict[str, dict[str, Any]] = {}
        for r in conn.execute("SELECT * FROM v_season_area_reconciliation").fetchall():
            rec_map[r["season_id"]] = dict(r)

        season_rows = conn.execute(
            f"""
            SELECT s.*,
                   (SELECT COUNT(*) FROM agri_events ae WHERE ae.season_id = s.id AND ae.is_voided = 0) AS event_count
            FROM seasons s
            JOIN plots p ON p.id = s.plot_id
            WHERE {s_filter}
            ORDER BY s.created_at ASC
            """
        ).fetchall()

        season_counts_by_plot: dict[str, int] = {}
        event_counts_by_plot: dict[str, int] = {}
        for sr in season_rows:
            p_id = sr["plot_id"]
            season_counts_by_plot[p_id] = season_counts_by_plot.get(p_id, 0) + 1
            event_counts_by_plot[p_id] = event_counts_by_plot.get(p_id, 0) + int(sr["event_count"] or 0)

        plots_out = []
        for pr in plot_rows:
            pcnt = int(pr["parcel_count"] or 0)
            plots_out.append({
                "id": pr["id"],
                "name": pr["name"],
                "status": pr["status"],
                "area_mu": pr["default_ledger_area_mu"],
                "default_ledger_area_mu": pr["default_ledger_area_mu"],
                "season_count": season_counts_by_plot.get(pr["id"], 0),
                "event_count": event_counts_by_plot.get(pr["id"], 0),
                "has_geometry": pcnt > 0,
                "geometry_count": pcnt,
                "parcel_count": pcnt,
                "computed_area_mu": round(float(pr["pool_geom_area_mu"] or 0.0), 4) if pcnt > 0 else None,
                "sliver_quarantined_count": int(pr["sliver_count"] or 0),
                "geometry_approximate": int(pr["approx_count"] or 0) > 0,
                "created_at": pr["created_at"],
                "updated_at": pr["updated_at"],
            })

        seasons_out = []
        for sr in season_rows:
            sid = sr["id"]
            recon = rec_map.get(sid) or {}
            gap_pct = recon.get("area_gap_pct")
            eff_mu, eff_src = self._compute_effective_season_area(sr, recon)
            seasons_out.append({
                "id": sid,
                "plot_id": sr["plot_id"],
                "label": sr["label"],
                "crop_type": sr["crop_type"],
                "wheat_type": sr["wheat_type"],
                "crop_year": sr["crop_year"],
                "season_role": sr["season_role"],
                "cropping_system": sr["cropping_system"],
                "variety_name": sr["variety_name"],
                "parent_season_id": sr["parent_season_id"],
                "start_date": sr["start_date"],
                "end_date": sr["end_date"],
                "ledger_area_mu": sr["ledger_area_mu"],
                "manual_override_mu": sr["manual_override_mu"],
                "manual_override_reason": sr["manual_override_reason"],
                "area_source": sr["area_source"],
                "area_basis_policy": sr["area_basis_policy"],
                "effective_area_mu": eff_mu,
                "effective_area_source": eff_src,
                "confirmed_geom_area_mu": round(float(recon.get("confirmed_geom_area_mu") or 0.0), 4),
                "candidate_pool_area_mu": round(float(recon.get("candidate_pool_area_mu") or 0.0), 4),
                "quarantined_area_mu": round(float(recon.get("quarantined_area_mu") or 0.0), 6),
                "confirmed_parcel_cnt": int(recon.get("confirmed_parcel_cnt") or 0),
                "candidate_parcel_cnt": int(recon.get("candidate_parcel_cnt") or 0),
                "quarantined_parcel_cnt": int(recon.get("quarantined_parcel_cnt") or 0),
                "amap_approx_cnt": int(recon.get("amap_approx_cnt") or 0),
                "area_gap_pct": round(float(gap_pct), 2) if gap_pct is not None else None,
                "area_gap_warning": gap_pct is not None and abs(float(gap_pct)) > 5.0,
                "status": sr["status"],
                "locked_at": sr["locked_at"],
                "active_lock_id": sr["active_lock_id"],
                "version": int(sr["version"]),
                "event_count": int(sr["event_count"] or 0),
                "created_at": sr["created_at"],
                "updated_at": sr["updated_at"],
            })

        unassigned_cnt = int(
            conn.execute(
                "SELECT COUNT(*) FROM unassigned_events WHERE is_voided = 0 AND resolved_commit_id IS NULL"
            ).fetchone()[0]
        )
        return {"plots": plots_out, "seasons": seasons_out, "unassigned_count": unassigned_cnt}

    @staticmethod
    def _compute_effective_season_area(season_row: Any, recon: dict[str, Any]) -> tuple[float | None, str]:
        return compute_effective_season_area(
            season_row["area_basis_policy"],
            season_row["ledger_area_mu"],
            recon.get("confirmed_geom_area_mu"),
            season_row["manual_override_mu"],
        )

    def context(self, *, include_archived: bool = False) -> dict[str, Any]:
        with self.adb.read_tx() as conn:
            return self._read_context_conn(conn, include_archived=include_archived)

    def _assemble_season_aggregate(
        self,
        conn,
        season_id: str,
        *,
        precomputed_recon: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        s_row = conn.execute(
            """
            SELECT s.*, p.name AS plot_name
            FROM seasons s
            JOIN plots p ON p.id = s.plot_id
            WHERE s.id = ? AND s.status != 'voided' AND p.status != 'voided'
            """,
            (season_id,),
        ).fetchone()
        if s_row is None:
            raise RecordError("农事作季记录不存在", code="record_not_found", status=404)

        prof_row = conn.execute("SELECT * FROM season_profiles WHERE season_id = ?", (season_id,)).fetchone()
        ev_rows = conn.execute(
            """
            SELECT * FROM agri_events
            WHERE season_id = ? AND is_voided = 0
            ORDER BY COALESCE(event_date, '9999-99-99') ASC, created_at ASC, rowid ASC
            """,
            (season_id,),
        ).fetchall()
        ep_rows = conn.execute(
            """
            SELECT ep.event_id, sp.season_parcel_id, sp.parcel_uid, sp.parcel_version_id,
                   sp.membership_role, sp.snapshot_area_mu
            FROM event_parcels ep
            JOIN season_parcels sp ON sp.season_parcel_id = ep.season_parcel_id
            WHERE ep.season_id = ?
            """,
            (season_id,),
        ).fetchall()
        src_rows = conn.execute(
            "SELECT * FROM event_sources WHERE season_id = ? ORDER BY created_at ASC, rowid ASC",
            (season_id,),
        ).fetchall()

        if precomputed_recon is not None:
            recon = precomputed_recon
        else:
            recon_row = conn.execute(
                "SELECT * FROM v_season_area_reconciliation WHERE season_id = ?",
                (season_id,),
            ).fetchone()
            recon = dict(recon_row) if recon_row else {}

        last_cb = conn.execute(
            """
            SELECT session_id
            FROM commit_batches
            WHERE season_id = ? AND reverted_at IS NULL AND session_id IS NOT NULL
            ORDER BY created_ts DESC, rowid DESC
            LIMIT 1
            """,
            (season_id,),
        ).fetchone()
        last_session_id = last_cb["session_id"] if last_cb else None

        return self._build_season_aggregate_from_rows(
            s_row=s_row,
            prof_row=prof_row,
            ev_rows=ev_rows,
            ep_rows=ep_rows,
            src_rows=src_rows,
            recon=recon,
            last_session_id=last_session_id,
        )

    def _assemble_seasons_batch(self, conn, season_ids: list[str]) -> list[dict[str, Any]]:
        if not season_ids:
            return []
        results: list[dict[str, Any]] = []
        for start in range(0, len(season_ids), 500):
            chunk = season_ids[start : start + 500]
            ph = ",".join("?" for _ in chunk)

            s_by_id = {
                r["id"]: r
                for r in conn.execute(
                    f"""
                    SELECT s.*, p.name AS plot_name
                    FROM seasons s
                    JOIN plots p ON p.id = s.plot_id
                    WHERE s.id IN ({ph}) AND s.status != 'voided' AND p.status != 'voided'
                    """,
                    chunk,
                ).fetchall()
            }
            if not s_by_id:
                continue

            prof_by_id = {
                r["season_id"]: r
                for r in conn.execute(
                    f"SELECT * FROM season_profiles WHERE season_id IN ({ph})",
                    chunk,
                ).fetchall()
            }
            ev_by_sid: dict[str, list[Any]] = {}
            for er in conn.execute(
                f"""
                SELECT * FROM agri_events
                WHERE season_id IN ({ph}) AND is_voided = 0
                ORDER BY COALESCE(event_date, '9999-99-99') ASC, created_at ASC, rowid ASC
                """,
                chunk,
            ).fetchall():
                ev_by_sid.setdefault(er["season_id"], []).append(er)

            ep_by_sid: dict[str, list[Any]] = {}
            for ep in conn.execute(
                f"""
                SELECT ep.season_id, ep.event_id, sp.season_parcel_id, sp.parcel_uid,
                       sp.parcel_version_id, sp.membership_role, sp.snapshot_area_mu
                FROM event_parcels ep
                JOIN season_parcels sp ON sp.season_parcel_id = ep.season_parcel_id
                WHERE ep.season_id IN ({ph})
                """,
                chunk,
            ).fetchall():
                ep_by_sid.setdefault(ep["season_id"], []).append(ep)

            src_by_sid: dict[str, list[Any]] = {}
            for sr in conn.execute(
                f"""
                SELECT * FROM event_sources
                WHERE season_id IN ({ph})
                ORDER BY created_at ASC, rowid ASC
                """,
                chunk,
            ).fetchall():
                src_by_sid.setdefault(sr["season_id"], []).append(sr)

            recon_by_sid = {
                r["season_id"]: dict(r)
                for r in conn.execute(
                    f"SELECT * FROM v_season_area_reconciliation WHERE season_id IN ({ph})",
                    chunk,
                ).fetchall()
            }
            last_sess_by_sid = {
                r["season_id"]: r["session_id"]
                for r in conn.execute(
                    f"""
                    SELECT season_id, session_id
                    FROM (
                        SELECT season_id, session_id,
                               ROW_NUMBER() OVER (PARTITION BY season_id ORDER BY created_ts DESC, rowid DESC) AS rn
                        FROM commit_batches
                        WHERE season_id IN ({ph}) AND reverted_at IS NULL AND session_id IS NOT NULL
                    )
                    WHERE rn = 1
                    """,
                    chunk,
                ).fetchall()
            }

            for sid in chunk:
                s_row = s_by_id.get(sid)
                if s_row is None:
                    continue
                results.append(
                    self._build_season_aggregate_from_rows(
                        s_row=s_row,
                        prof_row=prof_by_id.get(sid),
                        ev_rows=ev_by_sid.get(sid, ()),
                        ep_rows=ep_by_sid.get(sid, ()),
                        src_rows=src_by_sid.get(sid, ()),
                        recon=recon_by_sid.get(sid, {}),
                        last_session_id=last_sess_by_sid.get(sid),
                    )
                )
        return results

    def _build_season_aggregate_from_rows(
        self,
        *,
        s_row: Any,
        prof_row: Any,
        ev_rows: Any,
        ep_rows: Any,
        src_rows: Any,
        recon: dict[str, Any],
        last_session_id: str | None,
    ) -> dict[str, Any]:
        season_id = s_row["id"]
        profile_doc = json.loads(prof_row["profile_json"]) if prof_row else {}
        profile_meta = json.loads(prof_row["field_meta_json"]) if prof_row else {}

        ep_by_event: dict[str, list[dict[str, Any]]] = {}
        for ep in ep_rows:
            ep_by_event.setdefault(ep["event_id"], []).append(dict(ep))

        sources_out: list[dict[str, Any]] = []
        src_ids_by_event: dict[str, list[str]] = {}
        raw_inputs_list: list[str] = []
        for sr in src_rows:
            s_meta = json.loads(sr["metadata_json"] or "{}")
            src_obj = {
                "id": sr["source_id"],
                "kind": sr["source_type"],
                "raw": sr["quote_text"] or "",
                **({"attachment_id": sr["attachment_id"]} if sr["attachment_id"] else {}),
                **({"attachment_version": sr["attachment_version"]} if sr["attachment_version"] else {}),
                **s_meta,
            }
            sources_out.append(src_obj)
            if sr["source_type"] == "text" and sr["quote_text"]:
                raw_inputs_list.append(sr["quote_text"])
            if sr["event_id"]:
                src_ids_by_event.setdefault(sr["event_id"], []).append(sr["source_id"])

        raw_inputs = list(dict.fromkeys(raw_inputs_list))
        sources_out = _sources(sources_out) if sources_out else []
        eff_mu, eff_src = self._compute_effective_season_area(s_row, recon)

        combined_meta = dict(profile_meta)
        assembled_events: list[dict[str, Any]] = []
        event_selected_areas_mu: dict[str, float] = {}
        event_frozen_areas: dict[str, dict[str, Any]] = {}

        for er in ev_rows:
            eid = er["event_id"]
            cat = er["category"]
            payload = json.loads(er["payload_json"] or "{}")
            ev_meta = json.loads(er["field_meta_json"] or "{}")
            combined_meta.update(ev_meta)

            bound_parcels = ep_by_event.get(eid) or []
            p_uids = [bp["parcel_uid"] for bp in bound_parcels] or payload.get("parcel_uids", [])
            if bound_parcels:
                event_selected_areas_mu[eid] = round(sum(float(bp["snapshot_area_mu"]) for bp in bound_parcels), 6)

            if er["frozen_area_mu"] is not None:
                event_frozen_areas[eid] = {
                    "frozen_area_mu": float(er["frozen_area_mu"]),
                    "frozen_area_source": er["frozen_area_source"],
                    "frozen_area_policy": er["frozen_area_policy"],
                }

            ev_dict: dict[str, Any] = {
                **payload,
                "event_id": eid,
                "category": cat,
                "parcel_scope": er["parcel_scope"],
            }
            if er["event_date"]:
                ev_dict["date"] = er["event_date"]
            if er["date_raw"]:
                ev_dict["date_raw"] = er["date_raw"]
            if er["covered_area_mu"] is not None:
                ev_dict["covered_area_mu"] = float(er["covered_area_mu"])
            if p_uids:
                ev_dict["parcel_uids"] = p_uids
            s_ids = list(dict.fromkeys([*(payload.get("source_ids") or []), *(src_ids_by_event.get(eid) or [])]))
            if s_ids:
                ev_dict["source_ids"] = s_ids
            if er["related_event_id"]:
                ev_dict["related_event_id"] = er["related_event_id"]
            assembled_events.append(ev_dict)

        basic_info = {
            **(profile_doc.get("basic_info") or {}),
            "plot_id": s_row["plot_id"],
            "plot_name": s_row["plot_name"],
        }
        if eff_mu is not None:
            basic_info["area_mu"] = eff_mu
        elif s_row["ledger_area_mu"] is not None:
            basic_info["area_mu"] = float(s_row["ledger_area_mu"])
        else:
            basic_info.pop("area_mu", None)

        season_info = {
            **(profile_doc.get("season_info") or {}),
            "season_id": season_id,
            "season_label": s_row["label"],
        }
        for col in ("crop_type", "wheat_type", "crop_year", "season_role", "cropping_system", "variety_name", "parent_season_id", "start_date", "end_date"):
            if s_row[col] is not None:
                season_info[col] = s_row[col]

        base_rec = {
            **profile_doc,
            "basic_info": basic_info,
            "season_info": season_info,
            "metadata": {
                "record_id": season_id,
                "schema_version": RECORD_SCHEMA_VERSION,
                "created_at": s_row["created_at"],
                "updated_at": prof_row["updated_at"] if prof_row else s_row["updated_at"],
                "version": int(s_row["version"]),
                "assignment_state": "assigned",
                "completeness": prof_row["completeness"] if prof_row else "incomplete",
                "field_meta": combined_meta,
                "sources": sources_out,
            },
        }
        full_record = record_with_events(base_rec, assembled_events)
        calc = calculated_view(
            full_record,
            area_context={
                "effective_area_mu": eff_mu,
                "effective_area_source": eff_src,
                "event_selected_areas_mu": event_selected_areas_mu,
                "event_frozen_areas": event_frozen_areas,
            },
        )

        context_dict: dict[str, Any] = {
            "plot_name": s_row["plot_name"],
            "season_label": s_row["label"],
        }
        if s_row["ledger_area_mu"] is not None:
            context_dict["area_mu"] = float(s_row["ledger_area_mu"])
        elif eff_mu is not None:
            context_dict["area_mu"] = eff_mu
        if s_row["crop_type"]:
            context_dict["crop_type"] = s_row["crop_type"]
        if s_row["wheat_type"]:
            context_dict["wheat_type"] = s_row["wheat_type"]

        updated_at = prof_row["updated_at"] if prof_row else s_row["updated_at"]
        return {
            "id": season_id,
            "draft_id": season_id,
            "plot_id": s_row["plot_id"],
            "season_id": season_id,
            "season_status": s_row["status"],
            "locked_at": s_row["locked_at"],
            "record": full_record,
            "data": {
                "schema_version": RECORD_SCHEMA_VERSION,
                "record": full_record,
                "context": context_dict,
                **({"session_id": last_session_id} if last_session_id else {}),
            },
            "context": context_dict,
            "events": assembled_events,
            "sources": sources_out,
            "field_meta": combined_meta,
            "raw_inputs": raw_inputs,
            "calculated": calc,
            "area_reconciliation": {
                **recon,
                "effective_area_mu": eff_mu,
                "effective_area_source": eff_src,
                "area_gap_warning": recon.get("area_gap_pct") is not None and abs(float(recon["area_gap_pct"])) > 5.0,
            },
            "created_at": s_row["created_at"],
            "updated_at": updated_at,
        }

    def _unassigned_row_to_record(self, row) -> dict[str, Any]:
        payload = json.loads(row["payload_json"])
        sources = json.loads(row["sources_json"] or "[]")
        raw_inputs = json.loads(row["raw_inputs_json"] or "[]")
        rec = payload["record"]
        meta = (rec.get("metadata") or {}).get("field_meta") or {}
        evs = events_from_record(rec)
        return {
            "id": row["pending_id"],
            "draft_id": row["plan_id"],
            "plot_id": None,
            "season_id": None,
            "resolved_by": row["resolved_commit_id"],
            "record": rec,
            "data": payload,
            "context": payload.get("context") or {},
            "events": evs,
            "sources": sources,
            "field_meta": meta,
            "raw_inputs": raw_inputs,
            "calculated": calculated_view(rec),
            "created_at": row["created_at"],
            "updated_at": (rec.get("metadata") or {}).get("updated_at") or row["created_at"],
        }

    def list_records(self, plot_id: str | None = None, season_id: str | None = None, *, include_archived: bool = False) -> list[dict[str, Any]]:
        with self.adb.read_tx() as conn:
            if conn is None:
                return []
            results: list[dict[str, Any]] = []
            s_cond = "s.status != 'voided' AND p.status != 'voided'" if include_archived else "s.status IN ('open', 'locked') AND p.status = 'active'"
            q = f"""
                SELECT s.id
                FROM seasons s
                JOIN plots p ON p.id = s.plot_id
                WHERE {s_cond}
                  AND (
                      EXISTS (SELECT 1 FROM season_profiles sp WHERE sp.season_id = s.id)
                      OR EXISTS (SELECT 1 FROM agri_events ae WHERE ae.season_id = s.id AND ae.is_voided = 0)
                  )
            """
            args: list[Any] = []
            if plot_id:
                q += " AND s.plot_id = ?"
                args.append(plot_id)
            if season_id:
                q += " AND s.id = ?"
                args.append(season_id)
            q += " ORDER BY s.updated_at DESC, s.created_at DESC"
            sids = [r["id"] for r in conn.execute(q, args).fetchall()]
            results.extend(self._assemble_seasons_batch(conn, sids))

            if not plot_id and not season_id:
                u_rows = conn.execute(
                    """
                    SELECT * FROM unassigned_events
                    WHERE is_voided = 0 AND resolved_commit_id IS NULL
                    ORDER BY created_at DESC, rowid DESC
                    """
                ).fetchall()
                results.extend(self._unassigned_row_to_record(ur) for ur in u_rows)

            return sorted(results, key=lambda item: item.get("updated_at") or item["created_at"], reverse=True)

    def get_record(self, record_id: str) -> dict[str, Any]:
        if not isinstance(record_id, str) or not record_id.strip():
            raise RecordError("农事记录不存在", code="record_not_found", status=404)
        rid = record_id.strip()
        with self.adb.read_tx() as conn:
            if conn is None:
                raise RecordError("农事记录不存在", code="record_not_found", status=404)
            return self._find_record_conn(conn, rid)

    def _find_record_conn(self, conn, rid: str) -> dict[str, Any]:
        s_row = conn.execute("SELECT id FROM seasons WHERE id = ? AND status != 'voided'", (rid,)).fetchone()
        if s_row is not None:
            has_content = conn.execute(
                """
                SELECT 1 WHERE EXISTS (SELECT 1 FROM season_profiles WHERE season_id = ?)
                            OR EXISTS (SELECT 1 FROM agri_events WHERE season_id = ? AND is_voided = 0)
                """,
                (rid, rid),
            ).fetchone()
            if has_content:
                return self._assemble_season_aggregate(conn, rid)

        u_row = conn.execute(
            "SELECT * FROM unassigned_events WHERE pending_id = ? AND is_voided = 0",
            (rid,),
        ).fetchone()
        if u_row is not None:
            return self._unassigned_row_to_record(u_row)

        cb_row = conn.execute(
            "SELECT season_id, receipt_json, reverted_at FROM commit_batches WHERE commit_id = ? OR plan_id = ?",
            (rid, rid),
        ).fetchone()
        if cb_row is not None and cb_row["reverted_at"] is None:
            if cb_row["season_id"]:
                return self._assemble_season_aggregate(conn, cb_row["season_id"])
            rec_meta = json.loads(cb_row["receipt_json"] or "{}")
            if rec_meta.get("pending_id"):
                u2 = conn.execute(
                    "SELECT * FROM unassigned_events WHERE pending_id = ? AND is_voided = 0",
                    (rec_meta["pending_id"],),
                ).fetchone()
                if u2 is not None:
                    return self._unassigned_row_to_record(u2)

        raise RecordError("农事记录不存在", code="record_not_found", status=404)

    def _read_season_delta_base(self, conn, season_id: str) -> dict[str, Any] | None:
        """Read lightweight latest DB state for delta preview/patch/commit without assembling full history."""
        if conn is None or not season_id:
            return None
        s_row = conn.execute(
            """
            SELECT s.*, p.name AS plot_name
            FROM seasons s
            JOIN plots p ON p.id = s.plot_id
            WHERE s.id = ? AND s.status != 'voided' AND p.status != 'voided'
            """,
            (season_id,),
        ).fetchone()
        if s_row is None:
            return None
        prof_row = conn.execute("SELECT * FROM season_profiles WHERE season_id = ?", (season_id,)).fetchone()
        profile_doc = json.loads(prof_row["profile_json"]) if prof_row else {}
        profile_meta = json.loads(prof_row["field_meta_json"]) if prof_row else {}
        recon_row = conn.execute("SELECT * FROM v_season_area_reconciliation WHERE season_id = ?", (season_id,)).fetchone()
        recon = dict(recon_row) if recon_row else {}
        eff_mu, eff_src = self._compute_effective_season_area(s_row, recon)

        basic_info = {
            **(profile_doc.get("basic_info") or {}),
            "plot_id": s_row["plot_id"],
            "plot_name": s_row["plot_name"],
        }
        if eff_mu is not None:
            basic_info["area_mu"] = eff_mu
        elif s_row["ledger_area_mu"] is not None:
            basic_info["area_mu"] = float(s_row["ledger_area_mu"])
        else:
            basic_info.pop("area_mu", None)

        season_info = {
            **(profile_doc.get("season_info") or {}),
            "season_id": season_id,
            "season_label": s_row["label"],
        }
        for col in (
            "crop_type", "wheat_type", "crop_year", "season_role", "cropping_system",
            "variety_name", "parent_season_id", "start_date", "end_date",
        ):
            if s_row[col] is not None:
                season_info[col] = s_row[col]
            else:
                season_info.pop(col, None)

        profile = {**profile_doc, "basic_info": basic_info, "season_info": season_info}

        ep_by_event: dict[str, list[str]] = {}
        for ep in conn.execute(
            """
            SELECT ep.event_id, sp.parcel_uid
            FROM event_parcels ep
            JOIN season_parcels sp ON sp.season_parcel_id = ep.season_parcel_id
            WHERE ep.season_id = ?
            """,
            (season_id,),
        ).fetchall():
            ep_by_event.setdefault(ep["event_id"], []).append(ep["parcel_uid"])

        events_by_id: dict[str, dict[str, Any]] = {}
        event_metas: dict[str, dict[str, Any]] = {}
        for er in conn.execute(
            """
            SELECT event_id, category, event_date, date_raw, parcel_scope, covered_area_mu,
                   payload_json, field_meta_json, related_event_id, revision_no, is_voided
            FROM agri_events
            WHERE season_id = ? AND is_voided = 0
            ORDER BY COALESCE(event_date, '9999-99-99') ASC, created_at ASC, rowid ASC
            """,
            (season_id,),
        ).fetchall():
            eid = er["event_id"]
            payload = json.loads(er["payload_json"] or "{}")
            ev_dict: dict[str, Any] = {
                **payload,
                "event_id": eid,
                "category": er["category"],
                "parcel_scope": er["parcel_scope"],
                "revision_no": int(er["revision_no"]),
                "is_voided": int(er["is_voided"]),
            }
            if er["event_date"]:
                ev_dict["date"] = er["event_date"]
            if er["date_raw"]:
                ev_dict["date_raw"] = er["date_raw"]
            if er["covered_area_mu"] is not None:
                ev_dict["covered_area_mu"] = float(er["covered_area_mu"])
            p_uids = ep_by_event.get(eid) or payload.get("parcel_uids") or []
            if p_uids:
                ev_dict["parcel_uids"] = p_uids
            if er["related_event_id"]:
                ev_dict["related_event_id"] = er["related_event_id"]
            events_by_id[eid] = ev_dict
            if er["field_meta_json"] and er["field_meta_json"] != "{}":
                event_metas[eid] = json.loads(er["field_meta_json"])

        confirmed_parcels = [
            {
                "parcel_uid": r["parcel_uid"],
                "name": r["name"] or r["parcel_uid"],
                "snapshot_area_mu": round(float(r["snapshot_area_mu"]), 4),
            }
            for r in conn.execute(
                """
                SELECT sp.parcel_uid, p.name, sp.snapshot_area_mu
                FROM season_parcels sp
                JOIN parcels p ON p.parcel_uid = sp.parcel_uid
                WHERE sp.season_id = ? AND sp.superseded_at IS NULL AND sp.membership_role = 'confirmed'
                ORDER BY p.name ASC, sp.parcel_uid ASC
                """,
                (season_id,),
            ).fetchall()
        ]
        confirmed_parcel_map = {item["parcel_uid"]: float(item["snapshot_area_mu"]) for item in confirmed_parcels}

        return {
            "season_row": dict(s_row),
            "profile": profile,
            "profile_meta": profile_meta,
            "events_by_id": events_by_id,
            "event_metas": event_metas,
            "confirmed_parcels": confirmed_parcels,
            "confirmed_parcel_map": confirmed_parcel_map,
            "effective_area_mu": eff_mu,
            "effective_area_source": eff_src,
            "recon": recon,
        }

    def season_draft_display(self, season_id: str | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Return latest DB season_info and confirmed parcels for UI display without full aggregate assembly."""
        if not season_id:
            return {}, []
        with self.adb.read_tx() as conn:
            if conn is None:
                return {}, []
            s_row = conn.execute(
                "SELECT * FROM seasons WHERE id = ? AND status != 'voided'",
                (season_id,),
            ).fetchone()
            if s_row is None:
                return {}, []
            s_info: dict[str, Any] = {"season_id": season_id, "season_label": s_row["label"]}
            for col in (
                "crop_type", "wheat_type", "crop_year", "season_role", "cropping_system",
                "variety_name", "parent_season_id", "start_date", "end_date",
            ):
                if s_row[col] is not None:
                    s_info[col] = s_row[col]
            parcels = [
                {
                    "parcel_uid": r["parcel_uid"],
                    "name": r["name"] or r["parcel_uid"],
                    "snapshot_area_mu": round(float(r["snapshot_area_mu"]), 4),
                }
                for r in conn.execute(
                    """
                    SELECT sp.parcel_uid, p.name, sp.snapshot_area_mu
                    FROM season_parcels sp
                    JOIN parcels p ON p.parcel_uid = sp.parcel_uid
                    WHERE sp.season_id = ? AND sp.superseded_at IS NULL AND sp.membership_role = 'confirmed'
                    ORDER BY p.name ASC, sp.parcel_uid ASC
                    """,
                    (season_id,),
                ).fetchall()
            ]
            return s_info, parcels

    # ------------------------------------------------------------------
    # Two-phase Agronomic Preview & Patch
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_context(state: dict[str, Any], context: dict[str, Any], plot_id: str | None, season_id: str | None, *, warnings: list[dict] | None = None):
        season = next((row for row in state["seasons"] if row["id"] == season_id), None) if season_id else None
        if season_id and season is None:
            raise RecordError("作季不存在", code="context_conflict", status=409)
        if season and plot_id and season["plot_id"] != plot_id:
            raise RecordError("作季不属于所选地块", code="context_conflict", status=409)
        plot_id = plot_id or (season["plot_id"] if season else None)
        plot = (
            next((row for row in state["plots"] if row["id"] == plot_id), None)
            if plot_id
            else next((row for row in state["plots"] if row["name"] == context.get("plot_name")), None)
        )
        if plot_id and plot is None:
            raise RecordError("地块不存在", code="context_conflict", status=409)
        if plot:
            if plot.get("status") == "archived":
                raise RecordError(f"地块「{plot['name']}」已归档，请先恢复或选择其他地块", code="plot_archived", status=409)
            if context.get("plot_name") and context["plot_name"] != plot["name"]:
                raise RecordError("地块名称与所选地块冲突", code="context_conflict", status=409)
            context["plot_name"] = plot["name"]
            if not season:
                season = next(
                    (row for row in state["seasons"] if row["plot_id"] == plot["id"] and row["label"] == context.get("season_label")),
                    None,
                )

        archive_area = (season.get("ledger_area_mu") if season else None) or (plot.get("area_mu") if plot else None)
        reported_area = context.get("area_mu")
        if plot and archive_area is not None and reported_area is not None and not math.isclose(archive_area, reported_area, rel_tol=1e-9):
            if warnings is not None:
                warnings.append(_area_mismatch_warning(plot["name"], archive_area, reported_area))
            context["area_mu"] = archive_area
        elif archive_area is not None:
            context.setdefault("area_mu", archive_area)

        if season:
            if season.get("status") in ("locked", "archived"):
                raise RecordError(f"作季「{season['label']}」已结季封存，禁止新增或修改农事记录", code="season_locked", status=409)
            for key, old_key in (("season_label", "label"), ("crop_type", "crop_type"), ("wheat_type", "wheat_type")):
                old, new = season.get(old_key), context.get(key)
                if old and new and old != new:
                    raise RecordError("作季信息与已有档案冲突", code="context_conflict", status=409)
                if old:
                    context.setdefault(key, old)
        return (plot["id"] if plot else None, season["id"] if season else None, int(season["version"]) if season else 0)

    @staticmethod
    def _validate_assignment_hint(hint, plots: list[dict]) -> dict | None:
        if hint is None:
            return None
        if not isinstance(hint, dict):
            raise RecordError("归属建议格式必须是对象", code="invalid_payload")
        unknown_keys = set(hint) - {"recommended_action", "candidate_plot_ids", "reason"}
        if unknown_keys:
            raise RecordError(f"归属建议包含未知字段：{', '.join(sorted(unknown_keys))}", code="invalid_payload")
        action = str(hint.get("recommended_action") or "unassigned").strip()
        if action not in {"use_existing", "create_new", "unassigned"}:
            raise RecordError("归属建议 recommended_action 必须是 use_existing / create_new / unassigned", code="invalid_payload")
        owned_ids = {p["id"] for p in plots}
        candidates: list[str] = []
        raw_candidates = hint.get("candidate_plot_ids")
        if raw_candidates is not None:
            if not isinstance(raw_candidates, list) or any(not isinstance(x, str) for x in raw_candidates):
                raise RecordError("candidate_plot_ids 必须是地块 ID 数组", code="invalid_payload")
            for cid in raw_candidates:
                clean = cid.strip()
                if clean and clean in owned_ids and clean not in candidates:
                    candidates.append(clean)
                    if len(candidates) >= 5:
                        break
        raw_reason = hint.get("reason")
        if raw_reason is not None and not isinstance(raw_reason, str):
            raise RecordError("归属建议 reason 必须是文本", code="invalid_payload")
        clean_reason = raw_reason.strip()[:300] if isinstance(raw_reason, str) and raw_reason.strip() else None
        return {"recommended_action": action, "candidate_plot_ids": candidates, "reason": clean_reason}

    def _read_preview_snapshot(self, raw_record, incoming, meta, context, plot_id, season_id, record_id, base_preview):
        basic = raw_record["basic_info"]
        season = raw_record["season_info"]
        pending = None
        pairs = (
            ("plot_name", basic, "plot_name"),
            ("area_mu", basic, "area_mu"),
            ("season_label", season, "season_label"),
            ("crop_type", season, "crop_type"),
            ("wheat_type", season, "wheat_type"),
        )
        with self.adb.read_tx() as conn:
            if record_id:
                if conn is None:
                    raise RecordError("农事记录不存在", code="record_not_found", status=404)
                origin = self._find_record_conn(conn, record_id)
                if origin.get("resolved_by"):
                    raise RecordError("待归属记录已被处理，请读取最新版本", code="pending_conflict", status=409)
                if origin.get("season_id"):
                    if season_id and season_id != origin["season_id"]:
                        raise RecordError("所选记录与作季不符", code="context_conflict", status=409)
                    plot_id, season_id = origin["plot_id"], origin["season_id"]
                else:
                    pending = origin
                    for group, values in (
                        (basic, origin["record"].get("basic_info", {})),
                        (season, origin["record"].get("season_info", {})),
                    ):
                        for key, value in values.items():
                            if value is not None:
                                group.setdefault(key, value)

            for key, group, field in pairs:
                if context.get(key) is not None and group.get(field) is not None and context[key] != group[field]:
                    raise RecordError(f"上下文 {key} 与本次事实冲突", code="context_conflict", status=409)
                if group.get(field) is not None:
                    context.setdefault(key, group[field])
            for key in ("plot_name", "season_label"):
                if key in context and (not isinstance(context[key], str) or not context[key].strip()):
                    raise RecordError(f"{key} 必须是非空文本")
            if (basic.get("plot_id") and plot_id and basic["plot_id"] != plot_id) or (
                season.get("season_id") and season_id and season["season_id"] != season_id
            ):
                raise RecordError("记录与选择的地块作季标识冲突", code="context_conflict", status=409)

            context_warnings: list[dict] = []
            state = self._read_context_conn(conn)
            pid, sid, version = self._resolve_context(
                state,
                context,
                plot_id or basic.get("plot_id"),
                season_id or season.get("season_id"),
                warnings=context_warnings,
            )
            if season.get("parent_season_id"):
                parent = next((row for row in state["seasons"] if row["id"] == season["parent_season_id"]), None)
                if not parent or not pid or parent["plot_id"] != pid:
                    raise RecordError("关联前季不存在或不属于本地块", code="context_conflict", status=409)

            season_base = self._read_season_delta_base(conn, sid) if (sid and conn is not None) else None

            base_pending_id = base_preview.get("pending_record_id") if base_preview is not None else None
            base_pending = None
            if base_pending_id and pending is None and conn is not None:
                u_row = conn.execute(
                    "SELECT * FROM unassigned_events WHERE pending_id = ? AND is_voided = 0",
                    (base_pending_id,),
                ).fetchone()
                if u_row is not None:
                    base_pending = self._unassigned_row_to_record(u_row)

            eff_area_mu = season_base["effective_area_mu"] if season_base else context.get("area_mu")
            confirmed_parcel_map = season_base["confirmed_parcel_map"] if season_base else {}

        return pid, sid, version, pending, season_base, base_pending, context_warnings, eff_area_mu, confirmed_parcel_map

    @staticmethod
    def _check_sowing_harvest_order(
        effective_profile: dict[str, Any],
        delta_events: list[dict[str, Any]],
        db_events_by_id: dict[str, dict[str, Any]] | None = None,
        *,
        check_existing_harvests: bool = False,
    ) -> None:
        sowing = effective_profile.get("sowing_info") or {}
        nursery, direct, transplant = (
            sowing.get("nursery_sowing_date"),
            sowing.get("field_sowing_date"),
            sowing.get("transplanting_date"),
        )
        if nursery and transplant and transplant < nursery:
            raise RecordError("移栽日期不能早于育秧落谷日期")
        established = max((d for d in (nursery, direct, transplant) if d), default=None)
        if not established:
            return
        delta_ids = {ev.get("event_id") for ev in delta_events if ev.get("event_id")}
        for ev in delta_events:
            if ev.get("category") == "harvest" and ev.get("date") and ev["date"] < established:
                raise RecordError("收获日期不能早于本季建植日期")
        if check_existing_harvests and db_events_by_id:
            for eid, ev in db_events_by_id.items():
                if eid not in delta_ids and ev.get("category") == "harvest" and ev.get("date") and ev["date"] < established:
                    raise RecordError("收获日期不能早于本季建植日期")

    @staticmethod
    def _build_delta_calc_record(
        effective_profile: dict[str, Any],
        profile_patch: dict[str, Any],
        delta_events: list[dict[str, Any]],
        meta: dict[str, Any],
        eff_area_mu: float | None,
    ) -> dict[str, Any]:
        """Build a minimal record containing ONLY this draft's profile_patch measurements + delta_events."""
        basic = dict(profile_patch.get("basic_info") or {})
        if eff_area_mu is not None:
            basic["area_mu"] = eff_area_mu
        eff_season = effective_profile.get("season_info") or {}
        s_info = dict(profile_patch.get("season_info") or {})
        for k in ("crop_type", "wheat_type"):
            if s_info.get(k) is None and eff_season.get(k) is not None:
                s_info[k] = eff_season[k]
        calc_base: dict[str, Any] = {
            "basic_info": basic,
            "season_info": s_info,
            "metadata": {"field_meta": meta},
        }
        for grp in ("sowing_info", "tillage_info", "water_management", "extensions"):
            if isinstance(profile_patch.get(grp), dict):
                calc_base[grp] = {k: v for k, v in profile_patch[grp].items() if v is not None}
        return record_with_events(calc_base, delta_events)

    def preview(
        self,
        session_id: str,
        data: dict[str, Any],
        *,
        context: dict[str, Any] | None = None,
        plot_id: str | None = None,
        season_id: str | None = None,
        record_id: str | None = None,
        base_preview: dict[str, Any] | None = None,
        assignment_hint: dict[str, Any] | None = None,
        attachment_versions: dict[str, str] | None = None,
        scope_sources: list[str] | None = None,
        from_agent: bool = False,
        retarget: bool = False,
    ) -> dict[str, Any]:
        if not session_id or not isinstance(data, dict):
            raise RecordError("会话及记录对象不能为空", code="invalid_identity")
        clean_hint = None
        if assignment_hint is not None:
            clean_hint = self._validate_assignment_hint(assignment_hint, self.context()["plots"])
        incoming = copy.deepcopy(record_payload(data))
        raw_record = incoming["record"]
        explicit_null_paths = collect_explicit_null_paths(raw_record)
        meta = validate_field_meta(raw_record.get("metadata", {}).get("field_meta", {}))
        meta.update(validate_field_meta(incoming.get("field_meta", {})))
        raw_record.setdefault("metadata", {})["field_meta"] = meta
        for key in ("record_id", "version", "created_at", "updated_at", "assignment_state", "completeness"):
            raw_record["metadata"].pop(key, None)

        context = copy.deepcopy(context or {})
        if not isinstance(context, dict) or set(context) - {"plot_name", "season_label", "area_mu", "crop_type", "wheat_type"}:
            raise RecordError("地块/作季上下文包含未知字段")
        if context.get("crop_type"):
            context["crop_type"], subtype = crop_identity(context["crop_type"])
            if subtype:
                context.setdefault("wheat_type", subtype)
        # Preserve original supplied context before DB resolution fills defaults
        supplied_context_keys = {k for k, v in context.items() if v is not None}
        raw_basic_supplied = copy.deepcopy(raw_record.get("basic_info", {}))
        raw_season_supplied = copy.deepcopy(raw_record.get("season_info", {}))

        basic = raw_record["basic_info"] = validate_fact_model(
            BasicInfo, raw_basic_supplied, meta, path="basic_info", tolerant=True,
        )
        season = raw_record["season_info"] = validate_fact_model(
            SeasonInfo, raw_season_supplied, meta, path="season_info", tolerant=True,
        )
        if "area_mu" in context:
            checked_area = validate_fact_model(
                BasicInfo, {"area_mu": context["area_mu"]}, meta, path="basic_info", tolerant=True,
            ).get("area_mu")
            if checked_area is None:
                context.pop("area_mu")
            else:
                context["area_mu"] = checked_area

        (
            pid, sid, version, pending, season_base, base_pending,
            context_warnings, eff_area_mu, confirmed_parcel_map,
        ) = self._read_preview_snapshot(
            raw_record, incoming, meta, context, plot_id, season_id, record_id, base_preview,
        )

        db_base_profile = copy.deepcopy(season_base["profile"]) if season_base else {}
        db_base_profile_meta = copy.deepcopy(season_base["profile_meta"]) if season_base else {}
        db_events_by_id = copy.deepcopy(season_base["events_by_id"]) if season_base else {}
        db_event_metas = copy.deepcopy(season_base["event_metas"]) if season_base else {}
        notices: list[dict[str, str]] = []

        if base_preview is not None:
            if (
                base_preview.get("schema_version") != DRAFT_SCHEMA_VERSION
                or not hmac.compare_digest(str(base_preview.get("digest") or ""), _digest(base_preview))
                or base_preview.get("session_id") != session_id
            ):
                raise RecordError("前轮预览不属于当前会话或结构已过期", code="preview_not_found", status=404)
            old_sid = base_preview.get("season_id")
            if not retarget and old_sid and sid and old_sid != sid:
                raise RecordError("前轮预览的作季已变化，请先确认/放弃旧草稿或显式指定 retarget/start_new", code="draft_target_mismatch", status=409)
            if not retarget and old_sid and old_sid == sid and int(base_preview.get("base_version", 0)) != version:
                rebase_conflicts = detect_rebase_conflicts(
                    draft=base_preview,
                    latest_profile=db_base_profile,
                    latest_events_by_id=db_events_by_id,
                    latest_season=season_base["season_row"] if season_base else {},
                    latest_eff_area_mu=eff_area_mu,
                )
                if rebase_conflicts:
                    raise RecordError(
                        "前轮预览所基于的作季已外部更新且存在冲突，请重新核对："
                        + "；".join(c["message"] for c in rebase_conflicts[:3]),
                        code="season_conflict",
                        status=409,
                        details={"conflicts": rebase_conflicts},
                    )
                notices.append({"field": "season", "message": f"目标作季已更新至版本 V{version}，已基于最新档案继承本稿增量。"})
            if base_pending is not None:
                pending = base_pending

        reference_year = (
            season.get("crop_year")
            or (db_base_profile.get("season_info") or {}).get("crop_year")
            or season_year(context.get("season_label"))
        )
        input_events = events_from_record(raw_record, meta)
        index_offset = len(input_events) if "events" in incoming else 0
        input_events.extend(incoming.get("events", []))

        input_record = validate_record(
            without_events(raw_record), exclude_unset=True, field_meta=meta, default_year=reference_year, tolerant=True,
        )
        incoming_profile_patch = extract_profile_patch(input_record, explicit_null_paths=explicit_null_paths)

        # Propagate explicitly supplied context fields (crop_type/wheat_type/area_mu) when not already set in record
        if "crop_type" in supplied_context_keys and context.get("crop_type") is not None:
            s_p = incoming_profile_patch.setdefault("season_info", {})
            if "crop_type" not in s_p:
                s_p["crop_type"] = context["crop_type"]
        if "wheat_type" in supplied_context_keys and context.get("wheat_type") is not None:
            s_p = incoming_profile_patch.setdefault("season_info", {})
            if "wheat_type" not in s_p:
                s_p["wheat_type"] = context["wheat_type"]
        if "area_mu" in supplied_context_keys and context.get("area_mu") is not None and not sid:
            b_p = incoming_profile_patch.setdefault("basic_info", {})
            if "area_mu" not in b_p:
                b_p["area_mu"] = context["area_mu"]

        explicit_notes_clear = (
            "notes" in incoming_profile_patch
            and incoming_profile_patch.get("notes") == []
            and bool(season_base or pending or base_preview is not None)
        )
        has_explicit_clear = any(val is None for _, val in iter_profile_patch_leaves(incoming_profile_patch))
        if (
            not meaningful(incoming_profile_patch)
            and not has_explicit_clear
            and not explicit_notes_clear
            and not input_events
            and not incoming.get("raw_inputs")
            and not any(info.get("raw") or info.get("issue") for info in meta.values())
        ):
            raise RecordError("没有可保存的农事信息", code="empty_confirmation")

        # Compose prior pending/draft profile patches (NEVER pulling another season's history!)
        prior_patch: dict[str, Any] = {}
        inherited_meta: dict[str, Any] = {}
        working_events_map: dict[str, dict[str, Any]] = {}
        for eid, ev in db_events_by_id.items():
            working_events_map[eid] = {k: v for k, v in ev.items() if k not in {"revision_no", "is_voided"}}

        if pending is not None and not pending.get("resolved_by"):
            p_meta = validate_field_meta(pending["record"].get("metadata", {}).get("field_meta", {}))
            p_events = events_from_record(pending["record"], p_meta)
            try:
                inherited_meta.update(bind_event_fields(p_meta, p_events))
            except ValueError as exc:
                raise RecordError(str(exc)) from exc
            p_prof = extract_profile_patch(without_events(pending["record"]))
            prior_patch = merge_profile_patch(prior_patch, p_prof)
            for pev in p_events:
                working_events_map[pev["event_id"]] = pev

        if base_preview is not None:
            prior_patch = merge_profile_patch(prior_patch, copy.deepcopy(base_preview.get("profile_patch") or {}))
            if retarget and base_preview.get("season_id") != sid:
                # Strip stale identity keys when retargeting an unsaved draft
                for grp, k in (("basic_info", "plot_id"), ("basic_info", "plot_name"), ("season_info", "season_id"), ("season_info", "season_label")):
                    if isinstance(prior_patch.get(grp), dict):
                        prior_patch[grp].pop(k, None)
                        if not prior_patch[grp]:
                            prior_patch.pop(grp, None)
            inherited_meta.update(copy.deepcopy(base_preview.get("field_meta") or {}))
            for bev in base_preview.get("events") or []:
                working_events_map[bev["event_id"]] = {
                    k: v for k, v in bev.items() if k not in {"intent", "target_event_id", "base_revision_no"}
                }

        # Only pull DB profile meta for paths actually touched by incoming/prior patch
        conflicts: list[dict[str, Any]] = []
        profile_patch = merge_profile_patch(prior_patch, incoming_profile_patch, conflicts=conflicts)
        # Also detect conflicts between incoming_profile_patch and latest DB profile for fields not already conflicting in prior_patch
        db_conflict_fields = {c["field"] for c in conflicts}
        db_conflicts: list[dict[str, Any]] = []
        effective_profile = apply_profile_patch(db_base_profile, profile_patch, conflicts=db_conflicts)
        for c in db_conflicts:
            if c["field"] not in db_conflict_fields:
                # Only warn if incoming actually modified this field (or it differs from DB)
                conflicts.append(c)

        for p_path, _ in iter_profile_patch_leaves(profile_patch):
            if p_path in db_base_profile_meta and p_path not in inherited_meta:
                inherited_meta[p_path] = copy.deepcopy(db_base_profile_meta[p_path])
        # Carry unresolved profile field issues from DB until resolved by a valid correction
        for pm_path, pm_info in db_base_profile_meta.items():
            if pm_info.get("issue") and pm_path not in inherited_meta:
                inherited_meta[pm_path] = copy.deepcopy(pm_info)

        # Pull DB event field_meta ONLY for target events referenced by supplement/correct
        for raw_ev in input_events:
            tid = raw_ev.get("target_event_id") or raw_ev.get("event_id")
            if isinstance(tid, str) and tid in db_event_metas:
                for mk, mv in db_event_metas[tid].items():
                    inherited_meta.setdefault(mk, copy.deepcopy(mv))

        eff_season_info = effective_profile.get("season_info") or {}
        normalized = normalize_events(
            input_events,
            meta,
            default_year=eff_season_info.get("crop_year") or reference_year,
            crop_type=eff_season_info.get("crop_type") or context.get("crop_type"),
            wheat_type=eff_season_info.get("wheat_type") or context.get("wheat_type"),
            index_offset=index_offset,
            inherited_meta=inherited_meta,
            tolerant=True,
        )

        # Record explicit profile clears in meta
        for npath in explicit_null_paths:
            for prev_k in list(meta):
                if prev_k == npath or prev_k.startswith(npath + "."):
                    meta.pop(prev_k, None)
            meta[npath] = {"state": "unknown", "raw": "用户明确清空", "source": "farmer_reported", "value": None}

        # P0-3: Model-proposed whole_season is ALWAYS downgraded to unknown during AgriPreview,
        # recorded in suggested_scopes for explicit confirmation in AgriDraftCard.
        suggested_scopes: dict[str, dict[str, Any]] = copy.deepcopy((base_preview or {}).get("suggested_scopes") or {})
        for event in normalized:
            eid = event["event_id"]
            if from_agent and event.get("parcel_scope") == "whole_season":
                path = event_path(eid, "parcel_scope")
                quote = meta.get(path, {}).get("raw")
                traceable = (
                    isinstance(quote, str)
                    and len(quote.strip()) >= 2
                    and quote.strip() not in (context.get("plot_name") or "")
                    and bool(scope_sources)
                    and any(quote in src for src in scope_sources)
                )
                suggested_scopes[eid] = {
                    "parcel_scope": "whole_season",
                    "raw": quote.strip() if traceable else None,
                }
                if event["intent"] == "add":
                    event["parcel_scope"] = "unknown"
                else:
                    event.pop("parcel_scope", None)
                meta.pop(path, None)
                notices.append({
                    "field": path,
                    "message": "模型建议范围为「整季全田」，为防误算暂按「尚不明确」不乘整季面积，请在草稿卡确认作业范围。",
                })
            elif not from_agent and event.get("parcel_scope") is not None:
                suggested_scopes.pop(eid, None)

        resolve_field_issues(incoming_profile_patch, meta)

        # Merge delta events against in-memory working map (for target patching & duplicate detection ONLY)
        _, new_delta, duplicates = merge_events(list(working_events_map.values()), normalized)

        # Assemble delta_events = new_delta + inherited unsaved events from base_preview (+ pending events if promoting)
        current_ids = {ev["event_id"] for ev in new_delta}
        delta_events: list[dict[str, Any]] = list(new_delta)
        inherited_ids: list[str] = []
        if base_preview:
            for prior in base_preview.get("events") or []:
                eid = prior["event_id"]
                if eid not in current_ids:
                    ev_copy = copy.deepcopy(prior)
                    if retarget and eid not in db_events_by_id:
                        ev_copy["intent"] = "add"
                        ev_copy.pop("base_revision_no", None)
                    inherited_ids.append(eid)
                    delta_events.append(ev_copy)
            duplicates.extend(d for d in base_preview.get("possible_duplicates") or [] if d["event_id"] in inherited_ids)
        if pending is not None and not pending.get("resolved_by"):
            existing_delta_ids = {ev["event_id"] for ev in delta_events}
            for pev in events_from_record(pending["record"]):
                if pev["event_id"] not in existing_delta_ids:
                    delta_events.append({**pev, "intent": "add"})

        # Validate ONLY effective_profile + delta_events (O(|draft|), never re-validating historical season events!)
        if pid:
            effective_profile.setdefault("basic_info", {})["plot_id"] = pid
        if sid:
            effective_profile.setdefault("season_info", {})["season_id"] = sid
        if context.get("plot_name"):
            effective_profile.setdefault("basic_info", {}).setdefault("plot_name", context["plot_name"])
        if context.get("season_label"):
            effective_profile.setdefault("season_info", {}).setdefault("season_label", context["season_label"])
        if context.get("area_mu") is not None:
            effective_profile.setdefault("basic_info", {})["area_mu"] = context["area_mu"]
        if context.get("crop_type") and not effective_profile.get("season_info", {}).get("crop_type"):
            effective_profile.setdefault("season_info", {})["crop_type"] = context["crop_type"]
        if context.get("wheat_type") and not effective_profile.get("season_info", {}).get("wheat_type"):
            effective_profile.setdefault("season_info", {})["wheat_type"] = context["wheat_type"]

        # Preserve intents & base_revision_no across validation
        intent_by_id = {ev["event_id"]: ev.get("intent", "add") for ev in delta_events}
        validated_delta_rec = validate_record(
            record_with_events(effective_profile, [{k: v for k, v in ev.items() if k not in {"intent", "target_event_id", "base_revision_no"}} for ev in delta_events]),
            field_meta=meta,
            tolerant=True,
        )
        validated_events_map = {ev["event_id"]: ev for ev in events_from_record(validated_delta_rec)}
        delta_events = []
        for eid, intent_val in intent_by_id.items():
            if eid not in validated_events_map:
                continue
            ev_out = {**validated_events_map[eid], "intent": intent_val}
            if eid in db_events_by_id and intent_val in ("supplement", "correct"):
                ev_out["base_revision_no"] = int(db_events_by_id[eid]["revision_no"])
            delta_events.append(ev_out)

        # Re-extract validated values back into profile_patch (preserving explicit None clears!)
        for leaf_path, leaf_val in list(iter_profile_patch_leaves(profile_patch)):
            if leaf_val is None:
                continue
            parts = leaf_path.split(".")
            cur_val = validated_delta_rec
            for part in parts:
                cur_val = cur_val.get(part) if isinstance(cur_val, dict) else None
            # Update profile_patch leaf to validated normalized form (or drop if rejected by tolerant validation)
            target_node = profile_patch
            for part in parts[:-1]:
                target_node = target_node[part]
            if cur_val is None:
                # Tolerant validation popped invalid value and recorded an issue in meta
                target_node.pop(parts[-1], None)
            else:
                target_node[parts[-1]] = copy.deepcopy(cur_val)
        # Clean empty section dicts in profile_patch
        for sec in list(profile_patch):
            if isinstance(profile_patch[sec], dict) and not profile_patch[sec]:
                profile_patch.pop(sec, None)

        self._check_sowing_harvest_order(
            validated_delta_rec,
            delta_events,
            db_events_by_id,
            check_existing_harvests=("sowing_info" in profile_patch),
        )

        # Keep ONLY field_meta for paths touched by this draft (profile_patch, delta_events, or incoming issues/meta)
        delta_event_ids = {ev["event_id"] for ev in delta_events}
        profile_patch_paths = {p for p, _ in iter_profile_patch_leaves(profile_patch)}
        pruned_meta: dict[str, Any] = {}
        event_index = {ev["event_id"]: ev for ev in delta_events}
        holder = {**validated_delta_rec, "events": event_index, "context": context}
        for path, info in meta.items():
            parts = path_parts(path)
            if parts[0] == ("field", "events"):
                if len(parts) < 2 or parts[1][0] != "event":
                    raise RecordError("事件字段状态必须绑定事件标识", code="event_not_found")
                if parts[1][1] not in event_index:
                    # Drop stale historical event meta if not in this draft; reject only if explicitly supplied for nonexistent event
                    if parts[1][1] not in db_events_by_id:
                        raise RecordError("字段状态引用的事件不存在", code="event_not_found")
                    continue
            else:
                if path not in profile_patch_paths and not any(path.startswith(p + ".") or p.startswith(path + ".") for p in profile_patch_paths):
                    if not info.get("issue") and not info.get("raw") and info.get("state") == "known":
                        continue
            value = field_value(holder, path)
            if known_field(value) and path not in explicit_null_paths:
                if info.get("issue"):
                    issue = info["issue"]
                    info = copy.deepcopy(inherited_meta.get(path, {}))
                    info["issue"] = issue
                info = {**info, "state": "known", "value": copy.deepcopy(value)}
                if info.get("source") in (None, "unknown"):
                    info["source"] = "farmer_reported"
                if isinstance(value, dict) and value.get("raw"):
                    info["raw"] = value["raw"]
            elif info.get("state", "known") == "known":
                info = {**info, "state": "unknown", "value": None}
            pruned_meta[path] = info
        meta = pruned_meta

        # Validate selected_parcels against confirmed season parcels if season exists
        event_selected_areas_mu: dict[str, float] = {}
        for ev in delta_events:
            p_uids = ev.get("parcel_uids") or []
            if p_uids:
                if ev.get("parcel_scope") in (None, "unknown"):
                    ev["parcel_scope"] = "selected_parcels"
                if sid:
                    unconfirmed = [u for u in p_uids if u not in confirmed_parcel_map]
                    if unconfirmed:
                        raise RecordError(
                            f"农事事件关联的田块尚未确认为本季实种（confirmed）：{', '.join(unconfirmed[:5])}",
                            code="unconfirmed_event_parcel",
                            status=409,
                        )
                    event_selected_areas_mu[ev["event_id"]] = sum(confirmed_parcel_map[u] for u in p_uids)

        missing, assignment_questions = [], []
        for key, path, message in (
            ("plot_name", "basic_info.plot_name", "这次记录属于哪块地？暂不回答也可保存为待归属记录。"),
            ("crop_type", "season_info.crop_type", "这次记录的是水稻还是小麦？可稍后补充。"),
            ("season_label", "season_info.season_label", "这次属于哪一季？不明确时先单独保存，避免串季。"),
        ):
            if not context.get(key):
                question = {"field": f"context.{key}", "message": message, "required_for_archive": True}
                missing.append(question)
                if not question_suppressed(meta, path) and not question_suppressed(meta, f"context.{key}"):
                    assignment_questions.append(question)

        questions = [*assignment_questions, *optional_questions(delta_events, meta)][:2]
        warnings = [*context_warnings, *conflicts, *validation_warnings(meta)]
        for path, info in meta.items():
            source = info.get("source")
            if source not in {"context_year", "relative_date", "model_derived"} or not info.get("value"):
                continue
            if inherited_meta.get(path) == info:
                continue
            message = f"原述“{info.get('raw', '')}”按参照转换为 {info['value']}。"
            if source == "model_derived":
                warnings.append({"field": path, "message": message + "请核对。"})
            else:
                notices.append({"field": path, "message": message})

        # Keep ONLY this draft's sources & raw_inputs (NEVER copying historical season sources!)
        event_sources = [{"kind": "structured", "raw": encode(incoming["events"]), "processor": "event_input"}] if incoming.get("events") else []
        if incoming.get("field_meta"):
            event_sources.append({"kind": "structured", "raw": encode(incoming["field_meta"]), "processor": "field_meta_input"})
        raw_inputs = list(dict.fromkeys([
            *(base_preview.get("raw_inputs") or [] if base_preview else []),
            *(pending.get("raw_inputs") or [] if pending else []),
            *(incoming.get("raw_inputs") or []),
        ]))
        if any(not isinstance(text, str) for text in raw_inputs):
            raise RecordError("原始输入必须为文本数组")
        if sum(len(text) for text in raw_inputs) > 32 * 1024:
            raise RecordError("原始输入超过32K字符，请拆分记录", code="input_too_large", status=413)

        sources = _sources([
            *(base_preview.get("sources") or [] if base_preview else []),
            *(pending.get("sources") or [] if pending else []),
            *raw_record["metadata"].get("sources", []),
            *incoming.get("sources", []),
            *event_sources,
            *[{"kind": "text", "raw": text} for text in raw_inputs],
        ])
        current_source_ids = [
            source["id"] for source in sources
            if source.get("processor") == "event_input" and any(source["raw"] == value["raw"] for value in event_sources)
        ]
        for event in delta_events:
            if event["event_id"] in current_ids:
                event["source_ids"] = list(dict.fromkeys([*event.get("source_ids", []), *current_source_ids]))

        if base_preview:
            for warning in base_preview.get("warnings") or []:
                if not warning.get("code") and warning not in warnings:
                    warnings.append(warning)

        check_sowing = bool(profile_patch.get("sowing_info") or (base_preview or {}).get("check_sowing"))
        warnings.extend(agronomy_warnings(validated_delta_rec, delta_events, check_sowing=check_sowing))
        unknowns = [path for path, value in meta.items() if value.get("state") in {"unknown", "unrecorded", "not_implemented"}]
        mode = "unassigned" if missing else "assigned"

        delta_calc_record = self._build_delta_calc_record(validated_delta_rec, profile_patch, delta_events, meta, eff_area_mu)
        calc = calculated_view(
            delta_calc_record,
            area_context={
                "effective_area_mu": eff_area_mu,
                "event_selected_areas_mu": event_selected_areas_mu,
            },
        )
        att_versions = {
            s["attachment_id"]: s["attachment_version"]
            for s in sources
            if s.get("attachment_id") and s.get("attachment_version")
        }
        if attachment_versions:
            att_versions.update(attachment_versions)

        base_profile_values = capture_base_profile_values(db_base_profile, profile_patch)
        kept_evidence = copy.deepcopy(base_preview.get("field_evidence") or []) if base_preview else []

        snapshot: dict[str, Any] = {
            "schema_version": DRAFT_SCHEMA_VERSION,
            "id": str(uuid.uuid4()),
            "session_id": session_id,
            "status": "preview",
            "can_save": True,
            "save_mode": mode,
            "created_at": _now(),
            "expires_at": (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=PREVIEW_SECONDS)).isoformat(),
            "plot_id": pid,
            "season_id": sid,
            "base_version": version,
            "base_effective_area_mu": eff_area_mu,
            "pending_record_id": pending["id"] if pending else None,
            "profile_patch": profile_patch,
            "base_profile_values": base_profile_values,
            "events": delta_events,
            "inherited_event_ids": inherited_ids,
            "suggested_scopes": {k: v for k, v in suggested_scopes.items() if k in delta_event_ids},
            "notices": notices,
            "check_sowing": check_sowing,
            "context": context,
            "field_meta": meta,
            "sources": sources,
            "field_evidence": kept_evidence,
            "attachment_versions": att_versions,
            "raw_inputs": raw_inputs,
            "warnings": warnings,
            "missing_fields": missing,
            "questions": questions,
            "unknown_fields": unknowns,
            "possible_duplicates": duplicates,
            "calculated": calc,
        }
        if clean_hint is not None:
            snapshot["assignment_hint"] = clean_hint
        snapshot["digest"] = _digest(snapshot)
        snapshot["markdown"] = _markdown(snapshot)
        return snapshot

    def _apply_event_patch(self, candidate: dict, patch: dict, category: str) -> set[str]:
        from .schema import Measurement, measurement as parse_measurement

        changed_fields: set[str] = set()
        if "date" in patch:
            raw_date = patch["date"]
            if raw_date in (None, ""):
                candidate.pop("date", None)
                candidate.pop("date_raw", None)
            elif isinstance(raw_date, str):
                cleaned = raw_date.strip()
                try:
                    dt.date.fromisoformat(cleaned)
                except ValueError as exc:
                    raise RecordError("日期格式须为 YYYY-MM-DD", code="invalid_payload") from exc
                candidate["date"] = cleaned
                candidate["date_raw"] = cleaned
            else:
                raise RecordError("日期必须是 YYYY-MM-DD 字符串或为空", code="invalid_payload")
            changed_fields.update({"date", "date_raw"})

        if "date_raw" in patch and "date" not in patch:
            val = patch["date_raw"]
            if val in (None, ""):
                candidate.pop("date_raw", None)
            elif isinstance(val, str):
                candidate["date_raw"] = val.strip()
            else:
                raise RecordError("时间原述必须是文本", code="invalid_payload")
            changed_fields.add("date_raw")

        if "notes" in patch:
            val = patch["notes"]
            if val in (None, ""):
                candidate.pop("notes", None)
            elif isinstance(val, str):
                candidate["notes"] = val.strip()
            else:
                raise RecordError("备注必须是文本", code="invalid_payload")
            changed_fields.add("notes")

        content_field = _EVENT_PRIMARY_LABEL_FIELD.get(category)
        if "content" in patch and content_field:
            val = patch["content"]
            if val in (None, ""):
                candidate.pop(content_field, None)
            elif isinstance(val, str):
                candidate[content_field] = val.strip()
            else:
                raise RecordError("操作内容必须是文本", code="invalid_payload")
            changed_fields.add(content_field)

        qty_field = _EVENT_QUANTITY_FIELD.get(category)
        if "quantity" in patch and qty_field:
            val = patch["quantity"]
            if val in (None, ""):
                candidate.pop(qty_field, None)
            else:
                try:
                    parsed = parse_measurement(val)
                except ValueError as exc:
                    raise RecordError(f"用量或金额无效：{exc}", code="invalid_payload") from exc
                if not meaningful(parsed):
                    candidate.pop(qty_field, None)
                else:
                    candidate[qty_field] = parsed
            changed_fields.add(qty_field)

        model_cls = MODELS[category]
        allowed_fields = set(model_cls.model_fields.keys()) | {"cost_category"} if category == "cost" else set(model_cls.model_fields.keys())
        ignored_meta = {
            "plot_id", "season_id", "record_id", "expected_version", "category", "event_id",
            "deleted", "date", "date_raw", "notes", "content", "quantity", "source_ids",
            "intent", "target_event_id",
        }
        for key, value in patch.items():
            if key in ignored_meta:
                continue
            # 旧表单的 quantity 表示销售收入，售出实物数量须独立传入。
            if category == "sale" and key == "sold_quantity":
                key = "quantity"
            if key not in allowed_fields:
                raise RecordError(f"包含当前农事类别不支持的字段：{key}", code="invalid_payload")
            if key == "parcel_scope" and value in ("unknown", "whole_season"):
                if "parcel_uids" not in patch:
                    candidate.pop("parcel_uids", None)
                if "covered_area_mu" not in patch:
                    candidate.pop("covered_area_mu", None)
            if value is None or value == "":
                candidate.pop(key, None)
            elif key in ("quantity", "dosage", "water_quantity", "spray_water_quantity", "amount", "unit_price", "reported_revenue"):
                try:
                    parsed_m = Measurement.model_validate(value).model_dump(mode="json", exclude_none=True)
                except Exception as exc:
                    raise RecordError(f"数量格式无效（{key}）：{exc}", code="invalid_payload") from exc
                if not meaningful(parsed_m):
                    candidate.pop(key, None)
                else:
                    candidate[key] = parsed_m
            else:
                candidate[key] = copy.deepcopy(value)
            changed_fields.add(key)
        return changed_fields

    def patch_preview(self, session_id: str, current_preview: dict[str, Any], patch: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """
        Apply structured user edits to a v2 delta preview.

        Returns `(updated_preview, rebased)`.
        - Rejects expired drafts (`409 preview_expired`) and missing/stale `expected_digest` (`409 preview_changed`).
        - Never pulls old season profile on cross-season switches.
        - On same-season version advance, runs 3-way conflict detection: raises `409 season_conflict` on overlap,
          or cleanly rebases onto latest DB state and returns `rebased=True` so UI pauses before confirm.
        """
        from .evidence import prune_field_evidence

        if not isinstance(patch, dict):
            raise RecordError("草稿修改内容必须是对象", code="invalid_payload")
        if not isinstance(current_preview, dict) or current_preview.get("schema_version") != DRAFT_SCHEMA_VERSION:
            raise RecordError("草稿结构版本已过期，请重新生成预览", code="preview_changed", status=409)
        if current_preview.get("session_id") != session_id:
            raise RecordError("预览不属于当前会话", code="preview_not_found", status=404)
        if dt.datetime.fromisoformat(current_preview["expires_at"]) <= dt.datetime.now(dt.timezone.utc):
            raise RecordError("草稿已过期，请重新生成预览或放弃", code="preview_expired", status=409)

        exp_digest = patch.get("expected_digest")
        if not isinstance(exp_digest, str) or not hmac.compare_digest(str(current_preview.get("digest") or ""), exp_digest):
            raise RecordError("草稿已更新，请重新核对后再修改", code="preview_changed", status=409)

        allowed_keys = {
            "assignment_mode", "plot_id", "plot_name", "area_mu",
            "season_id", "season_label", "crop_type", "wheat_type", "variety_name",
            "start_date", "end_date",
            "events", "expected_digest",
        }
        unknown_keys = set(patch) - allowed_keys
        if unknown_keys:
            raise RecordError(f"草稿修改包含未知字段：{', '.join(sorted(unknown_keys))}", code="invalid_payload")

        meta = validate_field_meta(copy.deepcopy(current_preview.get("field_meta") or {}))
        context = copy.deepcopy(current_preview.get("context") or {})
        sources = copy.deepcopy(current_preview.get("sources") or [])
        profile_patch = copy.deepcopy(current_preview.get("profile_patch") or {})
        suggested_scopes = copy.deepcopy(current_preview.get("suggested_scopes") or {})
        edited_paths: set[str] = set()

        if "area_mu" in patch:
            raw_area = patch["area_mu"]
            edited_paths.add("basic_info.area_mu")
            if raw_area in (None, ""):
                context.pop("area_mu", None)
                profile_patch.setdefault("basic_info", {})["area_mu"] = None
            else:
                try:
                    checked_area = BasicInfo.model_validate({"area_mu": raw_area}).area_mu
                except ValueError as exc:
                    raise RecordError(f"地块面积无效：{exc}", code="invalid_payload") from exc
                context["area_mu"] = checked_area
                profile_patch.setdefault("basic_info", {})["area_mu"] = checked_area

        if "crop_type" in patch or "wheat_type" in patch:
            req_crop = patch.get("crop_type") if "crop_type" in patch else context.get("crop_type")
            req_sub = patch.get("wheat_type") if "wheat_type" in patch else (
                None if ("crop_type" in patch and patch.get("crop_type") != "wheat") else context.get("wheat_type")
            )
            base_crop, base_subtype, _ = self._normalize_crop(req_crop, req_sub)
            s_patch = profile_patch.setdefault("season_info", {})
            if "crop_type" in patch:
                edited_paths.add("season_info.crop_type")
                if base_crop is None:
                    context.pop("crop_type", None)
                    s_patch["crop_type"] = None
                else:
                    context["crop_type"] = base_crop
                    s_patch["crop_type"] = base_crop
            if "wheat_type" in patch or (base_crop != "wheat" and "crop_type" in patch):
                edited_paths.add("season_info.wheat_type")
                if base_subtype is None:
                    context.pop("wheat_type", None)
                    s_patch["wheat_type"] = None
                else:
                    context["wheat_type"] = base_subtype
                    s_patch["wheat_type"] = base_subtype

        if "variety_name" in patch:
            raw_var = patch["variety_name"]
            edited_paths.add("season_info.variety_name")
            s_patch = profile_patch.setdefault("season_info", {})
            if raw_var in (None, ""):
                s_patch["variety_name"] = None
                meta["season_info.variety_name"] = {"state": "unknown", "raw": "用户明确清空", "source": "manual_draft", "value": None}
            elif isinstance(raw_var, str):
                clean_var = raw_var.strip()
                if clean_var:
                    s_patch["variety_name"] = clean_var
                    meta["season_info.variety_name"] = {"state": "known", "value": clean_var, "source": "manual_draft"}
                else:
                    s_patch["variety_name"] = None
                    meta["season_info.variety_name"] = {"state": "unknown", "raw": "用户明确清空", "source": "manual_draft", "value": None}
            else:
                raise RecordError("作物品种必须是文本", code="invalid_payload")

        for dkey in ("start_date", "end_date"):
            if dkey in patch:
                raw_d = patch[dkey]
                edited_paths.add(f"season_info.{dkey}")
                s_patch = profile_patch.setdefault("season_info", {})
                if raw_d in (None, ""):
                    s_patch[dkey] = None
                    meta[f"season_info.{dkey}"] = {"state": "unknown", "raw": "用户明确清空", "source": "manual_draft", "value": None}
                elif isinstance(raw_d, str) and raw_d.strip():
                    cleaned_d = raw_d.strip()
                    try:
                        dt.date.fromisoformat(cleaned_d)
                    except ValueError as exc:
                        raise RecordError(f"作季日期须为 YYYY-MM-DD（{dkey}）", code="invalid_payload") from exc
                    s_patch[dkey] = cleaned_d
                    meta[f"season_info.{dkey}"] = {"state": "known", "value": cleaned_d, "source": "manual_draft"}
                else:
                    raise RecordError(f"作季日期须为 YYYY-MM-DD（{dkey}）", code="invalid_payload")

        mode_val = patch.get("assignment_mode")
        if mode_val is not None and mode_val not in {"existing_plot", "new_plot", "unassigned"}:
            raise RecordError("归属方式必须是 existing_plot / new_plot / unassigned", code="invalid_payload")

        area_warnings: list[dict] = []
        notices: list[dict] = list(current_preview.get("notices") or [])
        rebased = False
        old_season_id = current_preview.get("season_id")
        old_plot_id = current_preview.get("plot_id")

        with self.adb.read_tx() as conn:
            state = self._read_context_conn(conn)
            if mode_val is None:
                if patch.get("plot_id"):
                    mode_val = "existing_plot"
                elif patch.get("plot_name") and any(p["name"] == str(patch["plot_name"]).strip() for p in state["plots"]):
                    mode_val = "existing_plot"
                elif current_preview.get("save_mode") == "assigned":
                    mode_val = "existing_plot" if current_preview.get("plot_id") else "new_plot"
                else:
                    mode_val = "unassigned"

            pid = sid = None
            version = 0
            missing = []
            if mode_val == "unassigned":
                if "plot_name" in patch:
                    pn = patch["plot_name"]
                    if pn in (None, "") or not str(pn).strip():
                        context.pop("plot_name", None)
                    else:
                        context["plot_name"] = str(pn).strip()
                if "season_label" in patch:
                    sl = patch["season_label"]
                    if sl in (None, "") or not str(sl).strip():
                        context.pop("season_label", None)
                    else:
                        context["season_label"] = str(sl).strip()
                save_mode = "unassigned"
                missing = [{"field": "context.plot_name", "message": "暂不关联地块，将保存为待归属记录。", "required_for_archive": True}]
            elif mode_val == "existing_plot":
                req_pid = patch.get("plot_id")
                plot = None
                if req_pid:
                    plot = next((p for p in state["plots"] if p["id"] == req_pid), None)
                elif patch.get("plot_name"):
                    plot = next((p for p in state["plots"] if p["name"] == str(patch["plot_name"]).strip()), None)
                elif current_preview.get("plot_id"):
                    plot = next((p for p in state["plots"] if p["id"] == current_preview["plot_id"]), None)
                if plot is None:
                    raise RecordError("所选地块不存在", code="plot_not_found", status=404)
                pid = plot["id"]
                context["plot_name"] = plot["name"]

                req_sid = patch.get("season_id")
                season = None
                if req_sid and req_sid != "__new__":
                    season = next((s for s in state["seasons"] if s["id"] == req_sid and s["plot_id"] == pid), None)
                    if season is None:
                        raise RecordError("作季不存在或不属于所选地块", code="season_not_found", status=404)
                elif "season_id" in patch and req_sid in (None, "", "__new__"):
                    raw_slabel = patch["season_label"] if "season_label" in patch else context.get("season_label")
                    clean_slabel = raw_slabel.strip() if isinstance(raw_slabel, str) and raw_slabel.strip() else "未分作季"
                    season = next((s for s in state["seasons"] if s["plot_id"] == pid and s["label"] == clean_slabel), None)
                elif "season_label" in patch:
                    raw_slabel = patch["season_label"]
                    clean_slabel = raw_slabel.strip() if isinstance(raw_slabel, str) and raw_slabel.strip() else "未分作季"
                    season = next((s for s in state["seasons"] if s["plot_id"] == pid and s["label"] == clean_slabel), None)
                elif old_season_id and pid == old_plot_id:
                    season = next((s for s in state["seasons"] if s["id"] == old_season_id and s["plot_id"] == pid), None)
                else:
                    raw_slabel = context.get("season_label")
                    clean_slabel = raw_slabel.strip() if isinstance(raw_slabel, str) and raw_slabel.strip() else "未分作季"
                    season = next((s for s in state["seasons"] if s["plot_id"] == pid and s["label"] == clean_slabel), None)

                archive_area = (season.get("ledger_area_mu") if season else None) or plot.get("area_mu")
                if archive_area is not None:
                    reported_area = context.get("area_mu")
                    if reported_area is not None and not math.isclose(reported_area, archive_area, rel_tol=1e-9):
                        area_warnings.append(_area_mismatch_warning(plot["name"], archive_area, reported_area))
                    context["area_mu"] = archive_area

                if season is not None:
                    if season.get("status") in ("locked", "archived"):
                        raise RecordError(f"作季「{season['label']}」已封存，无法归入或修改", code="season_locked", status=409)
                    old_crop = season.get("crop_type")
                    old_sub = season.get("wheat_type")
                    s_patch_crop = (profile_patch.get("season_info") or {}).get("crop_type")
                    s_patch_sub = (profile_patch.get("season_info") or {}).get("wheat_type")
                    check_crop = s_patch_crop if "crop_type" in patch else (s_patch_crop if season["id"] == old_season_id else None)
                    check_sub = s_patch_sub if "wheat_type" in patch else (s_patch_sub if season["id"] == old_season_id else None)
                    if (old_crop and check_crop and old_crop != check_crop) or (old_sub and check_sub and old_sub != check_sub):
                        raise RecordError("作物类型与所选作季档案冲突", code="season_conflict", status=409)
                    if old_crop:
                        context["crop_type"] = old_crop
                    if old_sub:
                        context["wheat_type"] = old_sub
                    elif old_crop == "rice":
                        context.pop("wheat_type", None)
                    sid = season["id"]
                    version = int(season["version"])
                    context["season_label"] = season["label"]
                else:
                    raw_slabel = patch["season_label"] if "season_label" in patch else context.get("season_label")
                    clean_slabel = raw_slabel.strip() if isinstance(raw_slabel, str) and raw_slabel.strip() else "未分作季"
                    context["season_label"] = clean_slabel
                save_mode = "assigned"
            else:  # new_plot
                raw_pname = patch["plot_name"] if "plot_name" in patch else context.get("plot_name")
                if not isinstance(raw_pname, str) or not raw_pname.strip():
                    raise RecordError("新建地块必须填写地块名称", code="invalid_payload")
                clean_pname = raw_pname.strip()
                if any(p["name"] == clean_pname for p in state["plots"]):
                    raise RecordError(f"地块「{clean_pname}」已存在，请切换为关联已有地块", code="context_conflict", status=409)
                context["plot_name"] = clean_pname
                raw_slabel = patch["season_label"] if "season_label" in patch else context.get("season_label")
                clean_slabel = raw_slabel.strip() if isinstance(raw_slabel, str) and raw_slabel.strip() else "未分作季"
                context["season_label"] = clean_slabel
                save_mode = "assigned"

            if save_mode == "assigned" and not context.get("crop_type"):
                missing.append({"field": "context.crop_type", "message": "作季尚未设定具体作物类型（可先归档为未分作季，后续随时补充）。", "required_for_archive": False})

            season_base = self._read_season_delta_base(conn, sid) if (sid and conn is not None) else None
            db_base_profile = copy.deepcopy(season_base["profile"]) if season_base else {}
            db_events_by_id = copy.deepcopy(season_base["events_by_id"]) if season_base else {}
            confirmed_parcel_map = season_base["confirmed_parcel_map"] if season_base else {}
            eff_area_mu: float | None = (
                season_base["effective_area_mu"]
                if (season_base and season_base["effective_area_mu"] is not None)
                else (float(context["area_mu"]) if context.get("area_mu") is not None else None)
            )
            eff_area_source: str | None = season_base["effective_area_source"] if season_base else None

            # Target switched: NEVER carry source season's identity/stale profile into target season!
            switched_target = (sid != old_season_id) or (pid != old_plot_id)
            if switched_target:
                for grp, k in (("basic_info", "plot_id"), ("basic_info", "plot_name"), ("basic_info", "area_mu"), ("season_info", "season_id"), ("season_info", "season_label")):
                    if grp == "basic_info" and k == "area_mu" and "area_mu" in patch:
                        continue
                    if isinstance(profile_patch.get(grp), dict):
                        profile_patch[grp].pop(k, None)
                        if not profile_patch[grp]:
                            profile_patch.pop(grp, None)
                if sid and isinstance(profile_patch.get("season_info"), dict):
                    # If target season already defines crop/wheat and user didn't explicitly edit it in this PATCH,
                    # don't let old season's auto-copied crop overwrite or conflict.
                    if "crop_type" not in patch and season_base and season_base["season_row"].get("crop_type"):
                        profile_patch["season_info"].pop("crop_type", None)
                    if "wheat_type" not in patch and season_base and season_base["season_row"].get("wheat_type"):
                        profile_patch["season_info"].pop("wheat_type", None)
                    if not profile_patch["season_info"]:
                        profile_patch.pop("season_info", None)
            elif sid and sid == old_season_id and int(current_preview.get("base_version", 0)) != version:
                rebase_conflicts = detect_rebase_conflicts(
                    draft=current_preview,
                    latest_profile=db_base_profile,
                    latest_events_by_id=db_events_by_id,
                    latest_season=season_base["season_row"] if season_base else {},
                    latest_eff_area_mu=eff_area_mu,
                )
                if rebase_conflicts:
                    raise RecordError(
                        "目标作季已在其他位置更新且与当前草稿存在冲突，请重新核对："
                        + "；".join(c["message"] for c in rebase_conflicts[:3]),
                        code="season_conflict",
                        status=409,
                        details={"conflicts": rebase_conflicts},
                    )
                rebased = True
                rebase_msg = f"目标作季已更新至版本 V{version}，已保留最新档案并重新核对本稿增量，请再次确认后保存。"
                if not any(n.get("message") == rebase_msg for n in notices):
                    notices.append({"field": "season", "message": rebase_msg})

        current_delta = copy.deepcopy(current_preview.get("events") or [])
        delta_by_id = {ev["event_id"]: ev for ev in current_delta if ev.get("event_id")}

        if "events" in patch:
            raw_ev_patches = patch["events"]
            if not isinstance(raw_ev_patches, list):
                raise RecordError("events 修改项必须是数组", code="invalid_payload")
            next_delta: list[dict] = []
            seen_ids: set[str] = set()
            for item in raw_ev_patches:
                if not isinstance(item, dict):
                    raise RecordError("事件项必须是对象", code="invalid_payload")
                eid = item.get("event_id")
                if item.get("deleted") is True:
                    if isinstance(eid, str) and eid:
                        seen_ids.add(eid)
                        suggested_scopes.pop(eid, None)
                        prefix = f'events[{json.dumps(eid, ensure_ascii=False)}]'
                        meta = {k: v for k, v in meta.items() if k != prefix and not k.startswith(prefix + ".")}
                    continue

                existing_ev = (delta_by_id.get(eid) or db_events_by_id.get(eid)) if isinstance(eid, str) and eid else None
                if existing_ev is not None:
                    seen_ids.add(eid)
                    old_cat = existing_ev["category"]
                    new_cat = str(item.get("category") or old_cat)
                    if new_cat not in SECTIONS:
                        raise RecordError(f"无效的农事类别：{new_cat}", code="invalid_payload")
                    in_target_db = bool(sid and eid in db_events_by_id)
                    if save_mode != "assigned" or not in_target_db:
                        intent = existing_ev.get("intent", "add") if (not switched_target and eid in delta_by_id) else "add"
                    else:
                        intent = existing_ev.get("intent", "correct")
                        if intent == "add":
                            intent = "correct"
                    base_rev_no = int(db_events_by_id[eid]["revision_no"]) if in_target_db else None

                    if new_cat != old_cat:
                        common_keep = {
                            k: existing_ev[k]
                            for k in (
                                "event_id", "date", "date_raw", "end_date", "growth_stage", "notes", "source_ids",
                                "parcel_scope", "parcel_uids", "covered_area_mu", "operation_group", "rate_tiers",
                            )
                            if k in existing_ev
                        }
                        candidate = {**common_keep, "category": new_cat}
                        prefix = f'events[{json.dumps(eid, ensure_ascii=False)}]'
                        allowed_after_cat = set(MODELS[new_cat].model_fields.keys())
                        if new_cat == "cost":
                            allowed_after_cat.add("cost_category")
                        meta = {
                            k: v for k, v in meta.items()
                            if not k.startswith(prefix + ".") or k[len(prefix) + 1:].split("[")[0].split(".")[0] in allowed_after_cat
                        }
                    else:
                        candidate = {k: v for k, v in existing_ev.items() if k not in ("intent", "target_event_id", "base_revision_no", "revision_no", "is_voided")}
                    changed = self._apply_event_patch(candidate, item, new_cat)
                    if "parcel_scope" in changed:
                        suggested_scopes.pop(eid, None)
                    for fname in changed:
                        fpath = event_path(eid, fname)
                        edited_paths.add(fpath)
                        val = candidate.get(fname)
                        if known_field(val):
                            meta[fpath] = {"state": "known", "value": copy.deepcopy(val), "source": "manual_draft"}
                        else:
                            meta.pop(fpath, None)
                    ev_entry = {**candidate, "intent": intent}
                    if base_rev_no is not None and intent in ("supplement", "correct"):
                        ev_entry["base_revision_no"] = base_rev_no
                    next_delta.append(ev_entry)
                else:
                    new_cat = str(item.get("category") or "")
                    if new_cat not in SECTIONS:
                        raise RecordError(f"新增事件必须指定有效的农事类别：{new_cat}", code="invalid_payload")
                    new_eid = eid.strip() if isinstance(eid, str) and eid.strip() else str(uuid.uuid4())
                    seen_ids.add(new_eid)
                    candidate = {"event_id": new_eid, "category": new_cat}
                    changed = self._apply_event_patch(candidate, item, new_cat)
                    for fname in changed:
                        fpath = event_path(new_eid, fname)
                        edited_paths.add(fpath)
                        val = candidate.get(fname)
                        if known_field(val):
                            meta[fpath] = {"state": "known", "value": copy.deepcopy(val), "source": "manual_draft"}
                    next_delta.append({**candidate, "intent": "add"})

            for old_ev in current_delta:
                oeid = old_ev.get("event_id")
                if oeid and oeid not in seen_ids:
                    suggested_scopes.pop(oeid, None)
                    prefix = f'events[{json.dumps(oeid, ensure_ascii=False)}]'
                    meta = {k: v for k, v in meta.items() if k != prefix and not k.startswith(prefix + ".")}
            current_delta = next_delta
        else:
            reconciled_delta: list[dict] = []
            for old_ev in current_delta:
                ev_copy = copy.deepcopy(old_ev)
                ev_copy.pop("target_event_id", None)
                oeid = ev_copy.get("event_id")
                if save_mode != "assigned" or oeid not in db_events_by_id:
                    ev_copy["intent"] = "add"
                    ev_copy.pop("base_revision_no", None)
                elif ev_copy.get("intent") in ("supplement", "correct"):
                    ev_copy["base_revision_no"] = int(db_events_by_id[oeid]["revision_no"])
                reconciled_delta.append(ev_copy)
            current_delta = reconciled_delta

        # Overlay profile_patch onto latest DB profile ONLY in memory for strict validation
        effective_profile = apply_profile_patch(db_base_profile, profile_patch)
        if pid:
            effective_profile.setdefault("basic_info", {})["plot_id"] = pid
        else:
            (effective_profile.get("basic_info") or {}).pop("plot_id", None)
        if context.get("plot_name"):
            effective_profile.setdefault("basic_info", {})["plot_name"] = context["plot_name"]
        if context.get("area_mu") is not None:
            effective_profile.setdefault("basic_info", {})["area_mu"] = context["area_mu"]
        if sid:
            effective_profile.setdefault("season_info", {})["season_id"] = sid
        else:
            (effective_profile.get("season_info") or {}).pop("season_id", None)
        if context.get("season_label"):
            effective_profile.setdefault("season_info", {})["season_label"] = context["season_label"]
        if context.get("crop_type") and "crop_type" not in (profile_patch.get("season_info") or {}):
            effective_profile.setdefault("season_info", {})["crop_type"] = context["crop_type"]
        if context.get("wheat_type") and "wheat_type" not in (profile_patch.get("season_info") or {}):
            effective_profile.setdefault("season_info", {})["wheat_type"] = context["wheat_type"]

        eff_season_info = effective_profile.get("season_info") or {}
        if eff_season_info.get("start_date") and eff_season_info.get("end_date") and eff_season_info["end_date"] < eff_season_info["start_date"]:
            raise RecordError("作季结束日期不能早于开始日期", code="invalid_payload")

        ref_year = eff_season_info.get("crop_year") or season_year(context.get("season_label"))
        meta_by_id = {d["event_id"]: (d.get("intent", "add"), d.get("base_revision_no")) for d in current_delta}
        validated_rec = validate_record(
            record_with_events(
                effective_profile,
                [{k: v for k, v in d.items() if k not in {"intent", "target_event_id", "base_revision_no"}} for d in current_delta],
            ),
            field_meta=meta,
            default_year=ref_year,
            tolerant=False,
        )
        val_by_id = {ev["event_id"]: ev for ev in events_from_record(validated_rec)}
        final_delta: list[dict[str, Any]] = []
        for d in current_delta:
            eid = d["event_id"]
            if eid not in val_by_id:
                continue
            intent_val, base_rev = meta_by_id[eid]
            row = {**val_by_id[eid], "intent": intent_val}
            if base_rev is not None and intent_val in ("supplement", "correct"):
                row["base_revision_no"] = base_rev
            final_delta.append(row)

        self._check_sowing_harvest_order(
            validated_rec,
            final_delta,
            db_events_by_id,
            check_existing_harvests=("sowing_info" in profile_patch),
        )

        # Duplicate check against existing DB events + within delta
        from .validation import event_signature
        delta_ids = {d["event_id"] for d in final_delta}
        prior_sig_map: dict[str, dict] = {}
        for eid, ev in db_events_by_id.items():
            if eid not in delta_ids:
                prior_sig_map.setdefault(event_signature(ev), ev)
        for d in final_delta:
            if d.get("intent") != "add":
                prior_sig_map.setdefault(event_signature(d), d)
        duplicates: list[dict] = []
        for d in final_delta:
            if d.get("intent") == "add":
                sig = event_signature(d)
                dup = prior_sig_map.get(sig)
                if dup is not None:
                    duplicates.append({"event_id": d["event_id"], "existing_event_id": dup["event_id"], "category": d["category"], "date": d.get("date")})
                prior_sig_map.setdefault(sig, d)

        event_selected_areas_mu: dict[str, float] = {}
        if sid:
            for ev in final_delta:
                p_uids = ev.get("parcel_uids") or []
                if p_uids:
                    unconfirmed = [u for u in p_uids if u not in confirmed_parcel_map]
                    if unconfirmed:
                        raise RecordError(
                            f"农事事件关联的田块尚未确认为本季实种（confirmed）：{', '.join(unconfirmed[:5])}",
                            code="unconfirmed_event_parcel",
                            status=409,
                        )
                    event_selected_areas_mu[ev["event_id"]] = sum(confirmed_parcel_map[u] for u in p_uids)

        sources = _sources([
            *sources,
            {"kind": "manual", "raw": encode({"draft_patch_keys": sorted(patch.keys())}), "processor": "draft_ui_edit", "reviewed": True},
        ])
        unknowns = [path for path, val in meta.items() if val.get("state") in {"unknown", "unrecorded", "not_implemented"}]
        questions = optional_questions(final_delta, meta)[:2]
        warnings = [*area_warnings, *validation_warnings(meta)]
        warnings.extend(agronomy_warnings(validated_rec, final_delta, check_sowing=current_preview.get("check_sowing", False)))
        for warning in current_preview.get("warnings") or []:
            if not warning.get("code") and warning not in warnings:
                warnings.append(warning)

        delta_calc_record = self._build_delta_calc_record(validated_rec, profile_patch, final_delta, meta, eff_area_mu)
        calc = calculated_view(
            delta_calc_record,
            area_context={
                "effective_area_mu": eff_area_mu,
                **({"effective_area_source": eff_area_source} if eff_area_source else {}),
                "event_selected_areas_mu": event_selected_areas_mu,
            },
        )
        base_profile_values = capture_base_profile_values(db_base_profile, profile_patch)
        pruned_evidence = prune_field_evidence(
            current_preview.get("field_evidence"),
            valid_event_ids=delta_ids,
            edited_paths=edited_paths,
        )
        kept_inherited = [eid for eid in (current_preview.get("inherited_event_ids") or []) if eid in delta_ids]

        updated = {
            **copy.deepcopy(current_preview),
            "schema_version": DRAFT_SCHEMA_VERSION,
            "save_mode": save_mode,
            "plot_id": pid,
            "season_id": sid,
            "base_version": version,
            "base_effective_area_mu": eff_area_mu,
            "profile_patch": profile_patch,
            "base_profile_values": base_profile_values,
            "events": final_delta,
            "inherited_event_ids": kept_inherited,
            "suggested_scopes": {k: v for k, v in suggested_scopes.items() if k in delta_ids},
            "notices": notices,
            "context": context,
            "field_meta": meta,
            "sources": sources,
            "field_evidence": pruned_evidence,
            "warnings": warnings,
            "missing_fields": missing,
            "questions": questions,
            "unknown_fields": unknowns,
            "possible_duplicates": duplicates,
            "calculated": calc,
        }
        updated["digest"] = _digest(updated)
        updated["markdown"] = _markdown(updated)
        return updated, rebased

    # ------------------------------------------------------------------
    # Idempotent Commit & Normalized Persistence
    # ------------------------------------------------------------------

    def saved_draft_receipt(self, session_id: str, draft_id: str | None, digest: str | None = None) -> dict[str, Any] | None:
        """O(1) crash-recovery receipt lookup directly from commit_batches without reassembling season history."""
        if not draft_id:
            return None
        with self.adb.read_tx() as conn:
            if conn is None:
                return None
            cb = conn.execute(
                "SELECT session_id, plan_digest, reverted_at, receipt_json, plot_id, season_id FROM commit_batches WHERE plan_id = ?",
                (draft_id,),
            ).fetchone()
            if cb is None or cb["session_id"] != session_id:
                return None
            if digest is not None and cb["plan_digest"] and not hmac.compare_digest(cb["plan_digest"], digest):
                raise RecordError("相同草稿编号摘要冲突，拒绝重复提交", code="preview_changed", status=409)
            if cb["reverted_at"] is not None:
                raise RecordError("该农事草稿提交已被回滚，请重新预览生成新草稿", code="draft_already_reverted", status=409)
            receipt = json.loads(cb["receipt_json"] or "{}")
            return {
                "status": "saved",
                "record_id": receipt.get("record_id") or cb["season_id"],
                "plot_id": receipt["plot_id"] if "plot_id" in receipt else cb["plot_id"],
                "season_id": receipt["season_id"] if "season_id" in receipt else cb["season_id"],
                "save_mode": receipt.get("save_mode") or ("assigned" if cb["season_id"] else "unassigned"),
            }

    def saved_draft(self, session_id: str, draft_id: str | None, digest: str | None = None) -> dict[str, Any] | None:
        """Recover committed record aggregate across crashes via ux_commit_batches_plan_id."""
        if not draft_id:
            return None
        with self.adb.read_tx() as conn:
            if conn is None:
                return None
            cb = conn.execute(
                "SELECT * FROM commit_batches WHERE plan_id = ?",
                (draft_id,),
            ).fetchone()
            if cb is None:
                return None
            if cb["session_id"] != session_id:
                return None
            if digest is not None and cb["plan_digest"] and not hmac.compare_digest(cb["plan_digest"], digest):
                raise RecordError("相同草稿编号摘要冲突，拒绝重复提交", code="preview_changed", status=409)
            if cb["reverted_at"] is not None:
                raise RecordError("该农事草稿提交已被回滚，请重新预览生成新草稿", code="draft_already_reverted", status=409)
            return self._find_record_conn(conn, cb["commit_id"])

    def commit(
        self,
        session_id: str,
        preview: dict[str, Any],
        *,
        confirmed: bool = False,
        acknowledge_warnings: bool = False,
        allow_duplicate: bool = False,
        attachment_guard=None,
    ) -> dict[str, Any]:
        if confirmed is not True:
            raise RecordError("必须由用户明确确认后才能保存", code="confirmation_required")
        if (
            not isinstance(preview, dict)
            or preview.get("schema_version") != DRAFT_SCHEMA_VERSION
            or not hmac.compare_digest(str(preview.get("digest") or ""), _digest(preview))
        ):
            raise RecordError("预览内容已变化，请重新核对", code="preview_changed", status=409)
        if preview.get("session_id") != session_id:
            raise RecordError("预览不属于当前会话", code="preview_not_found", status=404)
        if dt.datetime.fromisoformat(preview["expires_at"]) <= dt.datetime.now(dt.timezone.utc):
            raise RecordError("预览已过期，请重新核对", code="preview_expired", status=409)

        if preview["warnings"] and acknowledge_warnings is not True:
            raise RecordError("存在修改冲突或警告，请明确核对", code="warnings_unacknowledged")
        if preview["possible_duplicates"] and allow_duplicate is not True:
            raise RecordError("发现疑似重复事件，请确认是否为另一次操作", code="possible_duplicate", status=409)

        self._ensure_initialized()
        plan_id = str(preview["id"])
        plan_digest = str(preview["digest"])
        assigned = preview["save_mode"] == "assigned"
        profile_patch = preview.get("profile_patch") or {}
        delta_events = preview.get("events") or []
        turn_meta = preview.get("field_meta") or {}
        turn_sources = preview.get("sources") or []
        turn_raw_inputs = preview.get("raw_inputs") or []
        committed_sid: str | None = None
        result_doc: dict[str, Any] | None = None

        with self.adb.write_tx(durability="normal", reason="agri_commit") as conn:
            # 6-state plan_id + digest idempotency check
            existing_cb = conn.execute("SELECT * FROM commit_batches WHERE plan_id = ?", (plan_id,)).fetchone()
            if existing_cb is not None:
                if existing_cb["plan_digest"] != plan_digest:
                    raise RecordError("草稿摘要不一致，拒绝重放", code="preview_changed", status=409)
                if existing_cb["reverted_at"] is not None:
                    raise RecordError("该草稿已回滚，禁止自动重放", code="draft_already_reverted", status=409)
                return self._find_record_conn(conn, existing_cb["commit_id"])

            # Same-connection AttachmentStore.guard_sources atomic check
            if attachment_guard is not None:
                attachment_guard(conn, session_id, preview.get("attachment_versions", {}))

            pending_id = preview.get("pending_record_id")
            pending_before = None
            if pending_id:
                p_row = conn.execute(
                    "SELECT * FROM unassigned_events WHERE pending_id = ? AND is_voided = 0",
                    (pending_id,),
                ).fetchone()
                if p_row is None or p_row["resolved_commit_id"] is not None:
                    raise RecordError("待归属记录已被其他提交处理，请重新预览", code="pending_conflict", status=409)
                pending_before = dict(p_row)

            now = _now()
            now_ts = time.time()
            commit_id = f"cbat_{uuid.uuid4().hex}"
            conf_digest = sha256_hex(f"{session_id}:{plan_id}:{plan_digest}".encode("utf-8"))

            if not assigned:
                unassigned_profile = apply_profile_patch({}, profile_patch)
                ctx = preview.get("context") or {}
                if ctx.get("plot_name"):
                    unassigned_profile.setdefault("basic_info", {})["plot_name"] = ctx["plot_name"]
                if ctx.get("area_mu") is not None:
                    unassigned_profile.setdefault("basic_info", {})["area_mu"] = ctx["area_mu"]
                if ctx.get("season_label"):
                    unassigned_profile.setdefault("season_info", {})["season_label"] = ctx["season_label"]
                if ctx.get("crop_type"):
                    unassigned_profile.setdefault("season_info", {})["crop_type"] = ctx["crop_type"]
                if ctx.get("wheat_type"):
                    unassigned_profile.setdefault("season_info", {})["wheat_type"] = ctx["wheat_type"]
                clean_evs = [{k: v for k, v in ev.items() if k not in {"intent", "target_event_id", "base_revision_no"}} for ev in delta_events]
                record = validate_record(record_with_events(unassigned_profile, clean_evs), field_meta=copy.deepcopy(turn_meta))
                new_pending_id = f"pend_{uuid.uuid4().hex}"
                record["metadata"].update(
                    record_id=new_pending_id,
                    schema_version=RECORD_SCHEMA_VERSION,
                    assignment_state="unassigned",
                    completeness="incomplete",
                    field_meta=turn_meta,
                    sources=turn_sources,
                    created_at=now,
                    updated_at=now,
                    version=1,
                )
                payload = {
                    "schema_version": RECORD_SCHEMA_VERSION,
                    "record": record,
                    "context": preview["context"],
                    "session_id": session_id,
                    "preview_digest": plan_digest,
                }
                receipt = {"status": "saved", "save_mode": "unassigned", "pending_id": new_pending_id, "record_id": new_pending_id}
                conn.execute(
                    """
                    INSERT INTO commit_batches(
                        commit_id, session_id, plan_id, plan_digest, confirmation_digest,
                        kind, plot_id, season_id, summary, receipt_json, created_at, created_ts
                    ) VALUES (?, ?, ?, ?, ?, 'agri_commit', NULL, NULL, '暂存待归属农事记录', ?, ?, ?)
                    """,
                    (commit_id, session_id, plan_id, plan_digest, conf_digest, encode(receipt), now, now_ts),
                )
                conn.execute(
                    """
                    INSERT INTO unassigned_events(
                        pending_id, plan_id, payload_json, sources_json, raw_inputs_json,
                        is_voided, resolved_commit_id, commit_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, 0, NULL, ?, ?)
                    """,
                    (
                        new_pending_id, plan_id, encode(payload),
                        encode(turn_sources), encode(turn_raw_inputs),
                        commit_id, now,
                    ),
                )
                after_u = dict(conn.execute("SELECT * FROM unassigned_events WHERE pending_id = ?", (new_pending_id,)).fetchone())
                self._rec_mut(conn, commit_id, "unassigned_events", new_pending_id, "insert", None, after_u)
                if pending_before is not None:
                    conn.execute(
                        "UPDATE unassigned_events SET resolved_commit_id = ? WHERE pending_id = ?",
                        (commit_id, pending_id),
                    )
                    after_old_u = dict(conn.execute("SELECT * FROM unassigned_events WHERE pending_id = ?", (pending_id,)).fetchone())
                    self._rec_mut(conn, commit_id, "unassigned_events", pending_id, "update", pending_before, after_old_u)
                return self._unassigned_row_to_record(after_u)

            # Assigned commit into plots + seasons + season_profiles + agri_events + event_parcels + event_sources
            ctx = preview["context"]
            pid = preview.get("plot_id")
            sid = preview.get("season_id")
            b_patch = profile_patch.get("basic_info") if isinstance(profile_patch.get("basic_info"), dict) else {}
            s_patch = profile_patch.get("season_info") if isinstance(profile_patch.get("season_info"), dict) else {}
            area = b_patch["area_mu"] if "area_mu" in b_patch else ctx.get("area_mu")

            plot_row = conn.execute(
                "SELECT * FROM plots WHERE name = ? AND status = 'active'",
                (ctx["plot_name"],),
            ).fetchone()
            if pid and (plot_row is None or plot_row["id"] != pid):
                raise RecordError("地块信息已变化，请重新预览", code="context_conflict", status=409)

            created_plot = False
            plot_before = dict(plot_row) if plot_row else None
            if plot_row is None:
                pid = str(uuid.uuid4())
                created_plot = True
                conn.execute(
                    "INSERT INTO plots(id, name, default_ledger_area_mu, status, created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?)",
                    (pid, ctx["plot_name"], area, now, now),
                )
            else:
                pid = plot_row["id"]
                if plot_row["default_ledger_area_mu"] is None and area is not None:
                    conn.execute(
                        "UPDATE plots SET default_ledger_area_mu = ?, updated_at = ? WHERE id = ?",
                        (area, now, pid),
                    )

            season_row = conn.execute(
                "SELECT * FROM seasons WHERE plot_id = ? AND label = ? AND status IN ('open', 'locked')",
                (pid, ctx["season_label"]),
            ).fetchone()
            if (int(season_row["version"]) if season_row else 0) != int(preview["base_version"]) or (
                sid and (season_row is None or season_row["id"] != sid)
            ):
                raise RecordError("作季已更新，请重新预览", code="season_conflict", status=409)
            if season_row and season_row["status"] in ("locked", "archived"):
                raise RecordError("目标作季已结季封存，禁止写入", code="season_locked", status=409)

            # Read latest DB profile inside write_tx and apply ONLY profile_patch (zero stale snapshot overwrite!)
            existing_prof_row = conn.execute("SELECT * FROM season_profiles WHERE season_id = ?", (season_row["id"],)).fetchone() if season_row else None
            latest_profile = json.loads(existing_prof_row["profile_json"]) if existing_prof_row else {}
            latest_profile_meta = json.loads(existing_prof_row["field_meta_json"]) if existing_prof_row else {}
            if season_row is not None:
                latest_s_info = latest_profile.setdefault("season_info", {})
                for col in (
                    "crop_type", "wheat_type", "crop_year", "season_role", "cropping_system",
                    "variety_name", "parent_season_id", "start_date", "end_date",
                ):
                    if season_row[col] is not None:
                        latest_s_info[col] = season_row[col]
                    else:
                        latest_s_info.pop(col, None)

            merged_profile = apply_profile_patch(latest_profile, profile_patch)
            merged_profile.setdefault("basic_info", {})["plot_id"] = pid
            merged_profile["basic_info"]["plot_name"] = ctx["plot_name"]
            if area is not None:
                merged_profile["basic_info"]["area_mu"] = area
            merged_s_info = merged_profile.setdefault("season_info", {})
            merged_s_info["season_label"] = ctx["season_label"]
            if "crop_type" not in s_patch and ctx.get("crop_type") and merged_s_info.get("crop_type") is None:
                merged_s_info["crop_type"] = ctx["crop_type"]
            if "wheat_type" not in s_patch and ctx.get("wheat_type") and merged_s_info.get("wheat_type") is None:
                merged_s_info["wheat_type"] = ctx["wheat_type"]

            crop = merged_s_info.get("crop_type")
            subtype = merged_s_info.get("wheat_type")
            if season_row:
                if (season_row["crop_type"] and crop and season_row["crop_type"] != crop) or (
                    season_row["wheat_type"] and subtype and season_row["wheat_type"] != subtype
                ):
                    raise RecordError("作季作物与既有档案冲突", code="season_conflict", status=409)
                if season_row["ledger_area_mu"] is not None and area is not None and not math.isclose(float(season_row["ledger_area_mu"]), float(area), rel_tol=1e-9):
                    raise RecordError("作季台账面积已变化，请重新预览", code="context_conflict", status=409)

            clean_delta_evs = [{k: v for k, v in ev.items() if k not in {"intent", "target_event_id", "base_revision_no"}} for ev in delta_events]
            merged_commit_meta = copy.deepcopy(latest_profile_meta)
            for p_path, p_val in iter_profile_patch_leaves(profile_patch):
                if p_val is None:
                    merged_commit_meta.pop(p_path, None)
            merged_commit_meta.update(copy.deepcopy(turn_meta))
            validated_commit_rec = validate_record(
                record_with_events(merged_profile, clean_delta_evs),
                field_meta=merged_commit_meta,
            )
            if season_row is not None and "sowing_info" in profile_patch:
                existing_harvests = {
                    r["event_id"]: {"event_id": r["event_id"], "category": "harvest", "date": r["event_date"]}
                    for r in conn.execute(
                        "SELECT event_id, event_date FROM agri_events WHERE season_id = ? AND is_voided = 0 AND category = 'harvest' AND event_date IS NOT NULL",
                        (season_row["id"],),
                    ).fetchall()
                }
                self._check_sowing_harvest_order(validated_commit_rec, delta_events, existing_harvests, check_existing_harvests=True)

            # Insert commit_batches parent row first so child FKs resolve cleanly
            target_sid = season_row["id"] if season_row else str(uuid.uuid4())
            summary = (
                "新建地块、作季并保存农事记录" if created_plot
                else ("新建作季并保存农事记录" if season_row is None else ("归属暂存记录到作季" if pending_id else "保存农事记录"))
            )
            conn.execute(
                """
                INSERT INTO commit_batches(
                    commit_id, session_id, plan_id, plan_digest, confirmation_digest,
                    kind, plot_id, season_id, summary, receipt_json, created_at, created_ts
                ) VALUES (?, ?, ?, ?, ?, 'agri_commit', ?, NULL, ?, '{}', ?, ?)
                """,
                (commit_id, session_id, plan_id, plan_digest, conf_digest, pid, summary, now, now_ts),
            )

            if created_plot:
                after_p = dict(conn.execute("SELECT * FROM plots WHERE id = ?", (pid,)).fetchone())
                self._rec_mut(conn, commit_id, "plots", pid, "insert", None, after_p)
            elif plot_before is not None:
                after_p = dict(conn.execute("SELECT * FROM plots WHERE id = ?", (pid,)).fetchone())
                if after_p != plot_before:
                    self._rec_mut(conn, commit_id, "plots", pid, "update", plot_before, after_p)

            s_info_val = validated_commit_rec["season_info"]
            season_before = dict(season_row) if season_row else None
            if season_row is None:
                sid = target_sid
                new_ver = 1
                init_area = area if area is not None else (plot_row["default_ledger_area_mu"] if plot_row else None)
                area_src = "commit_reported" if area is not None else ("plot_default" if init_area is not None else None)
                conn.execute(
                    """
                    INSERT INTO seasons(
                        id, plot_id, label, crop_type, wheat_type, crop_year,
                        season_role, cropping_system, variety_name, parent_season_id,
                        start_date, end_date,
                        ledger_area_mu, area_source, area_basis_policy, status, version, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ledger_first', 'open', 1, ?, ?)
                    """,
                    (
                        sid, pid, ctx["season_label"], s_info_val.get("crop_type"), s_info_val.get("wheat_type"),
                        s_info_val.get("crop_year") or season_year(ctx["season_label"]),
                        s_info_val.get("season_role"), s_info_val.get("cropping_system"),
                        s_info_val.get("variety_name"), s_info_val.get("parent_season_id"),
                        s_info_val.get("start_date"), s_info_val.get("end_date"),
                        init_area, area_src, now, now,
                    ),
                )
                after_s = dict(conn.execute("SELECT * FROM seasons WHERE id = ?", (sid,)).fetchone())
                self._rec_mut(conn, commit_id, "seasons", sid, "insert", None, after_s)
                self.spatial.initialize_season_bindings_from_farm_pool(
                    conn, commit_id=commit_id, season_id=sid, plot_id=pid, now=now,
                )
            else:
                sid = season_row["id"]
                new_ver = int(season_row["version"]) + 1
                new_ledger = season_row["ledger_area_mu"] if season_row["ledger_area_mu"] is not None else area
                new_area_src = season_row["area_source"] or ("commit_reported" if area is not None else None)

                def _col_val(col: str, fallback=None):
                    if col in s_patch:
                        return s_info_val.get(col)  # explicit None clears column to NULL!
                    if season_row[col] is not None:
                        return season_row[col]
                    return s_info_val.get(col) if s_info_val.get(col) is not None else fallback

                conn.execute(
                    """
                    UPDATE seasons
                    SET crop_type = ?,
                        wheat_type = ?,
                        crop_year = ?,
                        season_role = ?,
                        cropping_system = ?,
                        variety_name = ?,
                        parent_season_id = ?,
                        start_date = ?,
                        end_date = ?,
                        ledger_area_mu = ?,
                        area_source = ?,
                        version = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        _col_val("crop_type"),
                        _col_val("wheat_type"),
                        _col_val("crop_year", season_year(ctx["season_label"])),
                        _col_val("season_role"),
                        _col_val("cropping_system"),
                        _col_val("variety_name"),
                        _col_val("parent_season_id"),
                        _col_val("start_date"),
                        _col_val("end_date"),
                        new_ledger, new_area_src, new_ver, now, sid,
                    ),
                )
                after_s = dict(conn.execute("SELECT * FROM seasons WHERE id = ?", (sid,)).fetchone())
                self._rec_mut(conn, commit_id, "seasons", sid, "update", season_before, after_s)

            conn.execute("UPDATE commit_batches SET season_id = ? WHERE commit_id = ?", (sid, commit_id))

            validated_commit_rec["basic_info"]["plot_id"] = pid
            validated_commit_rec["season_info"]["season_id"] = sid
            resolved_crop_year = s_info_val.get("crop_year") or season_year(ctx["season_label"])
            if resolved_crop_year is not None and validated_commit_rec["season_info"].get("crop_year") is None:
                validated_commit_rec["season_info"]["crop_year"] = resolved_crop_year
            delta_eids_list = [ev["event_id"] for ev in delta_events if ev.get("event_id")]
            if delta_eids_list:
                ph_d = ",".join("?" for _ in delta_eids_list)
                has_undated_db = conn.execute(
                    f"SELECT 1 FROM agri_events WHERE season_id = ? AND is_voided = 0 AND event_date IS NULL AND event_id NOT IN ({ph_d}) LIMIT 1",
                    [sid, *delta_eids_list],
                ).fetchone() is not None
            else:
                has_undated_db = conn.execute(
                    "SELECT 1 FROM agri_events WHERE season_id = ? AND is_voided = 0 AND event_date IS NULL LIMIT 1",
                    (sid,),
                ).fetchone() is not None
            has_undated_delta = any(not ev.get("date") for ev in delta_events)
            has_issues_or_unknowns = bool(
                preview.get("missing_fields")
                or preview.get("questions")
                or preview.get("unknown_fields")
                or any(info.get("issue") for info in merged_commit_meta.values())
                or has_undated_db
                or has_undated_delta
            )
            validated_commit_rec["metadata"].update(
                schema_version=RECORD_SCHEMA_VERSION,
                assignment_state="assigned",
                completeness="incomplete" if has_issues_or_unknowns else "complete",
                field_meta=merged_commit_meta,
                version=new_ver,
            )

            # Persist ONLY changed season_profiles + delta events + deduplicated turn sources (O(|delta|)!)
            recon_cached = self._persist_normalized_season_state(
                conn,
                commit_id=commit_id,
                plot_id=pid,
                season_id=sid,
                final_record=validated_commit_rec,
                delta_events=delta_events,
                all_meta=merged_commit_meta,
                sources=turn_sources,
                raw_inputs=turn_raw_inputs,
                now=now,
                update_profile=True,
            )

            if pending_before is not None:
                conn.execute(
                    "UPDATE unassigned_events SET resolved_commit_id = ? WHERE pending_id = ?",
                    (commit_id, pending_id),
                )
                after_old_u = dict(conn.execute("SELECT * FROM unassigned_events WHERE pending_id = ?", (pending_id,)).fetchone())
                self._rec_mut(conn, commit_id, "unassigned_events", pending_id, "update", pending_before, after_old_u)

            receipt = {
                "status": "saved",
                "commit_id": commit_id,
                "record_id": sid,
                "plot_id": pid,
                "season_id": sid,
                "save_mode": "assigned",
                "version": new_ver,
            }
            conn.execute("UPDATE commit_batches SET receipt_json = ? WHERE commit_id = ?", (encode(receipt), commit_id))
            committed_sid = sid
            result_doc = self._assemble_season_aggregate(conn, sid, precomputed_recon=recon_cached)

        if committed_sid:
            env_sync.schedule(self.adb, committed_sid)
        assert result_doc is not None
        return result_doc

    def _persist_normalized_season_state(
        self,
        conn,
        *,
        commit_id: str,
        plot_id: str,
        season_id: str,
        final_record: dict[str, Any],
        delta_events: list[dict[str, Any]],
        all_meta: dict[str, Any],
        sources: list[dict[str, Any]],
        raw_inputs: list[str],
        now: str,
        update_profile: bool = True,
    ) -> dict[str, Any]:
        # 1. Split field_meta into profile-level vs per-event
        profile_meta: dict[str, Any] = {}
        event_metas: dict[str, dict[str, Any]] = {}
        for fpath, finfo in all_meta.items():
            parts = path_parts(fpath)
            if parts and parts[0] == ("field", "events") and len(parts) >= 2 and parts[1][0] == "event":
                eid = parts[1][1]
                event_metas.setdefault(eid, {})[fpath] = finfo
            else:
                profile_meta[fpath] = finfo

        # Eliminate O(n^2) history growth:
        # - raw_inputs are persisted ONCE in event_sources(source_type='text'), NOT duplicated in season_profiles.raw_inputs_json.
        # - season_profiles UPDATE + commit_mutations row are written ONLY when profile_json/field_meta_json/completeness changed!
        prev_prof = conn.execute("SELECT * FROM season_profiles WHERE season_id = ?", (season_id,)).fetchone()
        if prev_prof is None or update_profile:
            prof_clean = without_events(final_record)
            prof_clean.pop("metadata", None)
            completeness = (final_record.get("metadata") or {}).get("completeness") or "incomplete"
            new_prof_json = encode(prof_clean)
            new_meta_json = encode(profile_meta)
            if prev_prof is None:
                conn.execute(
                    """
                    INSERT INTO season_profiles(season_id, profile_json, field_meta_json, raw_inputs_json, completeness, version, updated_at)
                    VALUES (?, ?, ?, '[]', ?, 1, ?)
                    """,
                    (season_id, new_prof_json, new_meta_json, completeness, now),
                )
                after_prof = dict(conn.execute("SELECT * FROM season_profiles WHERE season_id = ?", (season_id,)).fetchone())
                self._rec_mut(conn, commit_id, "season_profiles", season_id, "insert", None, after_prof)
            elif (
                prev_prof["profile_json"] != new_prof_json
                or prev_prof["field_meta_json"] != new_meta_json
                or prev_prof["completeness"] != completeness
                or prev_prof["raw_inputs_json"] != "[]"
            ):
                before_prof = dict(prev_prof)
                conn.execute(
                    """
                    UPDATE season_profiles
                    SET profile_json = ?, field_meta_json = ?, raw_inputs_json = '[]', completeness = ?, version = version + 1, updated_at = ?
                    WHERE season_id = ?
                    """,
                    (new_prof_json, new_meta_json, completeness, now, season_id),
                )
                after_prof = dict(conn.execute("SELECT * FROM season_profiles WHERE season_id = ?", (season_id,)).fetchone())
                self._rec_mut(conn, commit_id, "season_profiles", season_id, "update", before_prof, after_prof)

        # 2. Compute current season area denominator for new/updated events
        s_row = conn.execute("SELECT * FROM seasons WHERE id = ?", (season_id,)).fetchone()
        recon_row = conn.execute("SELECT * FROM v_season_area_reconciliation WHERE season_id = ?", (season_id,)).fetchone()
        recon = dict(recon_row) if recon_row else {}
        eff_mu, eff_src = self._compute_effective_season_area(s_row, recon)
        eff_policy = s_row["area_basis_policy"]

        confirmed_sp_by_uid: dict[str, dict[str, Any]] = {}
        for sp_r in conn.execute(
            "SELECT * FROM season_parcels WHERE season_id = ? AND superseded_at IS NULL AND membership_role = 'confirmed'",
            (season_id,),
        ):
            confirmed_sp_by_uid[sp_r["parcel_uid"]] = dict(sp_r)

        # 3. Upsert ONLY delta events into agri_events + event_parcels (O(|delta|) DB queries!)
        all_validated_events = {ev["event_id"]: ev for ev in events_from_record(final_record)}
        delta_by_eid = {d["event_id"]: d for d in delta_events if d.get("event_id")}
        candidate_eids = sorted(set(delta_by_eid.keys()) | set(all_validated_events.keys()))

        existing_ev_by_id: dict[str, dict[str, Any]] = {}
        existing_ep_by_event: dict[str, list[str]] = {}
        if candidate_eids:
            for start in range(0, len(candidate_eids), 500):
                chunk = candidate_eids[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT * FROM agri_events WHERE season_id = ? AND event_id IN ({ph})",
                    [season_id, *chunk],
                ).fetchall():
                    existing_ev_by_id[r["event_id"]] = dict(r)
                for ep_r in conn.execute(
                    f"SELECT event_id, season_parcel_id FROM event_parcels WHERE season_id = ? AND event_id IN ({ph}) ORDER BY season_parcel_id",
                    [season_id, *chunk],
                ).fetchall():
                    existing_ep_by_event.setdefault(ep_r["event_id"], []).append(ep_r["season_parcel_id"])

        events_to_persist: list[dict[str, Any]] = list(delta_events)
        for eid, full_ev in all_validated_events.items():
            if eid not in delta_by_eid and eid not in existing_ev_by_id:
                events_to_persist.append({**full_ev, "intent": "add"})

        unknown_eids = sorted({d["event_id"] for d in events_to_persist if d["event_id"] not in existing_ev_by_id})
        cross_season_eids: set[str] = set()
        if unknown_eids:
            for start in range(0, len(unknown_eids), 500):
                chunk = unknown_eids[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                cross_season_eids.update(
                    r[0] for r in conn.execute(f"SELECT event_id FROM agri_events WHERE event_id IN ({ph})", chunk).fetchall()
                )

        cand_rel_eids = sorted({
            all_validated_events.get(d["event_id"], d).get("related_event_id")
            for d in events_to_persist
            if all_validated_events.get(d["event_id"], d).get("related_event_id")
        })
        valid_related_eids: set[str] = set(existing_ev_by_id.keys())
        missing_rel = [r for r in cand_rel_eids if r not in valid_related_eids]
        if missing_rel:
            for start in range(0, len(missing_rel), 500):
                chunk = missing_rel[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                valid_related_eids.update(
                    r[0] for r in conn.execute(f"SELECT event_id FROM agri_events WHERE event_id IN ({ph})", chunk).fetchall()
                )

        season_eids: set[str] = set(existing_ev_by_id.keys())

        for d_ev in events_to_persist:
            eid = d_ev["event_id"]
            ev = all_validated_events.get(eid, d_ev)
            cat = ev["category"]
            ev_date = ev.get("date")
            date_raw = ev.get("date_raw")
            ev_meta_dict = event_metas.get(eid, {})
            date_meta = ev_meta_dict.get(event_path(eid, "date"), {})
            date_prec = date_meta.get("precision") or ("day" if ev_date else "unknown")
            if date_prec not in ("day", "relative", "partial", "lunar", "range", "month", "unknown"):
                date_prec = "day" if ev_date else "unknown"

            p_uids = ev.get("parcel_uids") or []
            scope = ev.get("parcel_scope") or ("selected_parcels" if p_uids else "unknown")
            covered_mu = ev.get("covered_area_mu")
            if cat == "harvest" and covered_mu is None and ev.get("harvested_area_mu"):
                covered_mu = ev.get("harvested_area_mu")

            primary_field = _EVENT_PRIMARY_LABEL_FIELD.get(cat)
            primary_lbl = str(ev.get(primary_field))[:200] if primary_field and ev.get(primary_field) is not None else None

            qty_field = _EVENT_QUANTITY_FIELD.get(cat)
            qty_obj = ev.get(qty_field) if qty_field and isinstance(ev.get(qty_field), dict) else None
            q_val = float(qty_obj["value"]) if qty_obj and qty_obj.get("value") is not None else None
            q_unit = qty_obj.get("unit") if qty_obj else None
            q_basis = qty_obj.get("basis") if qty_obj else None
            q_raw = qty_obj.get("raw") if qty_obj else None

            bound_sp_rows: list[dict[str, Any]] = []
            if p_uids:
                for u in p_uids:
                    if u not in confirmed_sp_by_uid:
                        raise RecordError(
                            f"农事关联田块 {u} 非本季已确认实种（confirmed）田块",
                            code="unconfirmed_event_parcel",
                            status=409,
                        )
                    bound_sp_rows.append(confirmed_sp_by_uid[u])

            prev_ev = existing_ev_by_id.get(eid)
            if prev_ev is None and eid in cross_season_eids:
                old_prefix = f'events[{json.dumps(eid, ensure_ascii=False)}]'
                eid = str(uuid.uuid4())
                new_prefix = f'events[{json.dumps(eid, ensure_ascii=False)}]'
                ev_meta_dict = {
                    (new_prefix + k[len(old_prefix):] if k.startswith(old_prefix) else k): v
                    for k, v in ev_meta_dict.items()
                }
            if scope == "selected_parcels" and bound_sp_rows:
                frz_mu = round(sum(float(r["snapshot_area_mu"]) for r in bound_sp_rows), 6)
                frz_src = "selected_confirmed_parcels"
                frz_pol = "selected_parcels"
            elif prev_ev is not None and prev_ev["frozen_area_mu"] is not None and d_ev.get("intent") == "supplement":
                frz_mu = float(prev_ev["frozen_area_mu"])
                frz_src = prev_ev["frozen_area_source"]
                frz_pol = prev_ev["frozen_area_policy"]
            else:
                frz_mu = eff_mu
                frz_src = eff_src
                frz_pol = eff_policy

            payload_body = {
                k: v for k, v in ev.items()
                if k not in {"event_id", "category", "intent", "target_event_id", "base_revision_no"}
            }
            rel_eid = ev.get("related_event_id")
            if rel_eid and rel_eid not in valid_related_eids:
                rel_eid = None
            payload_enc = encode(payload_body)
            meta_enc = encode(ev_meta_dict)

            if prev_ev is None:
                conn.execute(
                    """
                    INSERT INTO agri_events(
                        event_id, season_id, plot_id, category, event_date, date_raw, date_precision,
                        parcel_scope, primary_label, quantity_value, quantity_unit, quantity_basis, quantity_raw,
                        covered_area_mu, frozen_area_mu, frozen_area_source, frozen_area_policy,
                        payload_json, field_meta_json, related_event_id, revision_no, is_voided,
                        commit_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?)
                    """,
                    (
                        eid, season_id, plot_id, cat, ev_date, date_raw, date_prec,
                        scope, primary_lbl, q_val, q_unit, q_basis, q_raw,
                        covered_mu, frz_mu, frz_src, frz_pol,
                        payload_enc, meta_enc, rel_eid,
                        commit_id, now, now,
                    ),
                )
                if bound_sp_rows:
                    conn.executemany(
                        "INSERT INTO event_parcels(event_id, season_id, season_parcel_id) VALUES (?, ?, ?)",
                        [(eid, season_id, sp_r["season_parcel_id"]) for sp_r in bound_sp_rows],
                    )
                bound_sp_ids = sorted(sp_r["season_parcel_id"] for sp_r in bound_sp_rows)
                after_ev = {
                    "event_id": eid,
                    "season_id": season_id,
                    "plot_id": plot_id,
                    "category": cat,
                    "event_date": ev_date,
                    "date_raw": date_raw,
                    "date_precision": date_prec,
                    "parcel_scope": scope,
                    "primary_label": primary_lbl,
                    "quantity_value": q_val,
                    "quantity_unit": q_unit,
                    "quantity_basis": q_basis,
                    "quantity_raw": q_raw,
                    "covered_area_mu": covered_mu,
                    "frozen_area_mu": frz_mu,
                    "frozen_area_source": frz_src,
                    "frozen_area_policy": frz_pol,
                    "payload_json": payload_enc,
                    "field_meta_json": meta_enc,
                    "related_event_id": rel_eid,
                    "revision_no": 1,
                    "is_voided": 0,
                    "commit_id": commit_id,
                    "created_at": now,
                    "updated_at": now,
                    "_bound_season_parcel_ids": bound_sp_ids,
                }
                existing_ev_by_id[eid] = {k: v for k, v in after_ev.items() if k != "_bound_season_parcel_ids"}
                existing_ep_by_event[eid] = bound_sp_ids
                season_eids.add(eid)
                valid_related_eids.add(eid)
                self._rec_mut(conn, commit_id, "agri_events", eid, "insert", None, after_ev)
            else:
                prev_bound_ids = list(existing_ep_by_event.get(eid, []))
                before_ev = {**prev_ev, "_bound_season_parcel_ids": prev_bound_ids}
                new_rev = int(prev_ev["revision_no"]) + 1
                conn.execute(
                    """
                    UPDATE agri_events
                    SET category = ?, event_date = ?, date_raw = ?, date_precision = ?, parcel_scope = ?,
                        primary_label = ?, quantity_value = ?, quantity_unit = ?, quantity_basis = ?, quantity_raw = ?,
                        covered_area_mu = ?, frozen_area_mu = ?, frozen_area_source = ?, frozen_area_policy = ?,
                        payload_json = ?, field_meta_json = ?, related_event_id = ?,
                        revision_no = ?, is_voided = 0, commit_id = ?, updated_at = ?
                    WHERE event_id = ? AND season_id = ?
                    """,
                    (
                        cat, ev_date, date_raw, date_prec, scope,
                        primary_lbl, q_val, q_unit, q_basis, q_raw,
                        covered_mu, frz_mu, frz_src, frz_pol,
                        payload_enc, meta_enc, rel_eid,
                        new_rev, commit_id, now, eid, season_id,
                    ),
                )
                if p_uids or scope != "selected_parcels":
                    conn.execute("DELETE FROM event_parcels WHERE event_id = ? AND season_id = ?", (eid, season_id))
                    if bound_sp_rows:
                        conn.executemany(
                            "INSERT INTO event_parcels(event_id, season_id, season_parcel_id) VALUES (?, ?, ?)",
                            [(eid, season_id, sp_r["season_parcel_id"]) for sp_r in bound_sp_rows],
                        )
                    bound_sp_ids = sorted(sp_r["season_parcel_id"] for sp_r in bound_sp_rows)
                    existing_ep_by_event[eid] = bound_sp_ids
                else:
                    bound_sp_ids = prev_bound_ids
                after_ev = {
                    **prev_ev,
                    "category": cat,
                    "event_date": ev_date,
                    "date_raw": date_raw,
                    "date_precision": date_prec,
                    "parcel_scope": scope,
                    "primary_label": primary_lbl,
                    "quantity_value": q_val,
                    "quantity_unit": q_unit,
                    "quantity_basis": q_basis,
                    "quantity_raw": q_raw,
                    "covered_area_mu": covered_mu,
                    "frozen_area_mu": frz_mu,
                    "frozen_area_source": frz_src,
                    "frozen_area_policy": frz_pol,
                    "payload_json": payload_enc,
                    "field_meta_json": meta_enc,
                    "related_event_id": rel_eid,
                    "revision_no": new_rev,
                    "is_voided": 0,
                    "commit_id": commit_id,
                    "updated_at": now,
                    "_bound_season_parcel_ids": bound_sp_ids,
                }
                existing_ev_by_id[eid] = {k: v for k, v in after_ev.items() if k != "_bound_season_parcel_ids"}
                self._rec_mut(conn, commit_id, "agri_events", eid, "update", before_ev, after_ev)

        # 4. Persist deduplicated turn sources + raw_inputs into event_sources (O(|turn_sources|))
        all_sources_to_check = _sources([
            *sources,
            *[{"kind": "text", "raw": text} for text in raw_inputs if isinstance(text, str) and text],
        ])
        cand_src_entries: list[tuple[dict[str, Any], str]] = []
        cand_ids_for_season: list[str] = []
        check_att_ids: list[str] = []
        for src in all_sources_to_check:
            src_id = src.get("id") or f"esrc_{uuid.uuid4().hex}"
            cand_src_entries.append((src, src_id))
            cand_ids_for_season.append(src_id)
            cand_ids_for_season.append(f"{season_id}:{src_id}")
            if src.get("attachment_id"):
                check_att_ids.append(src["attachment_id"])

        existing_src_ids: set[str] = set()
        global_src_collisions: set[str] = set()
        if cand_ids_for_season:
            uniq_all_sids = sorted(set(cand_ids_for_season))
            for start in range(0, len(uniq_all_sids), 500):
                chunk = uniq_all_sids[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(f"SELECT source_id, season_id FROM event_sources WHERE source_id IN ({ph})", chunk).fetchall():
                    if r["season_id"] == season_id:
                        existing_src_ids.add(r["source_id"])
                    else:
                        global_src_collisions.add(r["source_id"])

        valid_att_ids: set[str] = set()
        if check_att_ids:
            uniq_aids = sorted(set(check_att_ids))
            for start in range(0, len(uniq_aids), 500):
                chunk = uniq_aids[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                valid_att_ids.update(
                    r[0] for r in conn.execute(f"SELECT id FROM attachments WHERE id IN ({ph})", chunk).fetchall()
                )

        src_insert_rows: list[tuple[Any, ...]] = []
        for src, src_id in cand_src_entries:
            if src_id in existing_src_ids:
                continue
            scoped_src_id = f"{season_id}:{src_id}" if src_id in global_src_collisions else src_id
            if scoped_src_id in existing_src_ids:
                continue
            ev_ref = None
            fpath = src.get("field") or ""
            if fpath.startswith("events["):
                try:
                    pp = path_parts(fpath)
                    if len(pp) >= 2 and pp[1][0] == "event":
                        cand_eid = pp[1][1]
                        if cand_eid in season_eids:
                            ev_ref = cand_eid
                except ValueError:
                    pass
            orig_aid = src.get("attachment_id")
            fk_aid = orig_aid if orig_aid and orig_aid in valid_att_ids else None
            extra_meta = {
                k: v for k, v in src.items()
                if k not in {"id", "kind", "raw", "attachment_id", "attachment_version"}
            }
            if orig_aid and fk_aid is None:
                extra_meta["attachment_id"] = orig_aid
            src_insert_rows.append((
                scoped_src_id, season_id, ev_ref, fk_aid, src.get("attachment_version"),
                src["kind"], src.get("raw"), encode(extra_meta), now,
            ))
            existing_src_ids.add(scoped_src_id)
        if src_insert_rows:
            conn.executemany(
                """
                INSERT INTO event_sources(
                    source_id, season_id, event_id, attachment_id, attachment_version,
                    source_type, quote_text, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                src_insert_rows,
            )
        return recon

    @staticmethod
    def _snapshot_event_row(conn, event_id: str) -> dict[str, Any]:
        row = dict(conn.execute("SELECT * FROM agri_events WHERE event_id = ?", (event_id,)).fetchone())
        row["_bound_season_parcel_ids"] = [
            r[0] for r in conn.execute(
                "SELECT season_parcel_id FROM event_parcels WHERE event_id = ? ORDER BY season_parcel_id",
                (event_id,),
            ).fetchall()
        ]
        return row

    @staticmethod
    def _rec_mut(conn, commit_id: str, table_name: str, entity_id: str, op: str, before_obj: dict | None, after_obj: dict | None) -> None:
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
                encode(before_obj) if before_obj is not None else None,
                encode(after_obj) if after_obj is not None else None,
            ),
        )

    # ------------------------------------------------------------------
    # Plot & Season Management (Zero Cascade Delete, Explicit Lock/Unlock)
    # ------------------------------------------------------------------

    def create_plot(
        self,
        *,
        name: str,
        area_mu=None,
        geometry=None,
        geometry_name=None,
        source: str = "map_draw",
        approximate: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip():
            raise RecordError("地块名称不能为空", code="invalid_payload")
        clean_name = name.strip()
        clean_area = None
        if area_mu not in (None, ""):
            try:
                clean_area = BasicInfo.model_validate({"area_mu": area_mu}).area_mu
            except ValueError as exc:
                raise RecordError(f"地块面积无效：{exc}", code="invalid_payload") from exc

        self._ensure_initialized()
        now = _now()
        pid = str(uuid.uuid4())
        with self.adb.write_tx(durability="normal", reason="create_plot") as conn:
            dup = conn.execute("SELECT id FROM plots WHERE name = ? AND status = 'active'", (clean_name,)).fetchone()
            if dup is not None:
                raise RecordError(f"地块「{clean_name}」已存在", code="context_conflict", status=409)
            conn.execute(
                "INSERT INTO plots(id, name, default_ledger_area_mu, status, created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?)",
                (pid, clean_name, clean_area, now, now),
            )

        if geometry is not None:
            grade = "gcj02_approx_sketch" if approximate else ("web_wgs84_edit" if source == "map_draw" else "survey_wgs84")
            try:
                plan = self.spatial.build_import_plan(
                    session_id="manage",
                    plot_id=pid,
                    raw_features=[{"type": "Feature", "properties": {"name": geometry_name or clean_name}, "geometry": geometry}],
                    coord_source_grade=grade,
                    default_status="candidate",
                )
                self.spatial.commit_plan(plan, expected_digest=plan["digest"], acknowledge_warnings=True, confirmation_token="create_plot")
            except AgriStorageError as exc:
                raise RecordError(str(exc), code=exc.code, status=exc.status, details=exc.details) from exc

        ctx = self.context()
        return next(p for p in ctx["plots"] if p["id"] == pid)

    def update_plot(self, plot_id: str, *, name=None, area_mu=_UNSET) -> dict[str, Any]:
        """
        Update plot name and/or default_ledger_area_mu template.
        NEVER retroactively rewrites historical seasons or committed agri_events!
        """
        if not isinstance(plot_id, str) or not plot_id.strip():
            raise RecordError("缺少有效的 plot_id", code="invalid_payload")
        has_area = area_mu is not _UNSET
        new_area = None
        if has_area and area_mu not in (None, ""):
            try:
                new_area = BasicInfo.model_validate({"area_mu": area_mu}).area_mu
            except ValueError as exc:
                raise RecordError(f"地块面积无效：{exc}", code="invalid_payload") from exc
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise RecordError("地块名称不能为空", code="invalid_payload")
            name = name.strip()
        if name is None and not has_area:
            raise RecordError("请至少提供地块名称或面积", code="invalid_payload")

        self._ensure_initialized()
        now = _now()
        with self.adb.write_tx(durability="normal", reason="update_plot") as conn:
            plot = conn.execute("SELECT * FROM plots WHERE id = ? AND status != 'voided'", (plot_id,)).fetchone()
            if plot is None:
                raise RecordError("地块不存在", code="plot_not_found", status=404)
            target_name = name if name is not None else plot["name"]
            target_area = new_area if has_area else plot["default_ledger_area_mu"]
            if target_name != plot["name"]:
                dup = conn.execute("SELECT id FROM plots WHERE name = ? AND id != ? AND status = 'active'", (target_name, plot_id)).fetchone()
                if dup is not None:
                    raise RecordError(f"地块「{target_name}」已存在", code="context_conflict", status=409)
            conn.execute(
                "UPDATE plots SET name = ?, default_ledger_area_mu = ?, updated_at = ? WHERE id = ?",
                (target_name, target_area, now, plot_id),
            )
            # Only update open seasons that inherited plot_default and have never set an independent ledger area;
            # locked/archived seasons and agri_events.frozen_area_mu are NEVER touched!
            if has_area:
                conn.execute(
                    """
                    UPDATE seasons
                    SET ledger_area_mu = ?, version = version + 1, updated_at = ?
                    WHERE plot_id = ? AND status = 'open' AND (area_source IS NULL OR area_source = 'plot_default')
                    """,
                    (target_area, now, plot_id),
                )
        return {"id": plot_id, "name": target_name, "area_mu": target_area}

    def archive_plot(self, plot_id: str, *, detach_events: bool = False) -> dict[str, Any]:
        """Soft-archive a plot without physical deletion; optionally detach open-season events into unassigned_events."""
        if not isinstance(plot_id, str) or not plot_id.strip():
            raise RecordError("缺少有效的 plot_id", code="invalid_payload")
        self._ensure_initialized()
        now = _now()
        now_ts = time.time()
        moved_records = 0
        unbound_geometries: list[dict[str, Any]] = []
        with self.adb.write_tx(durability="normal", reason="archive_plot") as conn:
            plot = conn.execute("SELECT * FROM plots WHERE id = ? AND status != 'voided'", (plot_id,)).fetchone()
            if plot is None:
                raise RecordError("地块不存在", code="plot_not_found", status=404)
            locked_cnt = int(
                conn.execute("SELECT COUNT(*) FROM seasons WHERE plot_id = ? AND status = 'locked'", (plot_id,)).fetchone()[0]
            )
            if detach_events and locked_cnt > 0:
                raise RecordError("该农场下存在已结季封存作季，禁止剥离农事至待归属；请直接使用普通归档保留封存档案", code="season_locked", status=409)

            commit_id = f"cbat_{uuid.uuid4().hex}"
            conn.execute(
                """
                INSERT INTO commit_batches(commit_id, session_id, kind, plot_id, season_id, summary, receipt_json, created_at, created_ts)
                VALUES (?, NULL, 'agri_manage', ?, NULL, ?, '{}', ?, ?)
                """,
                (commit_id, plot_id, "归档农场并转存开放季农事至待归属" if detach_events else "软归档农场", now, now_ts),
            )
            if detach_events:
                open_seasons = conn.execute(
                    "SELECT * FROM seasons WHERE plot_id = ? AND status = 'open'",
                    (plot_id,),
                ).fetchall()
                for s_row in open_seasons:
                    sid = s_row["id"]
                    has_ev = conn.execute(
                        "SELECT 1 FROM agri_events WHERE season_id = ? AND is_voided = 0 LIMIT 1",
                        (sid,),
                    ).fetchone()
                    if has_ev:
                        agg = self._assemble_season_aggregate(conn, sid)
                        det_rec = copy.deepcopy(agg["record"])
                        det_rec["basic_info"].pop("plot_id", None)
                        det_rec["season_info"].pop("season_id", None)
                        det_rec["metadata"]["assignment_state"] = "unassigned"
                        det_payload = {
                            "schema_version": RECORD_SCHEMA_VERSION,
                            "record": det_rec,
                            "context": {
                                "plot_name": plot["name"],
                                "season_label": s_row["label"],
                                **({"crop_type": s_row["crop_type"]} if s_row["crop_type"] else {}),
                                **({"wheat_type": s_row["wheat_type"]} if s_row["wheat_type"] else {}),
                            },
                        }
                        pend_id = str(uuid.uuid4())
                        conn.execute(
                            """
                            INSERT INTO unassigned_events(
                                pending_id, plan_id, payload_json, sources_json, raw_inputs_json, is_voided, commit_id, created_at
                            ) VALUES (?, ?, ?, ?, ?, 0, ?, ?)
                            """,
                            (
                                pend_id, f"detach_{pend_id}", encode(det_payload),
                                encode(agg["sources"]), encode(agg["raw_inputs"]), commit_id, now,
                            ),
                        )
                        conn.execute(
                            "UPDATE agri_events SET is_voided = 1, commit_id = ?, updated_at = ? WHERE season_id = ? AND is_voided = 0",
                            (commit_id, now, sid),
                        )
                        moved_records += 1

                # Collect unbound parcel geometries so the map can optionally retain them as user_drawn layers
                from shapely import from_wkb
                from shapely.geometry import mapping as shapely_mapping
                p_rows = conn.execute(
                    """
                    SELECT p.parcel_uid, p.name, pv.geom_wkb, pv.coord_source_grade
                    FROM parcels p
                    JOIN parcel_versions pv ON pv.version_id = p.current_version_id
                    WHERE p.plot_id = ? AND p.lifecycle_status = 'active'
                    """,
                    (plot_id,),
                ).fetchall()
                for pr in p_rows:
                    unbound_geometries.append({
                        "id": pr["parcel_uid"],
                        "name": pr["name"] or pr["parcel_uid"],
                        "geometry": shapely_mapping(from_wkb(pr["geom_wkb"])),
                        "meta": {"approximate": str(pr["coord_source_grade"]).startswith("gcj02_")},
                    })
                conn.execute(
                    "UPDATE parcels SET lifecycle_status = 'retired', revision_no = revision_no + 1, updated_at = ? WHERE plot_id = ? AND lifecycle_status = 'active'",
                    (now, plot_id),
                )

            conn.execute("UPDATE plots SET status = 'archived', updated_at = ? WHERE id = ?", (now, plot_id))
            conn.execute("UPDATE seasons SET status = 'archived', updated_at = ? WHERE plot_id = ? AND status = 'open'", (now, plot_id))
        return {
            "archived": True,
            "plot_id": plot_id,
            "status": "archived",
            "moved_to_pending": moved_records,
            "unbound_geometries": unbound_geometries,
        }

    def delete_plot(self, plot_id: str, *, mode: str = "archive") -> dict[str, Any]:
        """Physical cascade deletion is permanently retired; only soft archive / detach-archive is allowed."""
        if mode == "cascade":
            raise RecordError(
                "物理级联删库（mode='cascade'）已永久禁用；请使用软归档（archive）保护历史空间与农事档案",
                code="cascade_delete_forbidden",
                status=400,
            )
        if mode not in ("archive", "detach"):
            raise RecordError(f"不支持的归档模式：{mode}（仅支持 archive 或 detach）", code="invalid_payload", status=400)
        res = self.archive_plot(plot_id, detach_events=(mode == "detach"))
        return {**res, "deleted": False, "mode": mode}

    @staticmethod
    def _validate_season_dates(start_date: Any, end_date: Any) -> tuple[str | None, str | None]:
        try:
            validated = SeasonInfo.model_validate({"start_date": start_date, "end_date": end_date})
        except ValueError as exc:
            raise RecordError(f"作季起止日期无效：{exc}", code="invalid_payload") from exc
        return validated.start_date, validated.end_date

    def create_season(
        self,
        *,
        plot_id: str,
        label: str,
        crop_type=None,
        wheat_type=None,
        ledger_area_mu=None,
        area_basis_policy: str = "ledger_first",
        start_date=None,
        end_date=None,
    ) -> dict[str, Any]:
        if not isinstance(plot_id, str) or not plot_id.strip():
            raise RecordError("请选择所属地块", code="invalid_payload")
        if not isinstance(label, str) or not label.strip():
            raise RecordError("作季名称不能为空", code="invalid_payload")
        if area_basis_policy not in ("ledger_first", "confirmed_geom_first", "manual_override"):
            raise RecordError("无效的面积折算策略", code="invalid_payload")
        clean_start, clean_end = self._validate_season_dates(start_date, end_date)
        clean_label = label.strip()
        base_crop, base_subtype, _ = self._normalize_crop(crop_type, wheat_type)
        clean_ledger = None
        if ledger_area_mu not in (None, ""):
            clean_ledger = BasicInfo.model_validate({"area_mu": ledger_area_mu}).area_mu

        self._ensure_initialized()
        now = _now()
        now_ts = time.time()
        sid = str(uuid.uuid4())
        commit_id = f"cbat_{uuid.uuid4().hex}"
        with self.adb.write_tx(durability="normal", reason="create_season") as conn:
            plot = conn.execute("SELECT * FROM plots WHERE id = ? AND status != 'voided'", (plot_id,)).fetchone()
            if plot is None:
                raise RecordError("所属地块不存在", code="plot_not_found", status=404)
            if plot["status"] == "archived":
                raise RecordError("所属地块已归档", code="plot_archived", status=409)
            dup = conn.execute("SELECT id FROM seasons WHERE plot_id = ? AND label = ? AND status IN ('open', 'locked')", (plot_id, clean_label)).fetchone()
            if dup is not None:
                raise RecordError(f"该地块下已存在作季「{clean_label}」", code="season_conflict", status=409)

            eff_ledger = clean_ledger if clean_ledger is not None else plot["default_ledger_area_mu"]
            area_src = "season_ledger" if clean_ledger is not None else ("plot_default" if eff_ledger is not None else None)

            conn.execute(
                """
                INSERT INTO commit_batches(commit_id, session_id, kind, plot_id, season_id, summary, receipt_json, created_at, created_ts)
                VALUES (?, NULL, 'agri_manage', ?, NULL, '新建作季', '{}', ?, ?)
                """,
                (commit_id, plot_id, now, now_ts),
            )
            conn.execute(
                """
                INSERT INTO seasons(
                    id, plot_id, label, crop_type, wheat_type, crop_year,
                    start_date, end_date,
                    ledger_area_mu, area_source, area_basis_policy, status, version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 1, ?, ?)
                """,
                (sid, plot_id, clean_label, base_crop, base_subtype, season_year(clean_label), clean_start, clean_end, eff_ledger, area_src, area_basis_policy, now, now),
            )
            conn.execute("UPDATE commit_batches SET season_id = ? WHERE commit_id = ?", (sid, commit_id))
            self.spatial.initialize_season_bindings_from_farm_pool(
                conn, commit_id=commit_id, season_id=sid, plot_id=plot_id, now=now,
            )

        env_sync.schedule(self.adb, sid)
        ctx = self.context()
        return next(s for s in ctx["seasons"] if s["id"] == sid)

    def update_season(
        self,
        season_id: str,
        *,
        label=None,
        crop_type=_UNSET,
        wheat_type=_UNSET,
        ledger_area_mu=_UNSET,
        area_basis_policy=None,
        manual_override_mu=_UNSET,
        manual_override_reason=None,
        start_date=_UNSET,
        end_date=_UNSET,
    ) -> dict[str, Any]:
        if not isinstance(season_id, str) or not season_id.strip():
            raise RecordError("缺少 season_id", code="invalid_payload")
        self._ensure_initialized()
        now = _now()
        with self.adb.write_tx(durability="normal", reason="update_season") as conn:
            s = conn.execute("SELECT * FROM seasons WHERE id = ? AND status != 'voided'", (season_id,)).fetchone()
            if s is None:
                raise RecordError("作季不存在", code="season_not_found", status=404)
            if s["status"] in ("locked", "archived"):
                raise RecordError("作季已结季封存，禁止修改台账面积、作物或名称；如需修订请先执行带理由的审计解封", code="season_locked", status=409)

            new_label = label.strip() if isinstance(label, str) and label.strip() else s["label"]
            if label is not None and (not isinstance(label, str) or not label.strip()):
                raise RecordError("作季名称不能为空", code="invalid_payload")
            if new_label != s["label"]:
                dup = conn.execute(
                    "SELECT id FROM seasons WHERE plot_id = ? AND label = ? AND id != ? AND status IN ('open', 'locked')",
                    (s["plot_id"], new_label, season_id),
                ).fetchone()
                if dup is not None:
                    raise RecordError(f"已存在同名作季「{new_label}」", code="season_conflict", status=409)

            req_crop = crop_type if crop_type is not _UNSET else s["crop_type"]
            req_sub = wheat_type if wheat_type is not _UNSET else (
                None if (crop_type is not _UNSET and crop_type != "wheat") else s["wheat_type"]
            )
            base_crop, base_subtype, _ = self._normalize_crop(req_crop, req_sub)

            raw_start = s["start_date"] if start_date is _UNSET else start_date
            raw_end = s["end_date"] if end_date is _UNSET else end_date
            new_start, new_end = self._validate_season_dates(raw_start, raw_end)

            new_ledger = s["ledger_area_mu"]
            new_area_src = s["area_source"]
            if ledger_area_mu is not _UNSET:
                if ledger_area_mu in (None, ""):
                    new_ledger = None
                    new_area_src = None
                else:
                    new_ledger = BasicInfo.model_validate({"area_mu": ledger_area_mu}).area_mu
                    new_area_src = "season_ledger"

            new_policy = area_basis_policy or s["area_basis_policy"]
            if new_policy not in ("ledger_first", "confirmed_geom_first", "manual_override"):
                raise RecordError("无效的面积折算策略", code="invalid_payload")

            new_override = s["manual_override_mu"] if manual_override_mu is _UNSET else (
                None if manual_override_mu in (None, "") else BasicInfo.model_validate({"area_mu": manual_override_mu}).area_mu
            )
            new_reason = manual_override_reason.strip() if isinstance(manual_override_reason, str) else s["manual_override_reason"]
            if new_policy == "manual_override" and (not new_override or not new_reason):
                raise RecordError("manual_override 模式必须同时提供正数面积与非空审计理由", code="override_reason_required")

            conn.execute(
                """
                UPDATE seasons
                SET label = ?, crop_type = ?, wheat_type = ?, start_date = ?, end_date = ?,
                    ledger_area_mu = ?, area_source = ?,
                    area_basis_policy = ?, manual_override_mu = ?, manual_override_reason = ?,
                    version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_label, base_crop, base_subtype, new_start, new_end,
                    new_ledger, new_area_src,
                    new_policy, new_override, new_reason, now, season_id,
                ),
            )
        env_sync.schedule(self.adb, season_id)
        ctx = self.context()
        return next(item for item in ctx["seasons"] if item["id"] == season_id)

    def delete_season(self, season_id: str) -> dict[str, Any]:
        """Soft-archive season without physical deletion."""
        if not isinstance(season_id, str) or not season_id.strip():
            raise RecordError("缺少 season_id", code="invalid_payload")
        self._ensure_initialized()
        now = _now()
        with self.adb.write_tx(durability="normal", reason="archive_season") as conn:
            s = conn.execute("SELECT * FROM seasons WHERE id = ? AND status IN ('open', 'locked')", (season_id,)).fetchone()
            if s is None:
                raise RecordError("作季不存在", code="season_not_found", status=404)
            if s["status"] == "locked":
                raise RecordError("作季处于结季封存态，禁止归档移除", code="season_locked", status=409)
            ev_cnt = int(
                conn.execute("SELECT COUNT(*) FROM agri_events WHERE season_id = ? AND is_voided = 0", (season_id,)).fetchone()[0]
            )
            conn.execute("UPDATE seasons SET status = 'archived', updated_at = ? WHERE id = ?", (now, season_id))
        return {
            "id": season_id,
            "season_id": season_id,
            "plot_id": s["plot_id"],
            "label": s["label"],
            "archived": True,
            "deleted": False,
            "archived_events": ev_cnt,
            "status": "archived",
        }

    def lock_season(self, season_id: str, *, reason: str | None = None, session_id: str | None = None) -> dict[str, Any]:
        """Seal an open season with FULL durability, hot backup, and a self-contained reproducible snapshot."""
        if not isinstance(season_id, str) or not season_id.strip():
            raise RecordError("缺少 season_id", code="invalid_payload")
        self._ensure_initialized()
        clean_reason = reason.strip()[:500] if isinstance(reason, str) and reason.strip() else "显式结季封存"

        # Pre-compute exact deduplicated union area and best-effort environment sync before write gate
        recon_exact = self.spatial.get_season_reconciliation(season_id, include_exact_union=True)
        env_sync.sync_season_now(self.adb, season_id, for_lock=True)

        with self.adb.write_tx(durability="full_with_backup", reason=f"lock_season_{season_id[:8]}") as conn:
            s = conn.execute("SELECT * FROM seasons WHERE id = ? AND status != 'voided'", (season_id,)).fetchone()
            if s is None:
                raise RecordError("作季不存在", code="season_not_found", status=404)
            if s["status"] == "locked":
                raise RecordError("该作季已处于封存状态", code="season_already_locked", status=409)
            if s["status"] == "archived":
                raise RecordError("该作季已归档，无法封存", code="season_archived", status=409)

            agg = self._assemble_season_aggregate(conn, season_id)
            sp_rows = conn.execute(
                """
                SELECT sp.season_parcel_id, sp.parcel_uid, sp.parcel_version_id, sp.membership_role,
                       sp.snapshot_area_mu, pv.version_no, pv.geom_sha256, pv.coord_source_grade
                FROM season_parcels sp
                JOIN parcel_versions pv ON pv.version_id = sp.parcel_version_id
                WHERE sp.season_id = ? AND sp.superseded_at IS NULL
                ORDER BY sp.parcel_uid ASC
                """,
                (season_id,),
            ).fetchall()
            frozen_bindings = [dict(r) for r in sp_rows]
            boundary_digest = sha256_hex(encode(frozen_bindings).encode("utf-8"))

            # Reference attachment file SHA-256 without embedding binary payloads
            att_refs: list[dict[str, Any]] = []
            for src in agg["sources"]:
                aid = src.get("attachment_id")
                if aid:
                    arow = conn.execute("SELECT storage_name, size FROM attachments WHERE id = ?", (aid,)).fetchone()
                    f_sha = None
                    if arow and (fpath := self.attachments_dir / arow["storage_name"]).is_file():
                        f_sha = sha256_file(fpath)
                    att_refs.append({
                        "attachment_id": aid,
                        "attachment_version": src.get("attachment_version"),
                        "storage_name": arow["storage_name"] if arow else None,
                        "file_sha256": f_sha,
                    })
            sources_digest = sha256_hex(encode({"sources": agg["sources"], "attachments": att_refs}).encode("utf-8"))

            max_lno = int(
                conn.execute("SELECT COALESCE(MAX(lock_no), 0) FROM season_lock_snapshots WHERE season_id = ?", (season_id,)).fetchone()[0]
            )
            lock_no = max_lno + 1
            lock_id = f"slock_{uuid.uuid4().hex}"
            now = _now()

            # Freeze weather/soil reference tables BEFORE setting status='locked' (T4 triggers block after lock)
            w_sync_row = conn.execute("SELECT * FROM season_weather_sync WHERE season_id = ?", (season_id,)).fetchone()
            w_sync_doc = dict(w_sync_row) if w_sync_row else None
            if (
                w_sync_doc is not None
                and w_sync_doc.get("status") == "ongoing"
                and w_sync_doc.get("covered_until")
                and w_sync_doc.get("window_to")
                and w_sync_doc["covered_until"] >= w_sync_doc["window_to"]
            ):
                conn.execute(
                    "UPDATE season_weather_sync SET status = 'complete', updated_at = ? WHERE season_id = ?",
                    (now, season_id),
                )
                w_sync_doc["status"] = "complete"
                w_sync_doc["updated_at"] = now
            w_daily_rows = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM season_weather_daily WHERE season_id = ? ORDER BY date ASC",
                    (season_id,),
                ).fetchall()
            ]
            s_sync_row = conn.execute("SELECT * FROM season_soil_sync WHERE season_id = ?", (season_id,)).fetchone()
            s_sync_doc = dict(s_sync_row) if s_sync_row else None
            s_layer_rows = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM season_soil_layers WHERE season_id = ? ORDER BY depth_top_cm ASC",
                    (season_id,),
                ).fetchall()
            ]
            weather_digest = sha256_hex(encode({"sync": w_sync_doc, "daily": w_daily_rows}).encode("utf-8"))
            soil_digest = sha256_hex(encode({"sync": s_sync_doc, "layers": s_layer_rows}).encode("utf-8"))
            weather_status = w_sync_doc["status"] if w_sync_doc else "pending_window"
            soil_status = s_sync_doc["status"] if s_sync_doc else "pending_location"

            snapshot_doc = {
                "lock_id": lock_id,
                "lock_no": lock_no,
                "season_id": season_id,
                "plot_id": s["plot_id"],
                "locked_at": now,
                "lock_reason": clean_reason,
                "calc_engine_version": "v7.0",
                "record": agg["record"],
                "events": agg["events"],
                "calculated": agg["calculated"],
                "area_reconciliation": recon_exact,
                "frozen_parcel_bindings": frozen_bindings,
                "attachment_references": att_refs,
                "environment": {
                    "weather_sync": w_sync_doc,
                    "weather_daily": w_daily_rows,
                    "weather_digest": weather_digest,
                    "soil_sync": s_sync_doc,
                    "soil_layers": s_layer_rows,
                    "soil_digest": soil_digest,
                },
                "boundary_digest": boundary_digest,
                "sources_digest": sources_digest,
            }

            conn.execute(
                """
                INSERT INTO season_lock_snapshots(
                    lock_id, season_id, lock_no, snapshot_json, boundary_digest, sources_digest, locked_at, lock_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (lock_id, season_id, lock_no, encode(snapshot_doc), boundary_digest, sources_digest, now, clean_reason),
            )
            conn.execute(
                """
                UPDATE seasons
                SET status = 'locked', locked_at = ?, active_lock_id = ?, version = version + 1, updated_at = ?
                WHERE id = ?
                """,
                (now, lock_id, now, season_id),
            )

        return {
            "status": "locked",
            "season_id": season_id,
            "lock_id": lock_id,
            "lock_no": lock_no,
            "boundary_digest": boundary_digest,
            "sources_digest": sources_digest,
            "weather_status": weather_status,
            "soil_status": soil_status,
            "weather_digest": weather_digest,
            "soil_digest": soil_digest,
            "locked_at": now,
        }

    def unlock_season(self, season_id: str, *, reason: str, session_id: str | None = None) -> dict[str, Any]:
        """Audited season unlock. Never mutates historical lock snapshots or upgrades frozen parcel versions."""
        if not isinstance(reason, str) or len(reason.strip()) < 2:
            raise RecordError("解封已封存作季必须提供明确的审计理由（至少 2 个字符）", code="unlock_reason_required", status=400)
        clean_reason = reason.strip()[:500]
        self._ensure_initialized()
        with self.adb.write_tx(durability="full_with_backup", reason=f"unlock_season_{season_id[:8]}") as conn:
            s = conn.execute("SELECT * FROM seasons WHERE id = ? AND status != 'voided'", (season_id,)).fetchone()
            if s is None:
                raise RecordError("作季不存在", code="season_not_found", status=404)
            if s["status"] != "locked":
                raise RecordError("当前作季未处于封存状态", code="season_not_locked", status=409)
            now = _now()
            lock_id = s["active_lock_id"]
            if lock_id:
                conn.execute(
                    "UPDATE season_lock_snapshots SET unlocked_at = ?, unlock_reason = ? WHERE lock_id = ? AND unlocked_at IS NULL",
                    (now, clean_reason, lock_id),
                )
            # Note: T6 explicitly allows status 'locked' -> 'open' only when all area/crop business columns stay unchanged!
            conn.execute(
                "UPDATE seasons SET status = 'open', locked_at = NULL, active_lock_id = NULL, version = version + 1, updated_at = ? WHERE id = ?",
                (now, season_id),
            )
        return {"status": "open", "season_id": season_id, "unlocked_lock_id": lock_id, "unlocked_at": now, "reason": clean_reason}

    def list_season_lock_snapshots(self, season_id: str) -> list[dict[str, Any]]:
        with self.adb.read_tx() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT * FROM season_lock_snapshots WHERE season_id = ? ORDER BY lock_no DESC",
                (season_id,),
            ).fetchall()
            return [
                {
                    **{k: r[k] for k in r.keys() if k != "snapshot_json"},
                    "snapshot": json.loads(r["snapshot_json"]),
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Manual Workbench Event CRUD & Unassigned Pending Promotion
    # ------------------------------------------------------------------

    def upsert_event_manual(
        self,
        *,
        plot_id: str | None = None,
        season_id: str | None = None,
        record_id: str | None = None,
        event_id: str | None = None,
        patch: dict[str, Any],
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise RecordError("修改内容必须是对象", code="invalid_payload")
        self._ensure_initialized()
        now = _now()
        now_ts = time.time()

        with self.adb.write_tx(durability="normal", reason="manual_event_upsert") as conn:
            target_pending = None
            if record_id:
                u_row = conn.execute(
                    "SELECT * FROM unassigned_events WHERE pending_id = ? AND is_voided = 0",
                    (record_id,),
                ).fetchone()
                if u_row is not None:
                    if u_row["resolved_commit_id"] is not None:
                        raise RecordError("待归属记录已归档，请刷新页面", code="pending_conflict", status=409)
                    target_pending = dict(u_row)
                else:
                    orig = self._find_record_conn(conn, record_id)
                    plot_id = orig["plot_id"]
                    season_id = orig["season_id"]

            if target_pending is not None:
                prow = self._unassigned_row_to_record(target_pending)
                base_record = copy.deepcopy(prow["record"])
                meta = validate_field_meta(copy.deepcopy((base_record.get("metadata") or {}).get("field_meta") or {}))
                all_events = events_from_record(base_record, meta)
                existing_sources = copy.deepcopy(prow["sources"])

                candidate, eid, idx = self._prepare_manual_candidate(all_events, event_id, patch, base_record)
                for fname in candidate.pop("_changed_fields", set()):
                    fpath = event_path(eid, fname)
                    val = candidate.get(fname)
                    if known_field(val):
                        meta[fpath] = {"state": "known", "value": copy.deepcopy(val), "source": "manual_web"}
                    else:
                        meta.pop(fpath, None)
                if idx is not None:
                    all_events[idx] = candidate
                else:
                    all_events.append(candidate)

                final = validate_record(record_with_events(base_record, all_events), field_meta=meta, tolerant=True)
                final_events = events_from_record(final)
                updated_ev = next((item for item in final_events if item.get("event_id") == eid), candidate)
                manual_sources = _sources([
                    *existing_sources,
                    {"kind": "manual", "raw": encode(patch), "processor": "web_ui_edit", "reviewed": True},
                ])
                final["metadata"].update(
                    schema_version=RECORD_SCHEMA_VERSION, assignment_state="unassigned",
                    field_meta=meta, sources=manual_sources, updated_at=now,
                )
                new_payload = {**prow["data"], "record": final}
                conn.execute(
                    "UPDATE unassigned_events SET payload_json = ?, sources_json = ? WHERE pending_id = ?",
                    (encode(new_payload), encode(manual_sources), target_pending["pending_id"]),
                )
                after_u = conn.execute("SELECT * FROM unassigned_events WHERE pending_id = ?", (target_pending["pending_id"],)).fetchone()
                return {"record": self._unassigned_row_to_record(after_u), "event": updated_ev, "version": 1}

            if not plot_id or not season_id:
                raise RecordError("新增或修改农事记录须指定地块与作季", code="invalid_payload")
            s_row = conn.execute("SELECT * FROM seasons WHERE id = ? AND plot_id = ? AND status != 'voided'", (season_id, plot_id)).fetchone()
            p_row = conn.execute("SELECT * FROM plots WHERE id = ? AND status != 'voided'", (plot_id,)).fetchone()
            if s_row is None or p_row is None:
                raise RecordError("地块或作季不存在", code="context_conflict", status=404)
            if s_row["status"] in ("locked", "archived"):
                raise RecordError("作季已结季封存，禁止修改农事事件", code="season_locked", status=409)
            cur_ver = int(s_row["version"])
            if expected_version is not None and cur_ver != expected_version:
                raise RecordError("农事数据已被更新，请刷新后再试", code="season_conflict", status=409)

            base_record = {
                "basic_info": {"plot_id": plot_id, "plot_name": p_row["name"], **({"area_mu": float(s_row["ledger_area_mu"])} if s_row["ledger_area_mu"] else {})},
                "season_info": {
                    "season_id": season_id, "season_label": s_row["label"],
                    **({"crop_type": s_row["crop_type"]} if s_row["crop_type"] else {}),
                    **({"wheat_type": s_row["wheat_type"]} if s_row["wheat_type"] else {}),
                },
                "metadata": {},
            }
            target_events: list[dict[str, Any]] = []
            ev_meta: dict[str, Any] = {}
            if event_id is not None:
                er = conn.execute(
                    "SELECT * FROM agri_events WHERE event_id = ? AND season_id = ? AND is_voided = 0",
                    (event_id, season_id),
                ).fetchone()
                if er is not None:
                    p_payload = json.loads(er["payload_json"] or "{}")
                    ev_meta = validate_field_meta(json.loads(er["field_meta_json"] or "{}"))
                    ep_uids = [
                        r[0]
                        for r in conn.execute(
                            """
                            SELECT sp.parcel_uid
                            FROM event_parcels ep
                            JOIN season_parcels sp ON sp.season_parcel_id = ep.season_parcel_id
                            WHERE ep.event_id = ? AND ep.season_id = ?
                            """,
                            (event_id, season_id),
                        ).fetchall()
                    ]
                    existing_ev_dict: dict[str, Any] = {
                        **p_payload,
                        "event_id": er["event_id"],
                        "category": er["category"],
                        "parcel_scope": er["parcel_scope"],
                    }
                    if er["event_date"]:
                        existing_ev_dict["date"] = er["event_date"]
                    if er["date_raw"]:
                        existing_ev_dict["date_raw"] = er["date_raw"]
                    if er["covered_area_mu"] is not None:
                        existing_ev_dict["covered_area_mu"] = float(er["covered_area_mu"])
                    if ep_uids:
                        existing_ev_dict["parcel_uids"] = ep_uids
                    target_events.append(existing_ev_dict)

            candidate, eid, idx = self._prepare_manual_candidate(target_events, event_id, patch, base_record)
            changed_fields = candidate.pop("_changed_fields", set())
            manual_sources = _sources([
                {"kind": "manual", "raw": encode(patch), "processor": "web_ui_edit", "reviewed": True},
            ])
            candidate["source_ids"] = list(dict.fromkeys([*(candidate.get("source_ids") or []), manual_sources[-1]["id"]]))
            for fname in changed_fields:
                fpath = event_path(eid, fname)
                val = candidate.get(fname)
                if known_field(val):
                    ev_meta[fpath] = {"state": "known", "value": copy.deepcopy(val), "source": "manual_web"}
                else:
                    ev_meta.pop(fpath, None)

            ref_year = s_row["crop_year"] or season_year(s_row["label"])
            final = validate_record(record_with_events(base_record, [candidate]), field_meta=ev_meta, default_year=ref_year, tolerant=True)
            final_events = events_from_record(final)
            updated_ev = next((item for item in final_events if item.get("event_id") == eid), candidate)

            commit_id = f"cbat_{uuid.uuid4().hex}"
            new_ver = cur_ver + 1
            conn.execute(
                """
                INSERT INTO commit_batches(commit_id, session_id, kind, plot_id, season_id, summary, receipt_json, created_at, created_ts)
                VALUES (?, NULL, 'agri_manage', ?, ?, '工作台手动编辑农事事件', '{}', ?, ?)
                """,
                (commit_id, plot_id, season_id, now, now_ts),
            )
            before_s = dict(s_row)
            conn.execute("UPDATE seasons SET version = ?, updated_at = ? WHERE id = ?", (new_ver, now, season_id))
            after_s = dict(conn.execute("SELECT * FROM seasons WHERE id = ?", (season_id,)).fetchone())
            self._rec_mut(conn, commit_id, "seasons", season_id, "update", before_s, after_s)

            final["metadata"].update(
                schema_version=RECORD_SCHEMA_VERSION,
                assignment_state="assigned",
                completeness="incomplete" if not updated_ev.get("date") else "complete",
                field_meta=ev_meta,
                sources=manual_sources,
                version=new_ver,
            )
            recon_cached = self._persist_normalized_season_state(
                conn,
                commit_id=commit_id,
                plot_id=plot_id,
                season_id=season_id,
                final_record=final,
                delta_events=[{**updated_ev, "intent": "correct" if idx is not None else "add"}],
                all_meta=ev_meta,
                sources=manual_sources,
                raw_inputs=[],
                now=now,
                update_profile=False,
            )
            result_manual = {
                "record": self._assemble_season_aggregate(conn, season_id, precomputed_recon=recon_cached),
                "event": updated_ev,
                "version": new_ver,
            }

        env_sync.schedule(self.adb, season_id)
        return result_manual

    def _prepare_manual_candidate(self, all_events: list[dict], event_id: str | None, patch: dict, base_record: dict):
        if event_id is not None:
            idx = next((i for i, item in enumerate(all_events) if item.get("event_id") == event_id), None)
            if idx is None:
                raise RecordError("目标农事事件不存在", code="event_not_found", status=404)
            candidate = copy.deepcopy(all_events[idx])
            category = str(patch.get("category") or candidate["category"])
            if category != candidate["category"]:
                raise RecordError("不支持直接修改已有事件的农事类别", code="invalid_payload")
        else:
            category = str(patch.get("category") or "")
            if category not in SECTIONS:
                raise RecordError("无效的农事类别", code="invalid_payload")
            candidate = {"event_id": str(uuid.uuid4()), "category": category}
            idx = None

        changed_fields = self._apply_event_patch(candidate, patch, category)
        eid = candidate["event_id"]
        model_cls = MODELS[category]
        model_input = {k: v for k, v in candidate.items() if k in model_cls.model_fields and k != "category"}
        if category == "cost":
            model_input["category"] = candidate.get("cost_category")
        try:
            crop_ctx = {"crop_type": (base_record.get("season_info") or {}).get("crop_type")}
            model_cls.model_validate(model_input, context=crop_ctx)
        except Exception as exc:
            raise RecordError(f"农事字段校验失败：{exc}", code="invalid_payload") from exc
        candidate["_changed_fields"] = changed_fields
        return candidate, eid, idx

    def delete_event_manual(self, record_id: str, event_id: str, *, expected_version: int | None = None) -> dict[str, Any]:
        """Soft-void a single agri event without physical row deletion."""
        self._ensure_initialized()
        now = _now()
        now_ts = time.time()

        with self.adb.write_tx(durability="normal", reason="manual_event_void") as conn:
            u_row = conn.execute(
                "SELECT * FROM unassigned_events WHERE pending_id = ? AND is_voided = 0",
                (record_id,),
            ).fetchone()
            if u_row is not None:
                if u_row["resolved_commit_id"] is not None:
                    raise RecordError("待归属记录已归档，请刷新页面", code="pending_conflict", status=409)
                prow = self._unassigned_row_to_record(u_row)
                base_rec = copy.deepcopy(prow["record"])
                meta = validate_field_meta(copy.deepcopy((base_rec.get("metadata") or {}).get("field_meta") or {}))
                all_evs = events_from_record(base_rec, meta)
                remaining = [ev for ev in all_evs if ev.get("event_id") != event_id]
                if len(remaining) == len(all_evs):
                    raise RecordError("目标农事事件不存在", code="event_not_found", status=404)
                prefix = f'events[{json.dumps(event_id, ensure_ascii=False)}]'
                meta = {k: v for k, v in meta.items() if k != prefix and not k.startswith(prefix + ".")}
                final = validate_record(record_with_events(base_rec, remaining), field_meta=meta, tolerant=True)
                final["metadata"].update(schema_version=RECORD_SCHEMA_VERSION, assignment_state="unassigned", field_meta=meta, updated_at=now)
                conn.execute(
                    "UPDATE unassigned_events SET payload_json = ? WHERE pending_id = ?",
                    (encode({**prow["data"], "record": final}), record_id),
                )
                return {"deleted": True, "voided": True, "event_id": event_id, "version": 1}

            orig = self._find_record_conn(conn, record_id)
            season_id = orig["season_id"]
            plot_id = orig["plot_id"]
            s_row = conn.execute("SELECT * FROM seasons WHERE id = ?", (season_id,)).fetchone()
            if s_row["status"] in ("locked", "archived"):
                raise RecordError("作季已结季封存，禁止作废农事事件", code="season_locked", status=409)
            cur_ver = int(s_row["version"])
            if expected_version is not None and cur_ver != expected_version:
                raise RecordError("农事数据已被更新，请刷新后再试", code="season_conflict", status=409)

            ev_row = conn.execute(
                "SELECT * FROM agri_events WHERE event_id = ? AND season_id = ? AND is_voided = 0",
                (event_id, season_id),
            ).fetchone()
            if ev_row is None:
                raise RecordError("目标农事事件不存在", code="event_not_found", status=404)

            commit_id = f"cbat_{uuid.uuid4().hex}"
            new_ver = cur_ver + 1
            conn.execute(
                """
                INSERT INTO commit_batches(commit_id, session_id, kind, plot_id, season_id, summary, receipt_json, created_at, created_ts)
                VALUES (?, NULL, 'agri_manage', ?, ?, '作废单条农事事件', '{}', ?, ?)
                """,
                (commit_id, plot_id, season_id, now, now_ts),
            )
            before_ev = self._snapshot_event_row(conn, event_id)
            conn.execute(
                "UPDATE agri_events SET is_voided = 1, revision_no = revision_no + 1, commit_id = ?, updated_at = ? WHERE event_id = ?",
                (commit_id, now, event_id),
            )
            after_ev = self._snapshot_event_row(conn, event_id)
            self._rec_mut(conn, commit_id, "agri_events", event_id, "void", before_ev, after_ev)

            before_s = dict(s_row)
            conn.execute("UPDATE seasons SET version = ?, updated_at = ? WHERE id = ?", (new_ver, now, season_id))
            after_s = dict(conn.execute("SELECT * FROM seasons WHERE id = ?", (season_id,)).fetchone())
            self._rec_mut(conn, commit_id, "seasons", season_id, "update", before_s, after_s)

            void_res = {"deleted": True, "voided": True, "event_id": event_id, "version": new_ver}

        env_sync.schedule(self.adb, season_id)
        return void_res

    def assign_pending_records(
        self,
        *,
        record_ids: list[str],
        plot_id: str | None = None,
        create_plot_name: str | None = None,
        area_mu=None,
        season_id: str | None = None,
        season_label: str | None = None,
        crop_type=None,
        wheat_type=None,
        event_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(record_ids, list) or not record_ids or any(not isinstance(x, str) or not x.strip() for x in record_ids):
            raise RecordError("请选择待归属农事记录", code="invalid_payload")
        if len(record_ids) > 50:
            raise RecordError("单次最多批量归属 50 条暂存记录", code="invalid_payload")
        if bool(plot_id) == bool(create_plot_name and str(create_plot_name).strip()):
            raise RecordError("请明确选择已有地块或新建地块名称", code="invalid_payload")
        event_filter: set[str] | None = None
        if event_ids is not None:
            if not isinstance(event_ids, list) or not event_ids or any(not isinstance(x, str) or not x.strip() for x in event_ids):
                raise RecordError("event_ids 必须是非空事件 ID 数组", code="invalid_payload")
            event_filter = {x.strip() for x in event_ids}

        base_crop, base_subtype, _ = self._normalize_crop(crop_type, wheat_type)
        clean_area = None
        if area_mu not in (None, ""):
            try:
                clean_area = BasicInfo.model_validate({"area_mu": area_mu}).area_mu
            except ValueError as exc:
                raise RecordError(f"地块面积无效：{exc}", code="invalid_payload") from exc

        self._ensure_initialized()
        now = _now()
        now_ts = time.time()

        with self.adb.write_tx(durability="normal", reason="assign_pending") as conn:
            ph = ",".join("?" for _ in record_ids)
            u_rows = conn.execute(
                f"SELECT * FROM unassigned_events WHERE pending_id IN ({ph}) AND is_voided = 0 AND resolved_commit_id IS NULL",
                tuple(record_ids),
            ).fetchall()
            if len(u_rows) != len(set(record_ids)):
                raise RecordError("部分待归属记录不存在或已归档，请刷新页面", code="pending_conflict", status=409)
            parsed_pending = [(dict(r), self._unassigned_row_to_record(r)) for r in u_rows]

            commit_id = f"cbat_{uuid.uuid4().hex}"
            if create_plot_name and str(create_plot_name).strip():
                clean_pname = str(create_plot_name).strip()
                if conn.execute("SELECT id FROM plots WHERE name = ? AND status = 'active'", (clean_pname,)).fetchone():
                    raise RecordError(f"地块「{clean_pname}」已存在，请直接选择已有地块", code="context_conflict", status=409)
                pid = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO plots(id, name, default_ledger_area_mu, status, created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?)",
                    (pid, clean_pname, clean_area, now, now),
                )
                created_plot_after = dict(conn.execute("SELECT * FROM plots WHERE id = ?", (pid,)).fetchone())
                target_area = clean_area
            else:
                plot_row = conn.execute("SELECT * FROM plots WHERE id = ? AND status != 'voided'", (plot_id,)).fetchone()
                if plot_row is None:
                    raise RecordError("目标地块不存在", code="plot_not_found", status=404)
                if plot_row["status"] == "archived":
                    raise RecordError("目标地块已归档", code="plot_archived", status=409)
                pid = plot_row["id"]
                clean_pname = plot_row["name"]
                target_area = plot_row["default_ledger_area_mu"]
                created_plot_after = None

            conn.execute(
                """
                INSERT INTO commit_batches(commit_id, session_id, kind, plot_id, season_id, summary, receipt_json, created_at, created_ts)
                VALUES (?, NULL, 'agri_manage', ?, NULL, '批量归属暂存农事记录', '{}', ?, ?)
                """,
                (commit_id, pid, now, now_ts),
            )
            if created_plot_after is not None:
                self._rec_mut(conn, commit_id, "plots", pid, "insert", None, created_plot_after)

            if season_id and season_id != "__new__":
                s_row = conn.execute("SELECT * FROM seasons WHERE id = ? AND plot_id = ? AND status != 'voided'", (season_id, pid)).fetchone()
                if s_row is None:
                    raise RecordError("作季不存在或不属于所选地块", code="season_not_found", status=404)
                if s_row["status"] in ("locked", "archived"):
                    raise RecordError("目标作季已封存", code="season_locked", status=409)
                if (s_row["crop_type"] and base_crop and s_row["crop_type"] != base_crop) or (
                    s_row["wheat_type"] and base_subtype and s_row["wheat_type"] != base_subtype
                ):
                    raise RecordError("作物类型与所选作季档案冲突", code="season_conflict", status=409)
                sid = s_row["id"]
                clean_slabel = s_row["label"]
                eff_crop = s_row["crop_type"] or base_crop
                eff_sub = s_row["wheat_type"] or base_subtype
                new_ver = int(s_row["version"]) + 1
                before_s = dict(s_row)
                conn.execute(
                    "UPDATE seasons SET crop_type = ?, wheat_type = ?, version = ?, updated_at = ? WHERE id = ?",
                    (eff_crop, eff_sub, new_ver, now, sid),
                )
                after_s = dict(conn.execute("SELECT * FROM seasons WHERE id = ?", (sid,)).fetchone())
                self._rec_mut(conn, commit_id, "seasons", sid, "update", before_s, after_s)
            else:
                clean_slabel = (season_label.strip() if isinstance(season_label, str) and season_label.strip() else None) or "未分作季"
                existing_s = conn.execute(
                    "SELECT * FROM seasons WHERE plot_id = ? AND label = ? AND status IN ('open', 'locked')",
                    (pid, clean_slabel),
                ).fetchone()
                if existing_s is not None:
                    if existing_s["status"] in ("locked", "archived"):
                        raise RecordError("目标作季已封存", code="season_locked", status=409)
                    if (existing_s["crop_type"] and base_crop and existing_s["crop_type"] != base_crop) or (
                        existing_s["wheat_type"] and base_subtype and existing_s["wheat_type"] != base_subtype
                    ):
                        raise RecordError("作物类型与已有作季档案冲突", code="season_conflict", status=409)
                    sid = existing_s["id"]
                    eff_crop = existing_s["crop_type"] or base_crop
                    eff_sub = existing_s["wheat_type"] or base_subtype
                    new_ver = int(existing_s["version"]) + 1
                    before_s = dict(existing_s)
                    conn.execute(
                        "UPDATE seasons SET crop_type = ?, wheat_type = ?, version = ?, updated_at = ? WHERE id = ?",
                        (eff_crop, eff_sub, new_ver, now, sid),
                    )
                    after_s = dict(conn.execute("SELECT * FROM seasons WHERE id = ?", (sid,)).fetchone())
                    self._rec_mut(conn, commit_id, "seasons", sid, "update", before_s, after_s)
                else:
                    sid = str(uuid.uuid4())
                    eff_crop, eff_sub = base_crop, base_subtype
                    new_ver = 1
                    eff_ledger = clean_area if clean_area is not None else target_area
                    conn.execute(
                        """
                        INSERT INTO seasons(
                            id, plot_id, label, crop_type, wheat_type, crop_year,
                            ledger_area_mu, area_source, area_basis_policy, status, version, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ledger_first', 'open', 1, ?, ?)
                        """,
                        (
                            sid, pid, clean_slabel, eff_crop, eff_sub, season_year(clean_slabel),
                            eff_ledger, "season_ledger" if eff_ledger else None, now, now,
                        ),
                    )
                    after_s = dict(conn.execute("SELECT * FROM seasons WHERE id = ?", (sid,)).fetchone())
                    self._rec_mut(conn, commit_id, "seasons", sid, "insert", None, after_s)
                    self.spatial.initialize_season_bindings_from_farm_pool(
                        conn, commit_id=commit_id, season_id=sid, plot_id=pid, now=now,
                    )

            conn.execute("UPDATE commit_batches SET season_id = ? WHERE commit_id = ?", (sid, commit_id))

            has_existing = conn.execute(
                "SELECT 1 WHERE EXISTS (SELECT 1 FROM season_profiles WHERE season_id=?) OR EXISTS (SELECT 1 FROM agri_events WHERE season_id=? AND is_voided=0)",
                (sid, sid),
            ).fetchone()
            prior_events: dict[str, dict] = {}
            profile: dict = {}
            combined_meta: dict = {}
            combined_sources: list[dict] = []
            if has_existing:
                agg = self._assemble_season_aggregate(conn, sid)
                combined_meta.update(agg["field_meta"])
                for ev in events_from_record(agg["record"], copy.deepcopy(combined_meta)):
                    prior_events[ev["event_id"]] = ev
                profile = without_events(agg["record"])
                combined_sources.extend(agg["sources"])

            moved_events: list[dict] = []
            moved_raw_inputs: list[str] = []
            pending_updates: list[tuple[dict, dict, list[dict], list[dict]]] = []

            for raw_u, prow in parsed_pending:
                p_rec = copy.deepcopy(prow["record"])
                p_meta = validate_field_meta(copy.deepcopy((p_rec.get("metadata") or {}).get("field_meta") or {}))
                p_events = events_from_record(p_rec, p_meta)
                if event_filter is None:
                    chosen, remaining = p_events, []
                else:
                    chosen = [ev for ev in p_events if ev.get("event_id") in event_filter]
                    remaining = [ev for ev in p_events if ev.get("event_id") not in event_filter]
                if not chosen:
                    continue
                chosen_ids = {ev["event_id"] for ev in chosen}
                for k, v in p_meta.items():
                    parts = path_parts(k)
                    if parts and parts[0] == ("field", "events") and parts[1][1] in chosen_ids:
                        combined_meta[k] = copy.deepcopy(v)
                moved_events.extend(chosen)
                combined_sources.extend(copy.deepcopy(prow["sources"]))
                moved_raw_inputs.extend(copy.deepcopy(prow["raw_inputs"]))
                pending_updates.append((raw_u, prow, chosen, remaining))

            if not moved_events:
                raise RecordError("未找到可归属的农事事件", code="event_not_found", status=404)

            combined_sources = _sources([
                *combined_sources,
                {"kind": "manual", "raw": encode({"assign_pending": record_ids}), "processor": "web_pending_assign", "reviewed": True},
            ])
            all_events, delta, _ = merge_events(list(prior_events.values()), moved_events)
            s_cur = conn.execute("SELECT * FROM seasons WHERE id = ?", (sid,)).fetchone()
            basic_info = {"plot_id": pid, "plot_name": clean_pname}
            if s_cur["ledger_area_mu"]:
                basic_info["area_mu"] = float(s_cur["ledger_area_mu"])
            season_info = {"season_id": sid, "season_label": clean_slabel}
            if eff_crop:
                season_info["crop_type"] = eff_crop
            if eff_sub:
                season_info["wheat_type"] = eff_sub

            base_rec = {**profile, "basic_info": basic_info, "season_info": season_info, "metadata": {}}
            final = validate_record(
                record_with_events(base_rec, all_events),
                field_meta=combined_meta,
                default_year=season_year(clean_slabel),
                tolerant=True,
            )
            final_evs = events_from_record(final)
            final["metadata"].update(
                schema_version=RECORD_SCHEMA_VERSION,
                assignment_state="assigned",
                completeness="incomplete" if any(not ev.get("date") for ev in final_evs) else "complete",
                field_meta=combined_meta,
                sources=combined_sources,
                version=new_ver,
            )

            self._persist_normalized_season_state(
                conn,
                commit_id=commit_id,
                plot_id=pid,
                season_id=sid,
                final_record=final,
                delta_events=delta,
                all_meta=combined_meta,
                sources=combined_sources,
                raw_inputs=list(dict.fromkeys(moved_raw_inputs)),
                now=now,
            )

            for raw_u, prow, chosen, remaining in pending_updates:
                pid_u = raw_u["pending_id"]
                if not remaining:
                    conn.execute("UPDATE unassigned_events SET resolved_commit_id = ? WHERE pending_id = ?", (commit_id, pid_u))
                else:
                    rem_rec = copy.deepcopy(prow["record"])
                    rem_meta = validate_field_meta(copy.deepcopy((rem_rec.get("metadata") or {}).get("field_meta") or {}))
                    for ev in chosen:
                        prefix = f'events[{json.dumps(ev["event_id"], ensure_ascii=False)}]'
                        rem_meta = {k: v for k, v in rem_meta.items() if k != prefix and not k.startswith(prefix + ".")}
                    rem_final = validate_record(record_with_events(rem_rec, remaining), field_meta=rem_meta, tolerant=True)
                    rem_final["metadata"].update(schema_version=RECORD_SCHEMA_VERSION, assignment_state="unassigned", field_meta=rem_meta, updated_at=now)
                    conn.execute(
                        "UPDATE unassigned_events SET payload_json = ? WHERE pending_id = ?",
                        (encode({**prow["data"], "record": rem_final}), pid_u),
                    )
                after_u = dict(conn.execute("SELECT * FROM unassigned_events WHERE pending_id = ?", (pid_u,)).fetchone())
                self._rec_mut(conn, commit_id, "unassigned_events", pid_u, "update", raw_u, after_u)

        env_sync.schedule(self.adb, sid)
        return {
            "assigned": True,
            "plot_id": pid,
            "plot_name": clean_pname,
            "season_id": sid,
            "season_label": clean_slabel,
            "record_id": sid,
            "moved_events": len(moved_events),
        }

    def delete_pending_records(self, *, record_ids: list[str], event_ids: list[str] | None = None) -> dict[str, Any]:
        """Soft-void unassigned pending records or selected events within them (zero physical DELETE)."""
        if not isinstance(record_ids, list) or not record_ids or any(not isinstance(x, str) or not x.strip() for x in record_ids):
            raise RecordError("请选择要清理的待归属记录", code="invalid_payload")
        event_filter: set[str] | None = None
        if event_ids is not None:
            if not isinstance(event_ids, list) or not event_ids or any(not isinstance(x, str) or not x.strip() for x in event_ids):
                raise RecordError("event_ids 必须是非空事件 ID 数组", code="invalid_payload")
            event_filter = {x.strip() for x in event_ids}

        self._ensure_initialized()
        now = _now()
        with self.adb.write_tx(durability="normal", reason="void_pending") as conn:
            ph = ",".join("?" for _ in record_ids)
            rows = conn.execute(
                f"SELECT * FROM unassigned_events WHERE pending_id IN ({ph}) AND is_voided = 0 AND resolved_commit_id IS NULL",
                tuple(record_ids),
            ).fetchall()
            if len(rows) != len(set(record_ids)):
                raise RecordError("部分待归属记录不存在或已归档", code="pending_conflict", status=409)

            if event_filter is None:
                conn.execute(
                    f"UPDATE unassigned_events SET is_voided = 1 WHERE pending_id IN ({ph}) AND resolved_commit_id IS NULL",
                    tuple(record_ids),
                )
                return {"deleted": True, "voided": True, "deleted_records": len(rows)}

            deleted_events = 0
            deleted_records = 0
            for raw in rows:
                prow = self._unassigned_row_to_record(raw)
                p_rec = copy.deepcopy(prow["record"])
                p_meta = validate_field_meta(copy.deepcopy((p_rec.get("metadata") or {}).get("field_meta") or {}))
                p_events = events_from_record(p_rec, p_meta)
                removed = [ev for ev in p_events if ev.get("event_id") in event_filter]
                remaining = [ev for ev in p_events if ev.get("event_id") not in event_filter]
                if not removed:
                    continue
                deleted_events += len(removed)
                if not remaining:
                    conn.execute("UPDATE unassigned_events SET is_voided = 1 WHERE pending_id = ?", (raw["pending_id"],))
                    deleted_records += 1
                else:
                    for ev in removed:
                        prefix = f'events[{json.dumps(ev["event_id"], ensure_ascii=False)}]'
                        p_meta = {k: v for k, v in p_meta.items() if k != prefix and not k.startswith(prefix + ".")}
                    rem_final = validate_record(record_with_events(p_rec, remaining), field_meta=p_meta, tolerant=True)
                    rem_final["metadata"].update(schema_version=RECORD_SCHEMA_VERSION, assignment_state="unassigned", field_meta=p_meta, updated_at=now)
                    conn.execute(
                        "UPDATE unassigned_events SET payload_json = ? WHERE pending_id = ?",
                        (encode({**prow["data"], "record": rem_final}), raw["pending_id"]),
                    )
            if deleted_events == 0:
                raise RecordError("目标暂存农事事件不存在", code="event_not_found", status=404)
            return {"deleted": True, "voided": True, "deleted_events": deleted_events, "deleted_records": deleted_records}

    # ------------------------------------------------------------------
    # Dependency-Checked Non-Destructive Rollback (commit_batches + commit_mutations)
    # ------------------------------------------------------------------

    @staticmethod
    def _query_commit_batches(
        conn,
        session_id: str,
        *,
        since_ts: float | None = None,
        record_ids: list[str] | None = None,
        include_op_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if conn is None:
            return []
        if since_ts is None and record_ids is not None and not record_ids:
            return []

        if include_op_id:
            query = "SELECT * FROM commit_batches WHERE session_id = ? AND (reverted_at IS NULL OR reverted_by_op_id = ?)"
            args: list[Any] = [session_id, include_op_id]
        else:
            query = "SELECT * FROM commit_batches WHERE session_id = ? AND reverted_at IS NULL"
            args = [session_id]

        filters: list[str] = []
        if since_ts is not None:
            filters.append("created_ts >= ?")
            args.append(float(since_ts))
        if record_ids:
            ph = ",".join("?" for _ in record_ids)
            filters.append(f"(commit_id IN ({ph}) OR season_id IN ({ph}))")
            args.extend(record_ids)
            args.extend(record_ids)
        if filters:
            query += " AND (" + " OR ".join(filters) + ")"
        query += " ORDER BY created_ts ASC, rowid ASC"
        return [dict(r) for r in conn.execute(query, args).fetchall()]

    def list_session_commits(
        self,
        session_id: str,
        *,
        since_ts: float | None = None,
        record_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        with self.adb.read_tx() as conn:
            rows = self._query_commit_batches(conn, session_id, since_ts=since_ts, record_ids=record_ids)
            return [{**r, "record_id": r["commit_id"]} for r in rows]

    def _evaluate_undo_batches(
        self,
        conn,
        batches: list[dict[str, Any]],
        *,
        rollback_op_id: str | None = None,
    ) -> list[dict[str, Any]]:
        accepted_batch_ids: set[str] = set()
        blocked_seasons: set[str] = set()
        evaluated_rev: list[dict[str, Any]] = []

        pids = sorted({b["plot_id"] for b in batches if b.get("plot_id")})
        plot_names: dict[str, str] = {}
        for start in range(0, len(pids), 500):
            chunk = pids[start : start + 500]
            ph = ",".join("?" for _ in chunk)
            for pr in conn.execute(f"SELECT id, name FROM plots WHERE id IN ({ph})", chunk).fetchall():
                plot_names[pr["id"]] = pr["name"]

        sids = sorted({b["season_id"] for b in batches if b.get("season_id")})
        seasons_info: dict[str, Any] = {}
        for start in range(0, len(sids), 500):
            chunk = sids[start : start + 500]
            ph = ",".join("?" for _ in chunk)
            for sr in conn.execute(f"SELECT id, label, crop_type, status FROM seasons WHERE id IN ({ph})", chunk).fetchall():
                seasons_info[sr["id"]] = sr

        cids = [
            b["commit_id"]
            for b in batches
            if not (rollback_op_id and b.get("reverted_by_op_id") == rollback_op_id)
        ]
        muts_by_cid: dict[str, list[Any]] = {}
        entities_by_table: dict[str, set[str]] = {}
        unassigned_insert_ids: set[str] = set()
        for start in range(0, len(cids), 500):
            chunk = cids[start : start + 500]
            ph = ",".join("?" for _ in chunk)
            for m in conn.execute(
                f"SELECT * FROM commit_mutations WHERE commit_id IN ({ph}) ORDER BY seq DESC",
                chunk,
            ).fetchall():
                muts_by_cid.setdefault(m["commit_id"], []).append(m)
                entities_by_table.setdefault(m["table_name"], set()).add(m["entity_id"])
                if m["table_name"] == "unassigned_events" and m["op"] == "insert":
                    unassigned_insert_ids.add(m["entity_id"])

        unreverted_by_entity: dict[tuple[str, str], list[tuple[int, str]]] = {}
        for tbl, ent_set in entities_by_table.items():
            ents = sorted(ent_set)
            for start in range(0, len(ents), 500):
                chunk = ents[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                for row in conn.execute(
                    f"""
                    SELECT cm.entity_id, cm.seq, cm.commit_id
                    FROM commit_mutations cm
                    JOIN commit_batches cb ON cb.commit_id = cm.commit_id
                    WHERE cm.table_name = ? AND cm.entity_id IN ({ph})
                      AND cb.reverted_at IS NULL
                    """,
                    [tbl, *chunk],
                ).fetchall():
                    unreverted_by_entity.setdefault((tbl, row["entity_id"]), []).append((int(row["seq"]), row["commit_id"]))

        unassigned_resolved: dict[str, str | None] = {}
        if unassigned_insert_ids:
            u_list = sorted(unassigned_insert_ids)
            for start in range(0, len(u_list), 500):
                chunk = u_list[start : start + 500]
                ph = ",".join("?" for _ in chunk)
                for ur in conn.execute(
                    f"SELECT pending_id, resolved_commit_id FROM unassigned_events WHERE pending_id IN ({ph})",
                    chunk,
                ).fetchall():
                    unassigned_resolved[ur["pending_id"]] = ur["resolved_commit_id"]

        for b in reversed(batches):
            cid = b["commit_id"]
            sid = b.get("season_id")
            pid = b.get("plot_id")
            plot_name = plot_names.get(pid) if pid else None
            sr = seasons_info.get(sid) if sid else None
            season_label = sr["label"] if sr else None
            crop_type = sr["crop_type"] if sr else None
            season_status = sr["status"] if sr else None

            if rollback_op_id and b.get("reverted_by_op_id") == rollback_op_id:
                evaluated_rev.append({
                    "record_id": cid,
                    "commit_id": cid,
                    "kind": b["kind"],
                    "plot_id": pid,
                    "season_id": sid,
                    "plot_name": plot_name,
                    "season_label": season_label,
                    "crop_type": crop_type,
                    "save_mode": "assigned" if sid else "unassigned",
                    "action_summary": b.get("summary") or "保存农事记录",
                    "created_at": b["created_at"],
                    "status": "already_reverted",
                    "conflict_code": None,
                    "conflict_reason": None,
                    "_batch": b,
                })
                accepted_batch_ids.add(cid)
                continue

            status = "ready"
            conflict_code = None
            conflict_reason = None

            if season_status in ("locked", "archived"):
                status = "conflict"
                conflict_code = "season_locked"
                conflict_reason = f"作季「{season_label or sid}」处于封存/归档状态，禁止回滚历史记录"
                if sid:
                    blocked_seasons.add(sid)
            elif sid and sid in blocked_seasons:
                status = "conflict"
                conflict_code = "downstream_dependency"
                conflict_reason = "该作季存在无法回滚的后续变更依赖，已整批拒绝覆盖"
            else:
                # Verify every mutated entity has no newer un-reverted mutation outside accepted_batch_ids
                for m in muts_by_cid.get(cid, ()):
                    m_seq = int(m["seq"])
                    later_rows = unreverted_by_entity.get((m["table_name"], m["entity_id"]), ())
                    blocking_later = [lcid for lseq, lcid in later_rows if lseq > m_seq and lcid not in accepted_batch_ids]
                    if blocking_later:
                        status = "conflict"
                        conflict_code = "downstream_dependency"
                        conflict_reason = "目标记录在此之后已被其他会话或后续操作修改，无法自动撤销"
                        if sid:
                            blocked_seasons.add(sid)
                        break

                    # For unassigned_events, check if resolved by an external un-reverted commit
                    if m["table_name"] == "unassigned_events" and m["op"] == "insert":
                        res_cid = unassigned_resolved.get(m["entity_id"])
                        if res_cid and res_cid not in accepted_batch_ids:
                            status = "conflict"
                            conflict_code = "pending_promoted"
                            conflict_reason = "该暂存记录已归属到正式作季，无法直接撤销"
                            break

            if status == "ready":
                accepted_batch_ids.add(cid)

            evaluated_rev.append({
                "record_id": cid,
                "commit_id": cid,
                "table_name": "seasons" if sid else "unassigned_events",
                "kind": b["kind"],
                "plot_id": pid,
                "season_id": sid,
                "plot_name": plot_name,
                "season_label": season_label,
                "crop_type": crop_type,
                "save_mode": "assigned" if sid else "unassigned",
                "action_summary": b.get("summary") or "保存农事记录",
                "created_at": b["created_at"],
                "status": status,
                "conflict_code": conflict_code,
                "conflict_reason": conflict_reason,
                "_batch": b,
            })

        evaluated_rev.reverse()
        return evaluated_rev

    def preview_undo_commits(
        self,
        session_id: str,
        *,
        since_ts: float | None = None,
        record_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        with self.adb.read_tx() as conn:
            batches = self._query_commit_batches(conn, session_id, since_ts=since_ts, record_ids=record_ids)
            if not batches:
                return []
            evaluated = self._evaluate_undo_batches(conn, batches)
            return [{k: v for k, v in item.items() if k != "_batch"} for item in evaluated]

    def undo_commits(
        self,
        session_id: str,
        *,
        since_ts: float | None = None,
        record_ids: list[str] | None = None,
        rollback_op_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.db_path.is_file():
            return {"reverted": [], "skipped": []}
        self._ensure_initialized()
        reverted_at = _now()

        with self.adb.write_tx(durability="normal", reason="undo_commits") as conn:
            batches = self._query_commit_batches(
                conn,
                session_id,
                since_ts=since_ts,
                record_ids=record_ids,
                include_op_id=rollback_op_id,
            )
            if not batches:
                return {"reverted": [], "skipped": []}

            evaluated = self._evaluate_undo_batches(conn, batches, rollback_op_id=rollback_op_id)
            for item in evaluated:
                if item.get("conflict_code") == "season_locked":
                    raise RecordError(item["conflict_reason"], code="season_locked", status=409)

            reverted: list[dict[str, Any]] = []
            skipped: list[dict[str, Any]] = []
            affected_season_ids: set[str] = set()
            affected_plot_ids: set[str] = set()

            for item in reversed(evaluated):
                public_item = {k: v for k, v in item.items() if k != "_batch"}
                if item["status"] == "already_reverted":
                    reverted.append({**public_item, "status": "reverted"})
                    continue
                if item["status"] != "ready":
                    skipped.append(public_item)
                    continue

                if item.get("season_id"):
                    affected_season_ids.add(item["season_id"])
                cid = item["commit_id"]
                muts = conn.execute(
                    "SELECT * FROM commit_mutations WHERE commit_id = ? ORDER BY seq DESC",
                    (cid,),
                ).fetchall()

                for m in muts:
                    tbl = m["table_name"]
                    eid = m["entity_id"]
                    op = m["op"]
                    before = json.loads(m["before_json"]) if m["before_json"] else None
                    after = json.loads(m["after_json"]) if m["after_json"] else None

                    if tbl == "agri_events":
                        ev_sid = (before or after or {}).get("season_id")
                        if ev_sid:
                            affected_season_ids.add(ev_sid)
                        if op == "insert":
                            conn.execute(
                                "UPDATE agri_events SET is_voided = 1, updated_at = ? WHERE event_id = ?",
                                (reverted_at, eid),
                            )
                            conn.execute("DELETE FROM event_parcels WHERE event_id = ?", (eid,))
                        elif before is not None:
                            conn.execute(
                                """
                                UPDATE agri_events
                                SET category = ?, event_date = ?, date_raw = ?, date_precision = ?, parcel_scope = ?,
                                    primary_label = ?, quantity_value = ?, quantity_unit = ?, quantity_basis = ?, quantity_raw = ?,
                                    covered_area_mu = ?, frozen_area_mu = ?, frozen_area_source = ?, frozen_area_policy = ?,
                                    payload_json = ?, field_meta_json = ?, related_event_id = ?,
                                    revision_no = ?, is_voided = ?, commit_id = ?, updated_at = ?
                                WHERE event_id = ?
                                """,
                                (
                                    before["category"], before["event_date"], before["date_raw"], before["date_precision"], before["parcel_scope"],
                                    before["primary_label"], before["quantity_value"], before["quantity_unit"], before["quantity_basis"], before["quantity_raw"],
                                    before["covered_area_mu"], before["frozen_area_mu"], before["frozen_area_source"], before["frozen_area_policy"],
                                    before["payload_json"], before["field_meta_json"], before["related_event_id"],
                                    int(before["revision_no"]), int(before["is_voided"]), before["commit_id"], reverted_at, eid,
                                ),
                            )
                            conn.execute("DELETE FROM event_parcels WHERE event_id = ?", (eid,))
                            for sp_id in before.get("_bound_season_parcel_ids") or []:
                                conn.execute(
                                    "INSERT INTO event_parcels(event_id, season_id, season_parcel_id) VALUES (?, ?, ?)",
                                    (eid, before["season_id"], sp_id),
                                )

                    elif tbl == "season_profiles":
                        if op == "insert":
                            conn.execute("DELETE FROM season_profiles WHERE season_id = ?", (eid,))
                        elif before is not None:
                            conn.execute(
                                """
                                UPDATE season_profiles
                                SET profile_json = ?, field_meta_json = ?, raw_inputs_json = ?,
                                    completeness = ?, version = ?, updated_at = ?
                                WHERE season_id = ?
                                """,
                                (
                                    before["profile_json"], before["field_meta_json"], before["raw_inputs_json"],
                                    before["completeness"], int(before["version"]), reverted_at, eid,
                                ),
                            )

                    elif tbl == "seasons":
                        affected_season_ids.add(eid)
                        if op == "insert":
                            rem_ev = conn.execute("SELECT COUNT(*) FROM agri_events WHERE season_id = ? AND is_voided = 0", (eid,)).fetchone()[0]
                            rem_pr = conn.execute("SELECT COUNT(*) FROM season_profiles WHERE season_id = ?", (eid,)).fetchone()[0]
                            if int(rem_ev) == 0 and int(rem_pr) == 0:
                                # Close any auto-initialized season_parcels before voiding season
                                conn.execute(
                                    "UPDATE season_parcels SET superseded_at = ? WHERE season_id = ? AND superseded_at IS NULL",
                                    (reverted_at, eid),
                                )
                                conn.execute("UPDATE seasons SET status = 'voided', updated_at = ? WHERE id = ?", (reverted_at, eid))
                        elif before is not None:
                            conn.execute(
                                """
                                UPDATE seasons
                                SET label = ?, crop_type = ?, wheat_type = ?, crop_year = ?,
                                    season_role = ?, cropping_system = ?, variety_name = ?, parent_season_id = ?,
                                    start_date = ?, end_date = ?,
                                    ledger_area_mu = ?, manual_override_mu = ?, manual_override_reason = ?,
                                    area_source = ?, area_basis_policy = ?,
                                    version = ?, updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    before["label"], before["crop_type"], before["wheat_type"], before["crop_year"],
                                    before["season_role"], before["cropping_system"], before["variety_name"], before["parent_season_id"],
                                    before.get("start_date"), before.get("end_date"),
                                    before["ledger_area_mu"], before.get("manual_override_mu"), before.get("manual_override_reason"),
                                    before["area_source"], before["area_basis_policy"],
                                    int(before["version"]), reverted_at, eid,
                                ),
                            )

                    elif tbl == "plots":
                        if op == "insert":
                            rem_s = conn.execute("SELECT COUNT(*) FROM seasons WHERE plot_id = ? AND status != 'voided'", (eid,)).fetchone()[0]
                            rem_p = conn.execute("SELECT COUNT(*) FROM parcels WHERE plot_id = ? AND lifecycle_status = 'active'", (eid,)).fetchone()[0]
                            if int(rem_s) == 0 and int(rem_p) == 0:
                                conn.execute("UPDATE plots SET status = 'voided', updated_at = ? WHERE id = ?", (reverted_at, eid))
                        elif before is not None:
                            conn.execute(
                                "UPDATE plots SET name = ?, default_ledger_area_mu = ?, status = ?, updated_at = ? WHERE id = ?",
                                (before["name"], before["default_ledger_area_mu"], before["status"], reverted_at, eid),
                            )

                    elif tbl == "unassigned_events":
                        if op == "insert":
                            conn.execute("UPDATE unassigned_events SET is_voided = 1 WHERE pending_id = ?", (eid,))
                        elif before is not None:
                            conn.execute(
                                """
                                UPDATE unassigned_events
                                SET payload_json = ?, sources_json = ?, raw_inputs_json = ?,
                                    is_voided = ?, resolved_commit_id = ?
                                WHERE pending_id = ?
                                """,
                                (
                                    before["payload_json"], before["sources_json"], before["raw_inputs_json"],
                                    int(before["is_voided"]), before["resolved_commit_id"], eid,
                                ),
                            )

                    elif tbl == "season_parcels":
                        sp_sid = (before or after or {}).get("season_id")
                        if sp_sid:
                            affected_season_ids.add(sp_sid)
                        if op == "insert":
                            conn.execute(
                                "UPDATE season_parcels SET superseded_at = ? WHERE season_parcel_id = ? AND superseded_at IS NULL",
                                (reverted_at, eid),
                            )
                        elif op == "supersede_binding" and before is not None:
                            # Obey T2 append-only rule: append a new binding restoring prior version & role!
                            self.spatial._upsert_season_binding(
                                conn, cid, before["season_id"], before["plot_id"], before["parcel_uid"],
                                before["parcel_version_id"], before["membership_role"], float(before["snapshot_area_mu"]), reverted_at,
                            )

                    elif tbl == "parcels":
                        p_pid = (before or after or {}).get("plot_id") or item.get("plot_id")
                        if p_pid:
                            affected_plot_ids.add(p_pid)
                        if op == "insert":
                            conn.execute(
                                "UPDATE parcels SET lifecycle_status = 'retired', revision_no = revision_no + 1, updated_at = ? WHERE parcel_uid = ?",
                                (reverted_at, eid),
                            )
                        elif before is not None:
                            # If current_version_id changed, append a revert version so parcel_versions stays append-only (T2)
                            cur_p = conn.execute("SELECT * FROM parcels WHERE parcel_uid = ?", (eid,)).fetchone()
                            target_vid = before["current_version_id"]
                            if cur_p and cur_p["current_version_id"] != target_vid:
                                old_v = conn.execute("SELECT * FROM parcel_versions WHERE version_id = ?", (target_vid,)).fetchone()
                                cur_v = conn.execute("SELECT * FROM parcel_versions WHERE version_id = ?", (cur_p["current_version_id"],)).fetchone()
                                if old_v and cur_v:
                                    conn.execute("UPDATE parcel_versions SET valid_to = ? WHERE version_id = ? AND valid_to IS NULL", (reverted_at, cur_v["version_id"]))
                                    rev_vid = f"pver_{uuid.uuid4().hex}"
                                    conn.execute(
                                        """
                                        INSERT INTO parcel_versions(
                                            version_id, parcel_uid, version_no, geom_wkb, geom_sha256,
                                            min_x, max_x, min_y, max_y, geom_area_m2, vertex_count,
                                            coord_source_grade, qa_flag, drift_from_base_m,
                                            valid_from, valid_to, change_source, change_reason, batch_id
                                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'revert_to_survey', 'rollback', ?)
                                        """,
                                        (
                                            rev_vid, eid, int(cur_v["version_no"]) + 1, bytes(old_v["geom_wkb"]), old_v["geom_sha256"],
                                            old_v["min_x"], old_v["max_x"], old_v["min_y"], old_v["max_y"], old_v["geom_area_m2"], old_v["vertex_count"],
                                            old_v["coord_source_grade"], old_v["qa_flag"], old_v["drift_from_base_m"],
                                            reverted_at, cur_v["batch_id"],
                                        ),
                                    )
                                    target_vid = rev_vid
                            conn.execute(
                                """
                                UPDATE parcels
                                SET name = ?, current_version_id = ?, base_survey_version_id = ?,
                                    default_role = ?, lifecycle_status = ?, revision_no = revision_no + 1, updated_at = ?
                                WHERE parcel_uid = ?
                                """,
                                (
                                    before["name"], target_vid, before["base_survey_version_id"],
                                    before["default_role"], before["lifecycle_status"], reverted_at, eid,
                                ),
                            )

                conn.execute(
                    "UPDATE commit_batches SET reverted_at = ?, reverted_by_op_id = ? WHERE commit_id = ?",
                    (reverted_at, rollback_op_id, cid),
                )
                conn.execute(
                    "UPDATE spatial_sync_batches SET status = 'reverted' WHERE commit_id = ?",
                    (cid,),
                )
                reverted.append({**public_item, "status": "reverted"})

            open_sync_sids: set[str] = set()
            if affected_season_ids:
                s_list = sorted(affected_season_ids)
                for start in range(0, len(s_list), 500):
                    chunk = s_list[start : start + 500]
                    ph = ",".join("?" for _ in chunk)
                    open_sync_sids.update(
                        r[0] for r in conn.execute(f"SELECT id FROM seasons WHERE id IN ({ph}) AND status = 'open'", chunk).fetchall()
                    )
            if affected_plot_ids:
                p_list = sorted(affected_plot_ids)
                for start in range(0, len(p_list), 500):
                    chunk = p_list[start : start + 500]
                    ph = ",".join("?" for _ in chunk)
                    open_sync_sids.update(
                        r[0] for r in conn.execute(f"SELECT id FROM seasons WHERE plot_id IN ({ph}) AND status = 'open'", chunk).fetchall()
                    )

        for sync_sid in sorted(open_sync_sids):
            env_sync.schedule(self.adb, sync_sid)

        reverted.reverse()
        skipped.reverse()
        return {"reverted": reverted, "skipped": skipped}

    def undo_commit_by_id(self, commit_id: str) -> dict[str, Any]:
        """Undo a single committed agri/parcel batch by commit_id without physical deletion."""
        clean_id = str(commit_id or "").strip()
        if not clean_id:
            raise RecordError("缺少有效的提交编号 commit_id", code="invalid_payload", status=400)
        if not self.db_path.is_file():
            raise RecordError("农事数据库尚未初始化", code="not_found", status=404)
        self._ensure_initialized()
        with self.adb.read_tx() as conn:
            row = conn.execute(
                "SELECT commit_id, session_id, kind, plot_id, season_id, summary, reverted_at FROM commit_batches WHERE commit_id = ?",
                (clean_id,),
            ).fetchone()
        if row is None:
            raise RecordError("未找到对应的操作提交记录", code="not_found", status=404)
        if row["reverted_at"]:
            return {
                "status": "already_reverted",
                "commit_id": clean_id,
                "plot_id": row["plot_id"],
                "summary": row["summary"],
                "reverted": [],
            }
        sid = row["session_id"] or "web_workbench"
        result = self.undo_commits(sid, record_ids=[clean_id])
        if result["skipped"]:
            first = result["skipped"][0]
            raise RecordError(
                first.get("conflict_reason") or "该操作之后存在后续修改，无法直接撤回",
                code=first.get("conflict_code") or "undo_conflict",
                status=409,
            )
        return {
            "status": "undone",
            "commit_id": clean_id,
            "plot_id": row["plot_id"],
            "summary": row["summary"],
            "reverted": result["reverted"],
        }
