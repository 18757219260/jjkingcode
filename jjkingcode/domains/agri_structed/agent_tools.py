"""Controlled agronomy & spatial parcel Agent tools for agri_structed v7."""
from __future__ import annotations

import copy
import hmac
import re
import json
import os
from pathlib import Path
from typing import Any

from . import env_sync
from .db import AgriStorageError
from .drafts import DraftStore, expired
from .evidence import LOCATORS, bind_evidence
from .interchange import export_parcels_package
from .storage import SQLiteStore, encode, record_payload
from .validation import SECTIONS, RecordError, field_value


_attachment_sources = None
_attachment_guard = None
_vector_tile_extractor = None

_PREVIEW_GUIDE = (
    '参数 {"data":{"record":{},"events":[{"category":"cost","cost_category":"机收","unit_price":{"value":90,"unit":"元/亩"}}]}}。'
    '续录只发增量；先 AgriRead(action="pending", fields=["id","events"]) 取 event_id。更正示例 '
    '{"data":{"events":[{"category":"cost","intent":"correct","target_event_id":"实际ID","unit_price":{"value":85,"unit":"元/亩"}}]}}。'
)
_PAYLOAD_KEYS = {
    "data", "context", "plot_id", "season_id", "record_id", "field_meta",
    "attachment_ids", "raw_inputs", "start_new", "retarget", "expected_digest", "assignment_hint",
}
_PAYLOAD_PROPERTIES = {
    "data": {
        "type": "object",
        "description": "record 放档案，events 仅放本轮变化；业务字段与 category 同级。",
        "properties": {
            "record": {"type": "object"},
            "events": {"type": "array", "items": {
                "type": "object", "required": ["category"],
                "properties": {
                    "category": {"type": "string", "enum": list(SECTIONS)},
                    "intent": {"type": "string", "enum": ["add", "supplement", "correct"]},
                    "target_event_id": {"type": "string", "description": "补充、更正时取自 pending 或已保存事件"},
                    "parcel_scope": {"type": "string", "enum": ["unknown", "whole_season", "selected_parcels", "partial_area"],
                                     "description": "默认 unknown。地块面积不是作业范围。模型输出 whole_season 仅作建议，须用户在草稿卡显式确认后才按整季面积折算。"},
                },
            }},
        },
    },
    "context": {"type": "object"},
    "plot_id": {"type": "string"},
    "season_id": {"type": "string"},
    "record_id": {"type": "string", "description": "Existing record to read as context or promote from unassigned storage."},
    "start_new": {"type": "boolean", "description": "明确放弃当前未保存草稿并新建草稿。"},
    "retarget": {"type": "boolean", "description": "明确将当前未保存草稿增量迁移到新的目标地块/作季（适用于口误改归属）。"},
    "expected_digest": {"type": "string", "description": "可选：续录时校验当前待核对草稿版本摘要。"},
    "field_meta": {"type": "object"},
    "attachment_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
    "raw_inputs": {"type": "array", "items": {"type": "string"}},
    "assignment_hint": {
        "type": "object",
        "description": "One-shot semantic assignment hint based on AgriRead(action=context).",
        "properties": {
            "recommended_action": {"type": "string", "enum": ["use_existing", "create_new", "unassigned"]},
            "candidate_plot_ids": {"type": "array", "items": {"type": "string"}},
            "reason": {"type": "string"},
        },
    },
}


def _session_id(config: dict[str, Any]) -> str:
    sid = config.get("_session_id")
    if config.get("_command_surface") != "web" or not isinstance(sid, str) or not sid:
        raise RecordError("缺少服务端会话上下文。", code="invalid_identity", status=403)
    return sid


def _check_keys(params: Any, allowed: set[str]) -> None:
    if not isinstance(params, dict) or set(params) - allowed:
        raise RecordError("工具参数包含未知字段。", code="invalid_payload")


def _resolve_safe_read_path(raw_path: str, config: dict[str, Any]) -> Path:
    from jjkingcode.tools.security import check_path_access, is_inside_protected_agri_dir
    resolved, err = check_path_access(raw_path, config, write=False)
    if err or resolved is None:
        raise RecordError(err or "文件路径不可访问", code="path_denied", status=403)
    if is_inside_protected_agri_dir(resolved, allow_attachments_read=True):
        raise RecordError("禁止将农事生产数据库目录文件作为空间输入源", code="path_denied", status=403)
    return resolved


def _resolve_safe_export_dir(raw_dir: str | None, config: dict[str, Any]) -> Path:
    from jjkingcode.tools.security import check_path_access, is_inside_protected_agri_dir
    base_cwd = config.get("_worktree_cwd") or config.get("allowed_root") or os.getcwd()
    target = raw_dir.strip() if isinstance(raw_dir, str) and raw_dir.strip() else str(Path(base_cwd) / "outputs" / "spatial_exports")
    resolved, err = check_path_access(target, config, write=True)
    if err or resolved is None:
        raise RecordError(err or "导出目录不可写", code="path_denied", status=403)
    if is_inside_protected_agri_dir(resolved, allow_attachments_read=False):
        raise RecordError("禁止向农事生产库目录导出文件", code="path_denied", status=403)
    return resolved


def _extract_from_tile(tile_id: str, filter_obj: dict[str, Any] | None) -> list[dict[str, Any]]:
    filter_field = None
    filter_value = None
    fids = None
    if isinstance(filter_obj, dict):
        filter_field = filter_obj.get("field") or filter_obj.get("filter_field")
        raw_val = filter_obj.get("value") if "value" in filter_obj else filter_obj.get("filter_value")
        filter_value = str(raw_val) if raw_val is not None else None
        if isinstance(filter_obj.get("fids"), list):
            fids = [int(x) for x in filter_obj["fids"]]
    if callable(_vector_tile_extractor):
        return _vector_tile_extractor(tile_id, filter_field=filter_field, filter_value=filter_value, fids=fids)
    from jjkingcode.common.media import MediaError
    from jjkingcode.web.vector_tiles import VectorTileService
    try:
        svc = VectorTileService()
        return svc.extract_raw_features(tile_id, filter_field=filter_field, filter_value=filter_value, fids=fids)
    except MediaError as exc:
        raise RecordError(exc.message, code=exc.code, status=exc.status, details=exc.details) from exc


def summarize_spatial_plan(plan: dict[str, Any], *, include_geometries: bool = True) -> dict[str, Any]:
    """Strip bulky base64 WKB payloads from spatial plans before returning to Web/Agent."""
    ops = plan.get("operations") or []
    preview_limit = 30 if include_geometries else 5
    agent_omit = {"geojson", "properties", "geom_sha256", "bbox", "source_dataset"}
    ops_preview = []
    for op in ops[:preview_limit]:
        skip_keys = {"geom_wkb_b64", "children", "child"} | (set() if include_geometries else agent_omit)
        slim = {k: v for k, v in op.items() if k not in skip_keys}
        if "children" in op:
            slim["children"] = [
                {ck: cv for ck, cv in ch.items() if ck not in ({"geom_wkb_b64"} | (set() if include_geometries else agent_omit))}
                for ch in op["children"]
            ]
        if "child" in op and isinstance(op["child"], dict):
            slim["child"] = {
                ck: cv for ck, cv in op["child"].items()
                if ck not in ({"geom_wkb_b64"} | (set() if include_geometries else agent_omit))
            }
        ops_preview.append(slim)
    summary = {k: v for k, v in plan.items() if k not in ("operations",)}
    summary["operations_count"] = len(ops)
    summary["operations_preview"] = ops_preview
    if not include_geometries:
        summary = _slim_overlaps_for_agent(summary)
    return summary


def _slim_overlaps_for_agent(doc: dict[str, Any]) -> dict[str, Any]:
    """Keep overlap metrics and centroids for LLM reasoning while omitting raw intersection coordinate arrays."""
    out = copy.deepcopy(doc)

    def _strip_ov(ov: Any) -> Any:
        if not isinstance(ov, dict) or not isinstance(ov.get("pairs"), list):
            return ov
        return {
            **ov,
            "pairs": [{k: v for k, v in p.items() if k != "overlap_geojson"} for p in ov["pairs"][:20]],
        }

    if "overlaps" in out:
        out["overlaps"] = _strip_ov(out["overlaps"])
    if "confirmed_overlaps" in out:
        out["confirmed_overlaps"] = _strip_ov(out["confirmed_overlaps"])
    if isinstance(out.get("overlap_highlights"), list):
        out["overlap_highlights"] = [
            {k: v for k, v in p.items() if k != "overlap_geojson"}
            for p in out["overlap_highlights"][:20]
        ]
    if isinstance(out.get("diff_summary"), dict):
        ds = dict(out["diff_summary"])
        if "batch_overlaps" in ds:
            ds["batch_overlaps"] = _strip_ov(ds["batch_overlaps"])
        if "confirmed_overlaps" in ds:
            ds["confirmed_overlaps"] = _strip_ov(ds["confirmed_overlaps"])
        out["diff_summary"] = ds
    if isinstance(out.get("warnings"), list) and len(out["warnings"]) > 20:
        out["warnings_total"] = len(out["warnings"])
        out["warnings"] = out["warnings"][:20]
    return out


def commit_spatial_plan(
    sid: str | None,
    plan_id: str,
    *,
    expected_digest: str,
    acknowledge_warnings: bool = False,
    plot_id: str | None = None,
) -> dict[str, Any]:
    """Shared idempotent commit gate for both ParcelCommit tool and Web /parcels/commit route."""
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise RecordError("请提供空间预演 plan_id", code="missing_plan_id", status=400)
    if not isinstance(expected_digest, str) or not expected_digest.strip():
        raise RecordError("请提供空间预演 expected_digest", code="missing_plan_digest", status=400)

    store = SQLiteStore()
    clean_pid = plan_id.strip()
    clean_digest = expected_digest.strip()

    # 1. Check main DB commit_batches first so crash-recovery replay works even after draft consumption/expiry
    with store.adb.read_tx() as rconn:
        if rconn is not None:
            existing = rconn.execute("SELECT * FROM commit_batches WHERE plan_id = ?", (clean_pid,)).fetchone()
            if existing is not None:
                if plot_id and existing["plot_id"] and existing["plot_id"] != plot_id:
                    raise RecordError("空间计划不属于目标农场", code="plot_mismatch", status=409)
                if existing["plan_digest"] != clean_digest:
                    raise RecordError("相同 plan_id 的摘要不一致，拒绝重复提交", code="plan_digest_mismatch", status=409)
                if existing["reverted_at"] is not None:
                    raise RecordError("该空间计划已被回滚，禁止自动重放，请重新发起预演", code="plan_already_reverted", status=409)
                return {**json.loads(existing["receipt_json"]), "idempotent_replay": True}

    drafts = DraftStore(store)
    plan = drafts.get_spatial_plan(clean_pid, sid=sid)
    if plan is None:
        raise RecordError("空间预演计划不存在或不属于当前会话，请重新预演", code="plan_not_found", status=404)
    if plot_id and plan.get("plot_id") != plot_id:
        raise RecordError("空间预演计划与目标农场不匹配", code="plot_mismatch", status=409)
    if not hmac.compare_digest(str(plan.get("digest") or ""), clean_digest):
        raise RecordError("空间预演摘要不匹配或已过期，请核对最新预演结果", code="plan_digest_mismatch", status=409)
    if expired(plan):
        raise RecordError("空间预演计划已过期，请重新执行预演", code="plan_expired", status=409)

    receipt = store.spatial.commit_plan(
        plan,
        expected_digest=clean_digest,
        acknowledge_warnings=acknowledge_warnings,
        confirmation_token=f"{sid or 'web'}:{clean_pid}:{clean_digest}",
    )
    drafts.mark_spatial_plan_consumed(clean_pid)
    return receipt


def _pending(sid, *, current=None):
    preview = current if current is not None else DraftStore().current(sid)
    if preview is None or expired(preview) or SQLiteStore().saved_draft_receipt(sid, preview["id"]):
        return None
    return preview


def _receipt(row):
    return {
        "status": "saved",
        "record_id": row["id"],
        "plot_id": row.get("plot_id"),
        "season_id": row.get("season_id"),
        "save_mode": row["record"]["metadata"]["assignment_state"],
    }


def _format_draft_review(store: SQLiteStore, preview: dict[str, Any], *, rebased: bool = False) -> dict[str, Any]:
    """Build the web draft card response directly from a concrete v2 preview object."""
    live_ctx = store.context()
    live_season_info, confirmed_parcels = store.season_draft_display(preview.get("season_id"))
    profile_patch = preview.get("profile_patch") or {}
    ctx = preview.get("context") or {}

    basic_info = dict(profile_patch.get("basic_info") or {})
    if preview.get("plot_id"):
        basic_info.setdefault("plot_id", preview["plot_id"])
    if ctx.get("plot_name"):
        basic_info.setdefault("plot_name", ctx["plot_name"])
    if ctx.get("area_mu") is not None and "area_mu" not in basic_info:
        basic_info["area_mu"] = ctx["area_mu"]

    # Overlay this draft's explicit season_info patch onto latest DB season_info for accurate form display
    season_info = dict(live_season_info)
    for k, v in (profile_patch.get("season_info") or {}).items():
        if v is None:
            season_info.pop(k, None)
        else:
            season_info[k] = v
    if ctx.get("season_label") and "season_label" not in season_info:
        season_info["season_label"] = ctx["season_label"]
    if ctx.get("crop_type") and "crop_type" not in (profile_patch.get("season_info") or {}) and "crop_type" not in season_info:
        season_info["crop_type"] = ctx["crop_type"]
    if ctx.get("wheat_type") and "wheat_type" not in (profile_patch.get("season_info") or {}) and "wheat_type" not in season_info:
        season_info["wheat_type"] = ctx["wheat_type"]

    sowing_patch = profile_patch.get("sowing_info") or {}
    sowing_info = {k: v for k, v in sowing_patch.items() if v is not None} if isinstance(sowing_patch, dict) else {}

    return {
        "preview_id": preview["id"],
        "status": "expired" if expired(preview) else "preview",
        "save_mode": preview.get("save_mode"),
        "plot_id": preview.get("plot_id"),
        "season_id": preview.get("season_id"),
        "base_version": preview.get("base_version", 0),
        "rebased": rebased,
        "context": ctx,
        "basic_info": basic_info,
        "season_info": season_info,
        "sowing_info": sowing_info,
        "sowing_meta": {key: value for key, value in preview["field_meta"].items() if key.startswith("sowing_info.")},
        "profile_patch": profile_patch,
        "events": preview.get("events") or [],
        "inherited_event_ids": preview.get("inherited_event_ids", []),
        "suggested_scopes": preview.get("suggested_scopes") or {},
        "confirmed_parcels": confirmed_parcels,
        "notices": preview.get("notices", []),
        "assignment_hint": preview.get("assignment_hint"),
        "missing_fields": preview.get("missing_fields") or [],
        "existing_plots": live_ctx.get("plots", []),
        "existing_seasons": live_ctx.get("seasons", []),
        **{key: preview[key] for key in ("expires_at", "digest", "markdown", "warnings",
                                         "possible_duplicates", "field_evidence", "calculated")},
    }


def draft_review(sid):
    """Read a durable review or its O(1) receipt; never expose a continuation token."""
    store = SQLiteStore()
    preview = DraftStore(store).current(sid)
    if preview is None:
        return None
    saved = store.saved_draft_receipt(sid, preview["id"], preview["digest"])
    if saved:
        return {"preview_id": preview["id"], **saved}
    return _format_draft_review(store, preview, rebased=False)


def patch_draft(sid, preview_id, patch):
    """Apply editable form updates to the current session review draft and return that exact version."""
    if not isinstance(preview_id, str) or not preview_id:
        raise RecordError("请提供预览编号", code="preview_not_found", status=404)
    store = SQLiteStore()
    drafts = DraftStore(store)
    with drafts.locked(sid) as (db, preview):
        if store.saved_draft_receipt(sid, preview_id):
            raise RecordError("该农事草稿已保存入库，无法修改", code="already_saved", status=409)
        if preview is None or preview["id"] != preview_id:
            raise RecordError("待核对草稿不存在或已变更", code="preview_not_found", status=404)
        updated, rebased = store.patch_preview(sid, preview, patch)
        encoded = encode(updated)
        if len(encoded.encode()) > 512 * 1024:
            raise RecordError("农事草稿过大，请拆分记录", code="input_too_large", status=413)
        db.execute(
            """INSERT INTO review_drafts(session_id,expires_at,body) VALUES(?,?,?)
            ON CONFLICT(session_id) DO UPDATE SET expires_at=excluded.expires_at,body=excluded.body""",
            (sid, updated["expires_at"], encoded),
        )
    # Never re-read DraftStore.current(sid) after releasing lock; return exact version written above!
    return _format_draft_review(store, updated, rebased=rebased)


def discard_draft(sid, preview_id, *, expected_digest: str):
    """Discard an uncommitted session draft cleanly with CAS digest check."""
    if not isinstance(preview_id, str) or not preview_id:
        raise RecordError("请提供预览编号", code="preview_not_found", status=404)
    return DraftStore().discard(sid, preview_id, expected_digest=expected_digest)


def confirm_draft(sid, identifier, *, digest: str, acknowledge_warnings=False,
                  allow_duplicate=False):
    """Save the exact version confirmed in the web draft card."""
    if not isinstance(identifier, str) or not identifier:
        raise RecordError("请提供预览编号", code="preview_not_found", status=404)
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise RecordError("请确认所显示草稿的精确版本", code="invalid_payload")
    store = SQLiteStore()
    with DraftStore(store).locked(sid) as (_, preview):
        saved = store.saved_draft_receipt(sid, identifier, digest)
        if saved:
            return saved
        if preview is None:
            raise RecordError("预览不存在", code="preview_not_found", status=404)
        if preview["id"] != identifier or not hmac.compare_digest(preview["digest"], digest):
            raise RecordError("已有更新的预览，请核对最新版本", code="preview_changed", status=409)
        if preview["attachment_versions"] and _attachment_guard is None:
            raise RecordError("附件校验尚未就绪，未保存草稿", code="attachment_not_ready", status=503)
        return _receipt(store.commit(sid, preview, confirmed=True,
            acknowledge_warnings=acknowledge_warnings,
            allow_duplicate=allow_duplicate, attachment_guard=_attachment_guard))


def _build_snapshot(params, config):
    _check_keys(params, _PAYLOAD_KEYS)
    sid = _session_id(config)
    if not isinstance(params.get("start_new", False), bool):
        raise RecordError("start_new 必须为布尔值")
    if not isinstance(params.get("retarget", False), bool):
        raise RecordError("retarget 必须为布尔值")
    start_new = bool(params.get("start_new", False))
    retarget = bool(params.get("retarget", False))
    if start_new and retarget:
        raise RecordError("start_new 与 retarget 不能同时为 true", code="invalid_payload")

    data = record_payload(copy.deepcopy(params.get("data")))
    if "field_meta" in params:
        data["field_meta"] = params["field_meta"]
    requested_context = copy.deepcopy(params.get("context") or {})
    if not isinstance(requested_context, dict):
        raise RecordError("地块作季上下文必须是对象")
    for key, group in (("plot_name", "basic_info"), ("area_mu", "basic_info"),
                       ("crop_type", "season_info"), ("wheat_type", "season_info"), ("season_label", "season_info")):
        value = data["record"].get(group, {}).get(key)
        if value is not None:
            requested_context.setdefault(key, value)

    current = DraftStore().current(sid)
    previous_id = current["id"] if current is not None else None
    previous_digest = str(current.get("digest") or "") if current is not None else None
    previous = _pending(sid, current=current) if current is not None else None

    if "expected_digest" in params:
        exp = params["expected_digest"]
        if not isinstance(exp, str) or not previous_digest or not hmac.compare_digest(previous_digest, exp):
            raise RecordError("草稿已被修改，请先读取最新待核对草稿", code="preview_changed", status=409)

    # P0-1: Separate attribute updates (area_mu, crop_type, wheat_type, variety_name) from target switches!
    # Attribute updates ALWAYS inherit `previous`. Target switches require explicit `retarget=True` or `start_new=True`.
    target_changed = False
    if start_new:
        previous = None
    elif previous is not None:
        prev_ctx = previous.get("context") or {}
        req_plot_id = params.get("plot_id") or data["record"].get("basic_info", {}).get("plot_id")
        req_season_id = params.get("season_id") or data["record"].get("season_info", {}).get("season_id")
        req_record_id = params.get("record_id")
        if req_record_id and req_record_id not in {previous.get("season_id"), previous.get("pending_record_id")}:
            target_changed = True
        if req_plot_id and previous.get("plot_id") and req_plot_id != previous["plot_id"]:
            target_changed = True
        if req_season_id and previous.get("season_id") and req_season_id != previous["season_id"]:
            target_changed = True
        if (
            requested_context.get("plot_name")
            and prev_ctx.get("plot_name")
            and requested_context["plot_name"] != prev_ctx["plot_name"]
        ):
            target_changed = True
        if (
            requested_context.get("season_label")
            and prev_ctx.get("season_label")
            and requested_context["season_label"] != prev_ctx["season_label"]
        ):
            target_changed = True

        if target_changed and not retarget:
            raise RecordError(
                "当前会话已有未保存的农事草稿，禁止隐式切换目标地块或作季以免丢失上轮事件；"
                "请先确认或放弃旧草稿，或明确传 retarget=true 仅迁移未保存增量，或传 start_new=true 放弃旧草稿新建。",
                code="draft_target_mismatch",
                status=409,
                details={
                    "existing_preview_id": previous["id"],
                    "existing_context": prev_ctx,
                    "existing_event_count": len(previous.get("events") or []),
                },
            )

    if previous and retarget:
        prev_non_target_ctx = {
            k: v for k, v in (previous.get("context") or {}).items()
            if k not in {"plot_name", "season_label"}
        }
        context = {**prev_non_target_ctx, **requested_context}
        # Only fall back to previous plot_id/season_id if new request did not specify new plot/season identity
        eff_plot_id = params.get("plot_id") if (params.get("plot_id") or requested_context.get("plot_name")) else previous.get("plot_id")
        eff_season_id = params.get("season_id") if (
            params.get("season_id") or requested_context.get("season_label") or params.get("plot_id") or requested_context.get("plot_name")
        ) else previous.get("season_id")
    else:
        context = {**(previous["context"] if previous else {}), **requested_context}
        eff_plot_id = params.get("plot_id") or (previous.get("plot_id") if previous else None)
        eff_season_id = params.get("season_id") or (previous.get("season_id") if previous else None)

    inherited_sources = [source for source in previous["sources"] if not source.get("field")] if previous else []
    inherited_inputs = previous["raw_inputs"] if previous else []
    inputs = params.get("raw_inputs", data.get("raw_inputs", []))
    if not isinstance(inputs, list) or any(not isinstance(value, str) for value in inputs):
        raise RecordError("raw_inputs 必须为文本数组")
    supplied_sources = [*data.get("sources", []), *data["record"].get("metadata", {}).get("sources", [])]
    if any(not isinstance(source, dict) or source.get("attachment_id") or "attachment_version" in source
           or source.get("kind") in {"attachment", "transcript", "image"} for source in supplied_sources):
        raise RecordError("附件来源由服务端核对；请通过 attachment_ids 引用附件")
    ids = params.get("attachment_ids", [])
    if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids):
        raise RecordError("附件编号必须为文本数组")
    turn_ids = config.get("_attachment_ids", [])
    ids = list(dict.fromkeys([*turn_ids, *ids, *[source["attachment_id"] for source in inherited_sources if source.get("attachment_id")]]))
    if len(ids) > 5:
        raise RecordError("单次最多引用5个附件")
    sources = [*inherited_sources, *supplied_sources]
    verified, versions, attachment_inputs = [], {}, []
    if ids:
        if _attachment_sources is None:
            raise RecordError("附件功能尚未就绪", code="attachment_not_ready", status=503)
        verified, attachment_inputs, versions = _attachment_sources(sid, ids)
        if config.get("_attachment_sources") and [source for source in verified if source.get("attachment_id") in turn_ids] != config["_attachment_sources"]:
            raise RecordError("本轮附件文字已变化，请停止本轮预览并核对最新转写，勿重复提交或搜索其他文件", code="attachment_changed", status=409)
        if previous and any(versions.get(aid) != version for aid, version in previous["attachment_versions"].items()):
            raise RecordError("前轮附件校对版本已变化；请引用新版并重新生成草稿。", code="attachment_changed", status=409)
        sources.extend(verified)
    data["raw_inputs"] = list(dict.fromkeys([*inherited_inputs, *inputs, *attachment_inputs]))
    data["sources"] = list({encode({key: value for key, value in source.items() if key != "id"}): source for source in sources}.values())
    data["record"].setdefault("metadata", {}).pop("sources", None)
    if len(encode(data)) > 128 * 1024:
        raise RecordError("预览输入过大，请拆分记录", code="input_too_large", status=413)
    preview = SQLiteStore().preview(
        sid, data, context=context,
        plot_id=eff_plot_id,
        season_id=eff_season_id,
        record_id=params.get("record_id"), base_preview=previous,
        assignment_hint=params.get("assignment_hint", previous.get("assignment_hint") if previous else None),
        scope_sources=[*inputs, *attachment_inputs],
        from_agent=True,
        retarget=retarget,
    )
    return sid, bind_evidence(preview, verified, versions), previous_id, previous_digest, previous is not None


def _prepare(params, config):
    sid, preview, previous_id, previous_digest, inherited = _build_snapshot(params, config)
    DraftStore().replace(
        sid, preview,
        previous_id=previous_id,
        previous_digest=previous_digest,
        inherited=inherited,
    )
    result = {"preview_id": preview["id"], **{key: preview[key] for key in (
        "status", "can_save", "save_mode", "markdown", "questions", "missing_fields", "warnings",
        "notices", "unknown_fields", "possible_duplicates", "base_version", "calculated")}}
    if preview.get("suggested_scopes"):
        result["suggested_scopes"] = preview["suggested_scopes"]
    if preview.get("assignment_hint") is not None:
        result["assignment_hint"] = preview["assignment_hint"]
    return result


_READ_KEYS = {
    "action", "record_id", "plot_id", "season_id", "parcel_uid",
    "fields", "role_filter", "include_retired", "include_geometry",
    "include_exact_union", "include_daily", "gdd_base_c", "limit", "offset",
}


def _read(params, config):
    _check_keys(params, _READ_KEYS)
    sid = _session_id(config)
    store = SQLiteStore()
    action = params.get("action", "records")
    fields = params.get("fields")
    if "fields" in params and (action not in ("record", "pending") or not isinstance(fields, list) or not 1 <= len(fields) <= 16
                               or any(not isinstance(path, str) for path in fields)):
        raise RecordError("fields仅用于单条记录或待确认草稿读取，须为1至16个字段路径的数组")
    if action == "context":
        return store.context()
    if action == "parcels":
        return store.spatial.query_parcels(
            plot_id=params.get("plot_id"),
            season_id=params.get("season_id"),
            role_filter=params.get("role_filter"),
            include_retired=bool(params.get("include_retired", False)),
            include_geometry=bool(params.get("include_geometry", False)),
            limit=int(params.get("limit", 100)),
            offset=int(params.get("offset", 0)),
        )
    if action == "parcel_history":
        p_uid = params.get("parcel_uid")
        if not isinstance(p_uid, str) or not p_uid.strip():
            raise RecordError("查询田块版本与血缘历史须提供 parcel_uid", code="invalid_payload")
        return store.spatial.get_parcel_history(p_uid.strip())
    if action == "season_reconciliation":
        s_id = params.get("season_id")
        if not isinstance(s_id, str) or not s_id.strip():
            raise RecordError("查询作季四口径面积对账须提供 season_id", code="invalid_payload")
        return store.spatial.get_season_reconciliation(
            s_id.strip(),
            include_exact_union=bool(params.get("include_exact_union", False)),
        )
    if action in {"season_weather", "season_soil", "season_environment"}:
        s_id = params.get("season_id")
        if not isinstance(s_id, str) or not s_id.strip():
            raise RecordError("查询作季气象或土壤参考须提供 season_id", code="invalid_payload")
        include_daily = bool(params.get("include_daily", False))
        raw_base = params.get("gdd_base_c", 10.0)
        if isinstance(raw_base, bool):
            raise RecordError("gdd_base_c 必须是数字", code="invalid_payload")
        gdd_base_c = float(raw_base)
        with store.adb.read_tx() as conn:
            env = env_sync.get_season_environment(
                conn,
                s_id.strip(),
                include_daily=include_daily and action != "season_soil",
                gdd_base_c=gdd_base_c,
            )
        if action == "season_weather":
            return {"season_id": env["season_id"], "season_label": env["season_label"], **env["weather"]}
        if action == "season_soil":
            return {"season_id": env["season_id"], "season_label": env["season_label"], **env["soil"]}
        return env
    if action == "plot_geometry":
        plot_id = params.get("plot_id")
        if not isinstance(plot_id, str) or not plot_id.strip():
            raise RecordError("查询地块边界须提供有效的 plot_id", code="invalid_payload")
        return store.spatial.get_parcels_feature_collection(
            plot_id=plot_id.strip(),
            season_id=params.get("season_id"),
        )
    if action in {"records", "unassigned"}:
        rows = store.list_records(params.get("plot_id"), params.get("season_id"))
        return {"records": [row for row in rows if action != "unassigned" or row["record"]["metadata"]["assignment_state"] == "unassigned"]}
    if action == "record":
        record = store.get_record(params.get("record_id", ""))
        if fields is None:
            return record
        holder = {"result": record}
        return {path: field_value(holder, f"result.{path}") for path in fields}
    if action == "sources":
        return {"sources": [source for source in config.get("_attachment_sources", []) if not any(source.get(key) is not None for key in LOCATORS)]}
    if action == "pending":
        pending = _pending(sid)
        if pending is not None and fields is not None:
            pending = {path: field_value(pending, path) for path in fields}
        return {"preview": pending}
    raise RecordError("不支持的农事查询类型")


_MANAGE_KEYS = {
    "action", "plot_id", "name", "area_mu", "season_id", "label", "crop_type", "wheat_type",
    "start_date", "end_date",
    "ledger_area_mu", "area_basis_policy", "manual_override_mu", "manual_override_reason",
    "reason", "mode", "record_ids", "create_plot_name", "season_label", "event_ids",
    "record_id", "event_id", "expected_version",
}
_MANAGE_ACTIONS = {
    "create_plot", "update_plot", "delete_plot", "archive_plot",
    "create_season", "update_season", "delete_season",
    "lock_season", "unlock_season",
    "assign_pending", "delete_pending", "delete_event",
}


def _manage(params, config):
    _check_keys(params, _MANAGE_KEYS)
    action = params.get("action")
    if not isinstance(action, str) or action not in _MANAGE_ACTIONS:
        raise RecordError("不支持的农事档案管理操作", code="invalid_payload")
    sid = _session_id(config)
    approval = {"name": "AgriManage", "input": params}
    if config.get("permission_mode") == "plan" or config.get("_tool_confirmation") != approval:
        raise RecordError("请在宿主审批弹窗中确认此农事档案变更操作。", code="confirmation_required", status=403)
    store = SQLiteStore()
    if action == "create_plot":
        return store.create_plot(name=params.get("name"), area_mu=params.get("area_mu"))
    if action == "update_plot":
        kwargs = {}
        if "name" in params:
            kwargs["name"] = params["name"]
        if "area_mu" in params:
            kwargs["area_mu"] = params["area_mu"]
        return store.update_plot(params.get("plot_id"), **kwargs)
    if action in ("delete_plot", "archive_plot"):
        return store.delete_plot(params.get("plot_id"), mode=params.get("mode") or "archive")
    if action == "create_season":
        return store.create_season(
            plot_id=params.get("plot_id"),
            label=params.get("label"),
            crop_type=params.get("crop_type"),
            wheat_type=params.get("wheat_type"),
            ledger_area_mu=params.get("ledger_area_mu", params.get("area_mu")),
            area_basis_policy=params.get("area_basis_policy") or "ledger_first",
            start_date=params.get("start_date"),
            end_date=params.get("end_date"),
        )
    if action == "update_season":
        kwargs = {}
        for key in (
            "label", "crop_type", "wheat_type", "start_date", "end_date",
            "ledger_area_mu", "area_basis_policy", "manual_override_mu", "manual_override_reason",
        ):
            if key in params:
                kwargs[key] = params[key]
        if "area_mu" in params and "ledger_area_mu" not in params:
            kwargs["ledger_area_mu"] = params["area_mu"]
        return store.update_season(params.get("season_id"), **kwargs)
    if action == "delete_season":
        return store.delete_season(params.get("season_id"))
    if action == "lock_season":
        return store.lock_season(params.get("season_id"), reason=params.get("reason"), session_id=sid)
    if action == "unlock_season":
        return store.unlock_season(params.get("season_id"), reason=params.get("reason") or "", session_id=sid)
    if action == "assign_pending":
        return store.assign_pending_records(
            record_ids=params.get("record_ids") or [],
            plot_id=params.get("plot_id"),
            create_plot_name=params.get("create_plot_name"),
            area_mu=params.get("area_mu"),
            season_id=params.get("season_id"),
            season_label=params.get("season_label"),
            crop_type=params.get("crop_type"),
            wheat_type=params.get("wheat_type"),
            event_ids=params.get("event_ids"),
        )
    if action == "delete_pending":
        return store.delete_pending_records(
            record_ids=params.get("record_ids") or [],
            event_ids=params.get("event_ids"),
        )
    return store.delete_event_manual(
        params.get("record_id"),
        params.get("event_id"),
        expected_version=params.get("expected_version"),
    )


# ------------------------------------------------------------------
# Controlled Spatial Parcel Tools (Inspect -> Preview -> Confirm -> Commit / Export)
# ------------------------------------------------------------------

_PARCEL_INSPECT_KEYS = {"source_path", "tile_id", "layer", "declared_crs", "filter", "plot_id"}
_PARCEL_IMPORT_KEYS = {
    "plot_id", "season_id", "source_path", "tile_id", "layer", "declared_crs",
    "filter", "default_status", "coord_source_grade", "sync_mode", "checkout_token",
}
_PARCEL_EDIT_KEYS = {"plot_id", "season_id", "action", "targets", "payload"}
_PARCEL_COMMIT_KEYS = {"plan_id", "expected_digest", "acknowledge_warnings"}
_PARCEL_EXPORT_KEYS = {
    "plot_id", "season_id", "export_mode", "format", "status_filter", "lock_no", "output_dir",
}


def _parcel_inspect(params, config):
    _check_keys(params, _PARCEL_INSPECT_KEYS)
    source_path = params.get("source_path")
    tile_id = params.get("tile_id")
    safe_path = _resolve_safe_read_path(str(source_path), config) if source_path is not None else None
    _session_id(config)
    if bool(source_path) == bool(tile_id):
        raise RecordError("ParcelInspect 须且仅须提供 source_path 或 tile_id 之一", code="invalid_payload")
    store = SQLiteStore()
    if safe_path is not None:
        return _slim_overlaps_for_agent(
            store.spatial.inspect_source(
                str(safe_path),
                layer=params.get("layer"),
                declared_crs=params.get("declared_crs"),
                filter_expr=params.get("filter"),
                plot_id=params.get("plot_id"),
            )
        )
    raw_items = _extract_from_tile(str(tile_id), params.get("filter"))
    return _slim_overlaps_for_agent(
        store.spatial.inspect_source(
            raw_features=raw_items,
            source_name=f"vector_tile:{tile_id}",
            plot_id=params.get("plot_id"),
        )
    )


def _parcel_import_preview(params, config):
    _check_keys(params, _PARCEL_IMPORT_KEYS)
    source_path = params.get("source_path")
    tile_id = params.get("tile_id")
    safe_path = _resolve_safe_read_path(str(source_path), config) if source_path is not None else None
    sid = _session_id(config)
    plot_id = params.get("plot_id")
    if not isinstance(plot_id, str) or not plot_id.strip():
        raise RecordError("缺少有效的 plot_id", code="invalid_payload")
    if bool(source_path) == bool(tile_id):
        raise RecordError("ParcelImportPreview 须且仅须提供 source_path 或 tile_id 之一", code="invalid_payload")

    store = SQLiteStore()
    if safe_path is not None:
        plan = store.spatial.build_import_plan(
            session_id=sid,
            plot_id=plot_id.strip(),
            season_id=params.get("season_id"),
            source_path=str(safe_path),
            layer=params.get("layer"),
            declared_crs=params.get("declared_crs"),
            filter_expr=params.get("filter"),
            default_status=params.get("default_status") or "candidate",
            coord_source_grade=params.get("coord_source_grade") or "survey_wgs84",
            sync_mode=params.get("sync_mode") or "upsert_only",
            checkout_token=params.get("checkout_token"),
        )
    else:
        raw_items = _extract_from_tile(str(tile_id), params.get("filter"))
        plan = store.spatial.build_import_plan(
            session_id=sid,
            plot_id=plot_id.strip(),
            season_id=params.get("season_id"),
            raw_features=raw_items,
            source_name=f"vector_tile:{tile_id}",
            default_status=params.get("default_status") or "candidate",
            coord_source_grade=params.get("coord_source_grade") or "survey_wgs84",
            sync_mode=params.get("sync_mode") or "upsert_only",
            checkout_token=params.get("checkout_token"),
        )

    saved = DraftStore(store).save_spatial_plan(sid, plan)
    return summarize_spatial_plan(saved, include_geometries=False)


def _parcel_edit_preview(params, config):
    _check_keys(params, _PARCEL_EDIT_KEYS)
    sid = _session_id(config)
    plot_id = params.get("plot_id")
    action = params.get("action")
    targets = params.get("targets")
    if not isinstance(plot_id, str) or not plot_id.strip():
        raise RecordError("缺少有效的 plot_id", code="invalid_payload")
    if not isinstance(action, str) or not action.strip():
        raise RecordError("缺少有效的编辑动作 action", code="invalid_payload")
    if not isinstance(targets, list) or not targets or any(not isinstance(u, str) for u in targets):
        raise RecordError("targets 必须为非空 parcel_uid 字符串数组", code="invalid_payload")

    store = SQLiteStore()
    plan = store.spatial.build_edit_plan(
        session_id=sid,
        action=action.strip(),
        plot_id=plot_id.strip(),
        targets=[u.strip() for u in targets if u.strip()],
        payload=params.get("payload") or {},
        season_id=params.get("season_id"),
    )
    saved = DraftStore(store).save_spatial_plan(sid, plan)
    return summarize_spatial_plan(saved, include_geometries=False)


def _parcel_commit(params, config):
    _check_keys(params, _PARCEL_COMMIT_KEYS)
    sid = _session_id(config)
    if "acknowledge_warnings" in params and type(params["acknowledge_warnings"]) is not bool:
        raise RecordError("acknowledge_warnings 必须为布尔值", code="invalid_payload")
    approval = {"name": "ParcelCommit", "input": params}
    if config.get("permission_mode") == "plan" or config.get("_tool_confirmation") != approval:
        raise RecordError(
            "空间数据入库/变更需要明确确认：请在宿主审批弹窗或地图预演面板确认本次 ParcelCommit 请求。",
            code="confirmation_required",
            status=403,
        )
    return commit_spatial_plan(
        sid,
        params.get("plan_id", ""),
        expected_digest=params.get("expected_digest", ""),
        acknowledge_warnings=bool(params.get("acknowledge_warnings", False)),
    )


def _parcel_export(params, config):
    _check_keys(params, _PARCEL_EXPORT_KEYS)
    out_dir = _resolve_safe_export_dir(params.get("output_dir"), config)
    sid = _session_id(config)
    plot_id = params.get("plot_id")
    if not isinstance(plot_id, str) or not plot_id.strip():
        raise RecordError("缺少有效的 plot_id", code="invalid_payload")
    store = SQLiteStore()
    export_mode = params.get("export_mode") or "editable_checkout"
    fmt = params.get("format") or ("geoparquet" if export_mode == "archive_geoparquet" else "gpkg")
    return export_parcels_package(
        db=store.adb,
        output_dir=out_dir,
        plot_id=plot_id.strip(),
        season_id=params.get("season_id"),
        export_mode=export_mode,
        fmt=fmt,
        status_filter=params.get("status_filter"),
        lock_no=params.get("lock_no"),
        session_id=sid,
    )


def _tool(function):
    def invoke(params, config):
        from jjkingcode.tools.registry import ToolOutcome
        try:
            res = function(params, config)
            if isinstance(res, ToolOutcome):
                return res
            return encode(res)
        except (RecordError, AgriStorageError) as exc:
            msg = getattr(exc, "message", None) or str(exc)
            details = getattr(exc, "details", {})
            if function is _prepare and exc.code in {"invalid_payload", "invalid_events", "event_target_required"}:
                details = {**details, "hint": _PREVIEW_GUIDE + "仅修正一次，不搜索源码。"}
            payload = encode({"status": "error", "error": msg, "code": exc.code, "details": details})
            if exc.code == "path_denied":
                return ToolOutcome(payload, status="error", error_code="path_denied")
            return payload
        except (ValueError, TypeError) as exc:
            return encode({"status": "error", "error": str(exc), "code": "invalid_payload"})
    return invoke


def register(*, attachment_sources=None, attachment_guard=None, vector_tile_extractor=None):
    from jjkingcode.tools.registry import ToolDef, register_tool
    global _attachment_sources, _attachment_guard, _vector_tile_extractor
    _attachment_sources = attachment_sources
    _attachment_guard = attachment_guard
    _vector_tile_extractor = vector_tile_extractor

    write_tools = {"AgriManage", "ParcelCommit"}
    export_tools = {"ParcelExport"}
    concurrent_ro_tools = {"AgriRead", "ParcelInspect"}

    definitions = [
        ("AgriPreview", "生成待核对增量草稿，不入库。由用户在网页草稿卡确认保存。" + _PREVIEW_GUIDE +
         " 未明确全田时 parcel_scope=unknown，模型输出 whole_season 仅作建议，须用户在草稿卡显式确认后才按整季折算。"
         " 已有未保存草稿时，修改面积/作物/品种自动继承；切换地块/作季须显式传 retarget=true（迁移增量）或 start_new=true（放弃旧草稿）。"
         " 保留 field_meta.raw 逐字原述，录音只引用本轮核验材料；采访提问未获回答就留空。可选追问不阻塞保存。格式错误仅修正一次，附件变化停止并请用户核对，不搜源码或历史文件。",
         _PAYLOAD_PROPERTIES, ["data"], _prepare),
        ("AgriRead", "Query plots/seasons, paged parcels, immutable lineage, four-way area reconciliation, weather/soil references, RFC 7946 geometry, records, drafts or sources.", {
            "action": {"type": "string", "enum": [
                "context", "parcels", "parcel_history", "season_reconciliation",
                "season_weather", "season_soil", "season_environment",
                "plot_geometry", "records", "record", "unassigned", "pending", "sources",
            ]},
            "record_id": {"type": "string"},
            "plot_id": {"type": "string"},
            "season_id": {"type": "string"},
            "parcel_uid": {"type": "string"},
            "role_filter": {"type": "array", "items": {"type": "string", "enum": ["candidate", "confirmed", "excluded", "sliver_quarantined"]}},
            "include_retired": {"type": "boolean"},
            "include_geometry": {"type": "boolean"},
            "include_exact_union": {"type": "boolean"},
            "include_daily": {"type": "boolean", "description": "Include full daily weather rows for season_weather/season_environment."},
            "gdd_base_c": {"type": "number", "description": "Base temperature (°C) for GDD calculation (default 10.0)."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000},
            "offset": {"type": "integer", "minimum": 0},
            "fields": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16,
                       "description": "Optional field paths for record or pending. For corrections use pending with fields=[\"id\",\"events\"]."}}, [], _read),
        ("AgriManage", "Manage plots/seasons, audit unlocks, assign/delete pending records or soft-void events. No physical cascade deletes. Host confirmation required.", {
            "action": {"type": "string", "enum": sorted(_MANAGE_ACTIONS)},
            "plot_id": {"type": "string"},
            "name": {"type": "string"},
            "area_mu": {"type": ["number", "null"]},
            "season_id": {"type": "string"},
            "label": {"type": "string"},
            "crop_type": {"type": ["string", "null"]},
            "wheat_type": {"type": ["string", "null"]},
            "start_date": {"type": ["string", "null"], "description": "Optional ISO season start date YYYY-MM-DD."},
            "end_date": {"type": ["string", "null"], "description": "Optional ISO season end date YYYY-MM-DD."},
            "ledger_area_mu": {"type": ["number", "null"]},
            "area_basis_policy": {"type": "string", "enum": ["ledger_first", "confirmed_geom_first", "manual_override"]},
            "manual_override_mu": {"type": ["number", "null"]},
            "manual_override_reason": {"type": "string"},
            "reason": {"type": "string", "description": "Audit reason for lock_season or unlock_season."},
            "mode": {"type": "string", "enum": ["archive"]},
            "record_ids": {"type": "array", "items": {"type": "string"}},
            "create_plot_name": {"type": "string"},
            "season_label": {"type": "string"},
            "event_ids": {"type": "array", "items": {"type": "string"}},
            "record_id": {"type": "string"},
            "event_id": {"type": "string"},
            "expected_version": {"type": "integer"},
        }, ["action"], _manage),
        ("ParcelInspect", "Inspect CRS, WGS-84 areas (sum/union/candidate/quarantined <10 m²), overlaps, shifts and read-only markers. No writes.", {
            "source_path": {"type": "string", "description": "Path to vector file (.gpkg, .geojson, .shp, .parquet)."},
            "tile_id": {"type": "string", "description": "Loaded large vector tile_id (mutually exclusive with source_path)."},
            "layer": {"type": "string"},
            "declared_crs": {"type": "string"},
            "filter": {"type": "object", "description": "Filter e.g. {'field':'id','op':'=','value':'A'}"},
            "plot_id": {"type": "string", "description": "Optional target plot_id for datum shift comparison."},
        }, [], _parcel_inspect),
        ("ParcelImportPreview", "Preview GIS import/check-in; no DB writes. One Simple Polygon/parcel; quarantine <10 m². Check lineage, version conflicts and confirmed overlaps >1 m². Returns plan_id + digest for ParcelCommit.", {
            "plot_id": {"type": "string"},
            "season_id": {"type": "string"},
            "source_path": {"type": "string"},
            "tile_id": {"type": "string"},
            "layer": {"type": "string"},
            "declared_crs": {"type": "string"},
            "filter": {"type": "object"},
            "default_status": {"type": "string", "enum": ["candidate", "confirmed", "excluded"]},
            "coord_source_grade": {"type": "string", "enum": ["survey_wgs84", "external_wgs84_edit", "web_wgs84_edit", "gcj02_approx_edit", "gcj02_approx_sketch"]},
            "sync_mode": {"type": "string", "enum": ["upsert_only", "full_sync"]},
            "checkout_token": {"type": "string"},
        }, ["plot_id"], _parcel_import_preview),
        ("ParcelEditPreview", "Preview parcel edit; no DB writes. set_status: candidate/confirmed/excluded. Returns plan_id + digest for ParcelCommit.", {
            "plot_id": {"type": "string"},
            "season_id": {"type": "string"},
            "action": {"type": "string", "enum": [
                "set_status", "rename", "archive", "update_geometry",
                "update_amap_vertices", "clip_overlap", "split", "merge", "revert_to_survey",
            ]},
            "targets": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "payload": {"type": "object"},
        }, ["plot_id", "action", "targets"], _parcel_edit_preview),
        ("ParcelCommit", "Atomic import/edit preview commit. Explicit host approval required for this exact call.", {
            "plan_id": {"type": "string"},
            "expected_digest": {"type": "string"},
            "acknowledge_warnings": {"type": "boolean"},
        }, ["plan_id", "expected_digest"], _parcel_commit),
        ("ParcelExport", "GPKG/GeoJSON: editable with checkout_token + parcel_uid or thematic with meta_season_summary + _jjk_ro=1 (no reimport). Locked archive: GeoParquet 1.1 + events + manifest.sha256. No SHP.", {
            "plot_id": {"type": "string"},
            "season_id": {"type": "string"},
            "export_mode": {"type": "string", "enum": ["editable_checkout", "readonly_thematic", "archive_geoparquet"]},
            "format": {"type": "string", "enum": ["gpkg", "geojson", "geoparquet"]},
            "status_filter": {"type": "array", "items": {"type": "string", "enum": ["candidate", "confirmed", "excluded", "sliver_quarantined"]}},
            "lock_no": {"type": "integer"},
            "output_dir": {"type": "string"},
        }, ["plot_id"], _parcel_export),
    ]
    for name, description, properties, required, function in definitions:
        is_write = name in write_tools
        is_export = name in export_tools
        register_tool(ToolDef(
            name=name,
            schema={
                "name": name,
                "description": description,
                "input_schema": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
            },
            func=_tool(function),
            read_only=not (is_write or is_export),
            concurrent_safe=(name in concurrent_ro_tools),
            cacheable=False,
            invalidates_cache=is_write,
            requires_confirmation=is_write,
        ))
