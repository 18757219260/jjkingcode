"""Web adapter for the built-in v7 farming & spatial parcel module and attachment integration."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import parse_qs, unquote

from jjkingcode.common.media import MediaError
from jjkingcode.domains.agri_structed import agent_tools, env_sync
from jjkingcode.domains.agri_structed.db import AgriStorageError
from jjkingcode.domains.agri_structed.drafts import DraftStore
from jjkingcode.domains.agri_structed.interchange import export_parcels_package
from jjkingcode.domains.agri_structed.storage import SQLiteStore
from jjkingcode.domains.agri_structed.validation import RecordError
from jjkingcode.skill import loader
from jjkingcode.tools.registry import get_active_tool_names
from jjkingcode.tools.security import is_inside_protected_agri_dir
from .attachments import AttachmentStore
from .attachment_routes import get_attachments
from .responses import RouteResponse, error as _error, failure as _failure, json_response as _json_response, valid_id as _valid_id


def register_agri_tools() -> None:
    def sources(sid, identifiers):
        try:
            return get_attachments().review_sources(sid, identifiers)
        except MediaError as exc:
            raise RecordError(exc.message, code=exc.code, status=exc.status, details=exc.details) from exc

    def guard(db, sid, expected):
        try:
            AttachmentStore.guard_sources(db, sid, expected)
        except MediaError as exc:
            raise RecordError(exc.message, code=exc.code, status=exc.status, details=exc.details) from exc

    agent_tools.register(attachment_sources=sources, attachment_guard=guard)


def _safe_skill_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"https?://\S+|(?:/home/|/Users/|[A-Za-z]:\\)\S+", "", value)
    text = re.sub(r"(?i)(api[-_ ]?key|token|secret)\s*[:=]\s*\S+", r"\1: [已隐藏]", text)
    text = re.sub(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{12,}\b|\bAIza[A-Za-z0-9_-]{20,}", "[已隐藏]", text)
    return " ".join(text.split())[:limit]


def _skill_summaries() -> dict:
    items = []
    for skill in loader.load_skills():
        name = _safe_skill_text(skill.name, 80)
        description = _safe_skill_text(skill.description, 240)
        if name and re.search(r"agri|农事|农业|水稻|小麦|施肥|灌溉|田块", name + description, re.I):
            items.append({"name": name, "description": description, "status": "available"})
    return {"status": "available" if items else "not_ready", "items": items}


def _mcp_connection_status() -> dict:
    module = sys.modules.get("jjkingcode.mcp_client.tools")
    getter = getattr(module, "get_connect_errors", None) if module else None
    if not callable(getter):
        return {"status": "unknown", "errors_count": None, "message": "MCP 状态暂不可用。"}
    try:
        errors = getter()
        count = sum(bool(value) for value in errors.values()) if isinstance(errors, dict) else 0
    except Exception:
        return {"status": "unknown", "errors_count": None, "message": "MCP 状态读取失败。"}
    return {"status": "unknown", "errors_count": count, "message": f"MCP 连接状态未知；当前记录到 {count} 项异常。"}


def _parse_bbox_query(values: dict[str, list[str]]) -> tuple[float, float, float, float] | None:
    raw = values.get("bbox", [None])[0]
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 4:
        raise RecordError("bbox 参数须为 minX,minY,maxX,maxY 四个数字", code="invalid_payload")
    try:
        nums = tuple(float(x) for x in parts)
    except ValueError as exc:
        raise RecordError("bbox 坐标数值无效", code="invalid_payload") from exc
    return (nums[0], nums[1], nums[2], nums[3])


def _parse_bool_query(values: dict[str, list[str]], key: str, default: bool = False) -> bool:
    raw = values.get(key, [None])[0]
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes")


def _execute_edit_action(
    store: SQLiteStore,
    *,
    plot_id: str,
    action: str,
    targets: list[str],
    payload: dict[str, Any],
    season_id: str | None = None,
    session_id: str | None = None,
    preview_only: bool = False,
    acknowledge_warnings: bool = False,
) -> dict[str, Any]:
    sid = session_id or "web_workbench"
    plan = store.spatial.build_edit_plan(
        session_id=sid,
        action=action,
        plot_id=plot_id,
        targets=targets,
        payload=payload,
        season_id=season_id,
    )
    saved = DraftStore(store).save_spatial_plan(sid, plan)
    summary = agent_tools.summarize_spatial_plan(saved)
    if preview_only or not saved.get("can_commit") or (saved.get("requires_warning_ack") and not acknowledge_warnings):
        return {"mode": "preview", "plan": summary}
    receipt = agent_tools.commit_spatial_plan(
        sid,
        saved["plan_id"],
        expected_digest=saved["digest"],
        acknowledge_warnings=acknowledge_warnings,
        plot_id=plot_id,
    )
    return {"mode": "committed", "receipt": receipt, "plan": summary}


def _attach_playable_flags(draft: dict[str, Any] | None, sid: str) -> None:
    if not draft or draft.get("status") != "preview":
        return
    info: dict[str, dict[str, Any]] = {}
    media = get_attachments()
    for evidence in draft.get("field_evidence") or []:
        aid = evidence["attachment_id"]
        if aid not in info:
            try:
                info[aid] = media.metadata(aid)["attachment"]
            except MediaError:
                info[aid] = {}
        evidence["playable"] = (
            info[aid].get("session_id") == sid
            and info[aid].get("content_type", "").startswith(("audio/", "video/"))
        )


def _draft(method, tail, values, body, get_session_config):
    sid = _valid_id(tail[1])
    config = get_session_config(sid) if sid else None
    if config is None:
        return _error(404, "会话不存在")
    if method == "GET" and len(tail) == 2:
        draft = agent_tools.draft_review(sid)
        _attach_playable_flags(draft, sid)
        return _json_response({"draft": draft})
    if method == "PATCH" and len(tail) == 3:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        if config.get("permission_mode") == "plan":
            return _error(403, "当前会话不允许修改农事草稿")
        exp_digest = body.get("expected_digest")
        if not isinstance(exp_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", exp_digest):
            return _error(400, "修改草稿须提供精确版本摘要 expected_digest")
        identifier = _valid_id(tail[2])
        if not identifier:
            return _error(404, "草稿不存在")
        updated = agent_tools.patch_draft(sid, identifier, body)
        _attach_playable_flags(updated, sid)
        return _json_response({"draft": updated})
    if method == "DELETE" and len(tail) == 3:
        if config.get("permission_mode") == "plan":
            return _error(403, "当前会话不允许放弃农事草稿")
        identifier = _valid_id(tail[2])
        if not identifier:
            return _error(404, "草稿不存在")
        exp_digest = values.get("expected_digest", [None])[0]
        if exp_digest is None and isinstance(body, dict):
            exp_digest = body.get("expected_digest")
        if not isinstance(exp_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", exp_digest):
            return _error(400, "放弃草稿须提供精确版本摘要 expected_digest")
        return _json_response(agent_tools.discard_draft(sid, identifier, expected_digest=exp_digest))
    if method == "POST" and len(tail) == 4 and tail[3] == "confirm":
        if (
            not isinstance(body, dict)
            or set(body) != {"digest", "acknowledge_warnings", "allow_duplicate"}
            or not isinstance(body["digest"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", body["digest"])
            or type(body["acknowledge_warnings"]) is not bool
            or type(body["allow_duplicate"]) is not bool
        ):
            return _error(400, "请确认所显示草稿的精确版本及警告选项")
        if config.get("permission_mode") == "plan":
            return _error(403, "当前会话不允许保存农事记录")
        identifier = _valid_id(tail[2])
        if not identifier:
            return _error(404, "草稿不存在")
        receipt = agent_tools.confirm_draft(sid, identifier, **body)
        return _json_response(receipt)
    if method == "GET" and len(tail) == 3 and tail[2] == "evidence":
        aid, version = (values.get(key, [None])[0] for key in ("attachment_id", "version"))
        draft = agent_tools.draft_review(sid)
        if not draft or draft["status"] != "preview" or not any(
            source["attachment_id"] == aid and source["attachment_version"] == version
            for source in draft["field_evidence"]
        ):
            return _error(404, "草稿证据不存在或已更新")
        mime, data = get_attachments().review_audio(sid, aid, version)
        return RouteResponse(
            200,
            mime,
            data,
            "Cache-Control: private, no-store\r\nX-Content-Type-Options: nosniff\r\n",
        )
    return _error(404, "接口不存在")


def _handle_plot_parcels(method: str, plot_id: str, sub: list[str], values: dict[str, list[str]], body: object) -> RouteResponse:
    store = SQLiteStore()

    # GET /api/agri/plots/{plot_id}/parcels
    if method == "GET" and not sub:
        bbox = _parse_bbox_query(values)
        season_id = values.get("season_id", [None])[0]
        roles = values.get("role")
        include_geom = _parse_bool_query(values, "include_geometry", False)
        include_ret = _parse_bool_query(values, "include_retired", False)
        limit = int(values.get("limit", ["500"])[0])
        offset = int(values.get("offset", ["0"])[0])
        if _parse_bool_query(values, "geojson", False):
            return _json_response(
                store.spatial.get_parcels_feature_collection(
                    plot_id=plot_id,
                    season_id=season_id,
                    bbox=bbox,
                    include_retired=include_ret,
                )
            )
        return _json_response(
            store.spatial.query_parcels(
                plot_id=plot_id,
                season_id=season_id,
                bbox=bbox,
                role_filter=roles if roles else None,
                include_retired=include_ret,
                include_geometry=include_geom,
                limit=limit,
                offset=offset,
            )
        )

    # DELETE /api/agri/plots/{plot_id}/parcels — clear/unbind ALL active boundaries of this plot (NEVER archives the plot or agri records!)
    if method == "DELETE" and not sub:
        season_id = body.get("season_id") if isinstance(body, dict) else values.get("season_id", [None])[0]
        session_id = body.get("session_id") if isinstance(body, dict) else values.get("session_id", [None])[0]
        active_page = store.spatial.query_parcels(
            plot_id=plot_id,
            include_retired=False,
            include_geometry=False,
            limit=5000,
            offset=0,
        )
        active_uids = [str(it["parcel_uid"]) for it in active_page.get("items", []) if it.get("parcel_uid")]
        if not active_uids:
            return _json_response({"mode": "committed", "retired_count": 0, "receipt": None})
        res = _execute_edit_action(
            store,
            plot_id=plot_id,
            action="archive",
            targets=active_uids,
            payload={},
            season_id=season_id,
            session_id=session_id,
            preview_only=False,
            acknowledge_warnings=True,
        )
        return _json_response({**res, "retired_count": len(active_uids)})

    # POST /api/agri/plots/{plot_id}/parcels/inspect
    if method == "POST" and sub == ["inspect"]:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        source_path = body.get("source_path")
        features = body.get("features")
        if source_path:
            if is_inside_protected_agri_dir(source_path, allow_attachments_read=True):
                return _error(403, "禁止读取农事生产库目录文件")
            return _json_response(
                store.spatial.inspect_source(
                    str(source_path),
                    layer=body.get("layer"),
                    declared_crs=body.get("declared_crs"),
                    filter_expr=body.get("filter"),
                    plot_id=plot_id,
                )
            )
        if isinstance(features, list):
            return _json_response(
                store.spatial.inspect_source(
                    raw_features=features,
                    source_name=str(body.get("source_name") or "web_upload"),
                    plot_id=plot_id,
                )
            )
        return _error(400, "请求体须包含 source_path 或 features 数组")

    # POST /api/agri/plots/{plot_id}/parcels/import-preview
    if method == "POST" and sub == ["import-preview"]:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        sid = str(body.get("session_id") or "web_workbench")
        source_path = body.get("source_path")
        features = body.get("features")
        if bool(source_path) == bool(features is not None):
            return _error(400, "import-preview 须且仅须提供 source_path 或 features 数组之一")
        if source_path and is_inside_protected_agri_dir(source_path, allow_attachments_read=True):
            return _error(403, "禁止读取农事生产库目录文件")

        plan = store.spatial.build_import_plan(
            session_id=sid,
            plot_id=plot_id,
            season_id=body.get("season_id"),
            source_path=str(source_path) if source_path else None,
            raw_features=features if isinstance(features, list) else None,
            source_name=str(body.get("source_name") or "web_features"),
            layer=body.get("layer"),
            declared_crs=body.get("declared_crs"),
            filter_expr=body.get("filter"),
            default_status=str(body.get("default_status") or "candidate"),
            coord_source_grade=str(body.get("coord_source_grade") or "survey_wgs84"),
            sync_mode=str(body.get("sync_mode") or "upsert_only"),
            checkout_token=body.get("checkout_token"),
        )
        saved = DraftStore(store).save_spatial_plan(sid, plan)
        return _json_response(agent_tools.summarize_spatial_plan(saved))

    # POST /api/agri/plots/{plot_id}/parcels/edit-preview
    if method == "POST" and sub == ["edit-preview"]:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        sid = str(body.get("session_id") or "web_workbench")
        targets = body.get("targets")
        action = str(body.get("action") or "").strip()
        if not isinstance(targets, list) or not targets or any(not isinstance(u, str) for u in targets):
            return _error(400, "targets 必须为非空田块 parcel_uid 数组")
        plan = store.spatial.build_edit_plan(
            session_id=sid,
            action=action,
            plot_id=plot_id,
            targets=[u.strip() for u in targets if u.strip()],
            payload=body.get("payload") or {},
            season_id=body.get("season_id"),
        )
        saved = DraftStore(store).save_spatial_plan(sid, plan)
        return _json_response(agent_tools.summarize_spatial_plan(saved))

    # POST /api/agri/plots/{plot_id}/parcels/commit
    if method == "POST" and sub == ["commit"]:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        plan_id = body.get("plan_id")
        digest = body.get("digest") or body.get("expected_digest")
        ack = body.get("acknowledge_warnings", False)
        if type(ack) is not bool:
            return _error(400, "acknowledge_warnings 必须为布尔值")
        sid = body.get("session_id")
        receipt = agent_tools.commit_spatial_plan(
            str(sid) if isinstance(sid, str) and sid.strip() else None,
            str(plan_id or ""),
            expected_digest=str(digest or ""),
            acknowledge_warnings=ack,
            plot_id=plot_id,
        )
        return _json_response(receipt)

    # POST /api/agri/plots/{plot_id}/parcels/status (single / box-select batch status toggle)
    if method == "POST" and sub == ["status"]:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        targets = body.get("targets") or body.get("parcel_uids")
        role = body.get("membership_role") or body.get("status")
        if not isinstance(targets, list) or not targets:
            return _error(400, "请提供至少一个 parcel_uid")
        res = _execute_edit_action(
            store,
            plot_id=plot_id,
            action="set_status",
            targets=[str(u).strip() for u in targets if str(u).strip()],
            payload={"membership_role": role},
            season_id=body.get("season_id"),
            session_id=body.get("session_id"),
            preview_only=bool(body.get("preview_only", False)),
            acknowledge_warnings=bool(body.get("acknowledge_warnings", False)),
        )
        return _json_response(res)

    # POST /api/agri/plots/{plot_id}/parcels/split
    if method == "POST" and sub == ["split"]:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        p_uid = _valid_id(str(body.get("parcel_uid") or ""))
        if not p_uid:
            return _error(400, "请提供有效的父田块 parcel_uid")
        res = _execute_edit_action(
            store,
            plot_id=plot_id,
            action="split",
            targets=[p_uid],
            payload={
                "cut_line": body.get("cut_line"),
                "editor_crs": body.get("editor_crs"),
                "amap_risk_confirmed": bool(body.get("amap_risk_confirmed", False)),
                "expected_version_no": body.get("expected_version_no"),
            },
            season_id=body.get("season_id"),
            session_id=body.get("session_id"),
            preview_only=bool(body.get("preview_only", False)),
            acknowledge_warnings=bool(body.get("acknowledge_warnings", False)),
        )
        return _json_response(res)

    # POST /api/agri/plots/{plot_id}/parcels/merge
    if method == "POST" and sub == ["merge"]:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        targets = body.get("targets") or body.get("parcel_uids")
        if not isinstance(targets, list) or len(targets) < 2:
            return _error(400, "合并操作至少需要选择 2 块相邻田块")
        res = _execute_edit_action(
            store,
            plot_id=plot_id,
            action="merge",
            targets=[str(u).strip() for u in targets if str(u).strip()],
            payload={"name": body.get("name")},
            season_id=body.get("season_id"),
            session_id=body.get("session_id"),
            preview_only=bool(body.get("preview_only", False)),
            acknowledge_warnings=bool(body.get("acknowledge_warnings", False)),
        )
        return _json_response(res)

    # POST /api/agri/plots/{plot_id}/parcels/export
    if method == "POST" and sub == ["export"]:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        export_mode = str(body.get("export_mode") or "editable_checkout")
        fmt = str(body.get("format") or ("geoparquet" if export_mode == "archive_geoparquet" else "gpkg"))
        raw_out = body.get("output_dir")
        out_dir = Path(raw_out).resolve() if isinstance(raw_out, str) and raw_out.strip() else (
            Path(os.getcwd()) / "jjkingcode_workspace" / "outputs" / "spatial_exports"
        )
        if is_inside_protected_agri_dir(out_dir, allow_attachments_read=False):
            return _error(403, "禁止导出到农事生产库目录")
        res = export_parcels_package(
            db=store.adb,
            output_dir=out_dir,
            plot_id=plot_id,
            season_id=body.get("season_id"),
            export_mode=export_mode,
            fmt=fmt,
            status_filter=body.get("status_filter"),
            lock_no=body.get("lock_no"),
            session_id=body.get("session_id"),
        )
        return _json_response(res)

    # Single-parcel subroutes: /api/agri/plots/{plot_id}/parcels/{parcel_uid}[/history|/clip|/revert-survey]
    if len(sub) in (1, 2):
        parcel_uid = _valid_id(sub[0])
        if not parcel_uid:
            return _error(404, "田块不存在")

        if len(sub) == 1 and method == "PATCH":
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            if "vertex_deltas" in body:
                act = "update_amap_vertices"
            elif "geometry" in body:
                act = "update_geometry"
            elif "name" in body:
                act = "rename"
            else:
                return _error(400, "PATCH 田块须包含 name、geometry 或 vertex_deltas")
            res = _execute_edit_action(
                store,
                plot_id=plot_id,
                action=act,
                targets=[parcel_uid],
                payload=body,
                season_id=body.get("season_id"),
                session_id=body.get("session_id"),
                preview_only=bool(body.get("preview_only", False)),
                acknowledge_warnings=bool(body.get("acknowledge_warnings", False)),
            )
            return _json_response(res)

        if len(sub) == 1 and method == "DELETE":
            ack = bool(body.get("acknowledge_warnings", False)) if isinstance(body, dict) else False
            season_id = body.get("season_id") if isinstance(body, dict) else values.get("season_id", [None])[0]
            session_id = body.get("session_id") if isinstance(body, dict) else values.get("session_id", [None])[0]
            res = _execute_edit_action(
                store,
                plot_id=plot_id,
                action="archive",
                targets=[parcel_uid],
                payload={},
                season_id=season_id,
                session_id=session_id,
                preview_only=False,
                acknowledge_warnings=ack,
            )
            return _json_response(res)

        if len(sub) == 2 and sub[1] == "history" and method == "GET":
            hist = store.spatial.get_parcel_history(parcel_uid)
            if hist["parcel"]["plot_id"] != plot_id:
                return _error(404, "田块不属于指定农场")
            return _json_response(hist)

        if len(sub) == 2 and sub[1] == "clip" and method == "POST":
            payload = body if isinstance(body, dict) else {}
            res = _execute_edit_action(
                store,
                plot_id=plot_id,
                action="clip_overlap",
                targets=[parcel_uid],
                payload=payload,
                season_id=payload.get("season_id"),
                session_id=payload.get("session_id"),
                preview_only=bool(payload.get("preview_only", False)),
                acknowledge_warnings=bool(payload.get("acknowledge_warnings", False)),
            )
            return _json_response(res)

        if len(sub) == 2 and sub[1] == "revert-survey" and method == "POST":
            payload = body if isinstance(body, dict) else {}
            res = _execute_edit_action(
                store,
                plot_id=plot_id,
                action="revert_to_survey",
                targets=[parcel_uid],
                payload=payload,
                season_id=payload.get("season_id"),
                session_id=payload.get("session_id"),
                preview_only=bool(payload.get("preview_only", False)),
                acknowledge_warnings=bool(payload.get("acknowledge_warnings", True)),
            )
            return _json_response(res)

        if len(sub) == 2 and sub[1] == "revert-version" and method == "POST":
            payload = body if isinstance(body, dict) else {}
            res = _execute_edit_action(
                store,
                plot_id=plot_id,
                action="revert_to_version",
                targets=[parcel_uid],
                payload=payload,
                season_id=payload.get("season_id"),
                session_id=payload.get("session_id"),
                preview_only=bool(payload.get("preview_only", False)),
                acknowledge_warnings=bool(payload.get("acknowledge_warnings", True)),
            )
            return _json_response(res)

    return _error(404, "空间田块接口不存在")


def route(method: str, path: str, query: str, body: object, *, get_session_config) -> RouteResponse:
    """Controlled Web route dispatcher for v7 agronomy & spatial parcels."""
    parts = path.rstrip("/").split("/")
    method = method.upper()
    if parts[:3] != ["", "api", "agri"]:
        return _error(404, "接口不存在；请在聊天中使用农事 Skill。")
    tail = [unquote(value) for value in parts[3:]]
    values = parse_qs(query)
    try:
        if len(tail) >= 2 and tail[0] == "drafts":
            return _draft(method, tail, values, body, get_session_config)

        # Single-commit non-destructive undo (supports map Ctrl+Z for parcel edit/split/merge/delete/rename)
        if method == "POST" and len(tail) == 3 and tail[0] == "commits" and tail[2] == "undo":
            commit_id = _valid_id(tail[1])
            if not commit_id:
                return _error(404, "提交记录不存在")
            store = SQLiteStore()
            return _json_response(store.undo_commit_by_id(commit_id))

        # Aggregated map sync endpoint: 1 HTTP call -> clean per-parcel FeatureCollection + plots list (zero farm area broadcast!)
        if method == "GET" and tail == ["parcels"]:
            store = SQLiteStore()
            bbox = _parse_bbox_query(values)
            plot_id = values.get("plot_id", [None])[0]
            season_id = values.get("season_id", [None])[0]
            include_ret = _parse_bool_query(values, "include_retired", False)
            fc = store.spatial.get_parcels_feature_collection(
                plot_id=plot_id,
                season_id=season_id,
                bbox=bbox,
                include_retired=include_ret,
            )
            ctx = store.context()
            return _json_response({"feature_collection": fc, "plots": ctx["plots"], "seasons": ctx["seasons"]})

        # Controlled parcel subroutes: /api/agri/plots/{plot_id}/parcels[/...]
        if len(tail) >= 3 and tail[0] == "plots" and tail[2] == "parcels":
            plot_id = _valid_id(tail[1])
            if not plot_id:
                return _error(404, "农场不存在")
            return _handle_plot_parcels(method, plot_id, tail[3:], values, body)

        # Retired legacy /plots/geometries and /plots/{id}/geometries* hard rejection
        if (tail == ["plots", "geometries"]) or (len(tail) >= 3 and tail[0] == "plots" and tail[2] in ("geometries", "geometry")):
            return _error(410, "旧版匿名 MultiPolygon 几何接口已永久下线，请改用 /api/agri/parcels 与 /api/agri/plots/{plot_id}/parcels*")

        if method == "POST" and tail == ["plots"]:
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            unknown = set(body) - {"name", "area_mu", "geometry", "geometry_name", "source", "approximate"}
            if unknown:
                return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
            store = SQLiteStore()
            return _json_response(
                store.create_plot(
                    name=body.get("name"),
                    area_mu=body.get("area_mu"),
                    geometry=body.get("geometry"),
                    geometry_name=body.get("geometry_name"),
                    source=body.get("source", "map_draw"),
                    approximate=bool(body.get("approximate", False)),
                )
            )

        if method == "PATCH" and len(tail) == 2 and tail[0] == "plots":
            plot_id = _valid_id(tail[1])
            if not plot_id:
                return _error(404, "地块不存在")
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            unknown = set(body) - {"name", "area_mu"}
            if unknown:
                return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
            store = SQLiteStore()
            kwargs = {}
            if "name" in body:
                kwargs["name"] = body["name"]
            if "area_mu" in body:
                kwargs["area_mu"] = body["area_mu"]
            return _json_response(store.update_plot(plot_id, **kwargs))

        if method == "DELETE" and len(tail) == 2 and tail[0] == "plots":
            plot_id = _valid_id(tail[1])
            if not plot_id:
                return _error(404, "地块不存在")
            mode = values.get("mode", [None])[0]
            if mode is None and isinstance(body, dict):
                mode = body.get("mode")
            mode_clean = str(mode or "archive").strip()
            store = SQLiteStore()
            return _json_response(store.delete_plot(plot_id, mode=mode_clean))

        if method == "POST" and tail == ["seasons"]:
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            unknown = set(body) - {
                "plot_id", "label", "crop_type", "wheat_type",
                "start_date", "end_date", "ledger_area_mu", "area_basis_policy",
            }
            if unknown:
                return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
            store = SQLiteStore()
            return _json_response(
                store.create_season(
                    plot_id=body.get("plot_id"),
                    label=body.get("label"),
                    crop_type=body.get("crop_type"),
                    wheat_type=body.get("wheat_type"),
                    start_date=body.get("start_date"),
                    end_date=body.get("end_date"),
                    ledger_area_mu=body.get("ledger_area_mu"),
                    area_basis_policy=body.get("area_basis_policy") or "ledger_first",
                )
            )

        if len(tail) == 2 and tail[0] == "seasons":
            season_id = _valid_id(tail[1])
            if not season_id:
                return _error(404, "作季不存在")
            if method == "PATCH":
                if not isinstance(body, dict):
                    return _error(400, "请求体必须是 JSON 对象")
                allowed_s_keys = {
                    "label", "crop_type", "wheat_type", "start_date", "end_date",
                    "ledger_area_mu", "area_basis_policy", "manual_override_mu", "manual_override_reason",
                }
                unknown = set(body) - allowed_s_keys
                if unknown:
                    return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
                store = SQLiteStore()
                kwargs = {k: body[k] for k in allowed_s_keys if k in body}
                return _json_response(store.update_season(season_id, **kwargs))
            if method == "DELETE":
                store = SQLiteStore()
                return _json_response(store.delete_season(season_id))

        # Season reconciliation, environment reference, explicit seal/lock, audited unlock, and lock snapshots
        if len(tail) == 3 and tail[0] == "seasons":
            season_id = _valid_id(tail[1])
            if not season_id:
                return _error(404, "作季不存在")
            store = SQLiteStore()
            if tail[2] == "reconciliation" and method == "GET":
                exact = _parse_bool_query(values, "include_exact_union", False)
                return _json_response(store.spatial.get_season_reconciliation(season_id, include_exact_union=exact))
            if tail[2] == "environment" and method == "GET":
                include_daily = _parse_bool_query(values, "include_daily", False)
                raw_base = values.get("gdd_base_c", ["10.0"])[0]
                try:
                    gdd_base_c = float(raw_base)
                except ValueError:
                    return _error(400, "gdd_base_c 必须是数字")
                with store.adb.read_tx() as conn:
                    return _json_response(
                        env_sync.get_season_environment(
                            conn, season_id, include_daily=include_daily, gdd_base_c=gdd_base_c,
                        )
                    )
            if tail[2] == "lock" and method == "POST":
                reason = body.get("reason") if isinstance(body, dict) else None
                return _json_response(store.lock_season(season_id, reason=reason))
            if tail[2] == "unlock" and method == "POST":
                if not isinstance(body, dict) or not isinstance(body.get("reason"), str):
                    return _error(400, "解封已封存作季须在请求体提供审计理由 reason")
                return _json_response(store.unlock_season(season_id, reason=body["reason"]))
            if tail[2] == "locks" and method == "GET":
                return _json_response({"locks": store.list_season_lock_snapshots(season_id)})

        if len(tail) == 4 and tail[0] == "seasons" and tail[2] == "environment" and tail[3] == "sync" and method == "POST":
            season_id = _valid_id(tail[1])
            if not season_id:
                return _error(404, "作季不存在")
            if body is not None and not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            force = bool(body.get("force", False)) if isinstance(body, dict) else False
            store = SQLiteStore()
            with store.adb.read_tx() as conn:
                if conn is None:
                    return _error(404, "作季不存在")
                s_row = conn.execute("SELECT status FROM seasons WHERE id = ? AND status != 'voided'", (season_id,)).fetchone()
                if s_row is None:
                    return _error(404, "作季不存在")
                if s_row["status"] in ("locked", "archived"):
                    return _error(409, "作季已结季封存或归档，禁止重同步环境参考数据")
            env_sync.sync_season_now(store.adb, season_id, force=force)
            with store.adb.read_tx() as conn:
                return _json_response(env_sync.get_season_environment(conn, season_id))

        if method == "POST" and tail == ["pending", "assign"]:
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            unknown = set(body) - {
                "record_ids", "plot_id", "create_plot_name", "area_mu",
                "season_id", "season_label", "crop_type", "wheat_type", "event_ids",
            }
            if unknown:
                return _error(400, f"包含未知字段：{', '.join(sorted(unknown))}")
            store = SQLiteStore()
            return _json_response(
                store.assign_pending_records(
                    record_ids=body.get("record_ids") or [],
                    plot_id=body.get("plot_id"),
                    create_plot_name=body.get("create_plot_name"),
                    area_mu=body.get("area_mu"),
                    season_id=body.get("season_id"),
                    season_label=body.get("season_label"),
                    crop_type=body.get("crop_type"),
                    wheat_type=body.get("wheat_type"),
                    event_ids=body.get("event_ids"),
                )
            )

        if method == "POST" and tail == ["pending", "delete"]:
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            unknown = set(body) - {"record_ids", "event_ids"}
            if unknown:
                return _error(400, f"包含未知字段：{', '.join(sorted(unknown))}")
            store = SQLiteStore()
            return _json_response(
                store.delete_pending_records(
                    record_ids=body.get("record_ids") or [],
                    event_ids=body.get("event_ids"),
                )
            )

        if method == "POST" and tail == ["events"]:
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            expected = body.get("expected_version")
            if expected is not None and (type(expected) is not int or expected < 0):
                return _error(400, "expected_version 必须是非负整数")
            store = SQLiteStore()
            return _json_response(
                store.upsert_event_manual(
                    plot_id=body.get("plot_id"),
                    season_id=body.get("season_id"),
                    patch=body,
                    expected_version=expected,
                )
            )

        if len(tail) == 4 and tail[0] == "records" and tail[2] == "events":
            rid = _valid_id(tail[1])
            eid = tail[3]
            if not rid or not eid:
                return _error(404, "农事事件不存在")
            store = SQLiteStore()
            if method == "PATCH":
                if not isinstance(body, dict):
                    return _error(400, "请求体必须是 JSON 对象")
                expected = body.get("expected_version")
                if expected is not None and (type(expected) is not int or expected < 0):
                    return _error(400, "expected_version 必须是非负整数")
                return _json_response(
                    store.upsert_event_manual(
                        record_id=rid,
                        event_id=eid,
                        patch=body,
                        expected_version=expected,
                    )
                )
            if method == "DELETE":
                expected = None
                if isinstance(body, dict) and "expected_version" in body and body["expected_version"] is not None:
                    expected = body["expected_version"]
                    if type(expected) is not int or expected < 0:
                        return _error(400, "expected_version 必须是非负整数")
                elif "expected_version" in values:
                    try:
                        expected = int(values["expected_version"][0])
                    except (TypeError, ValueError):
                        return _error(400, "expected_version 必须是非负整数")
                return _json_response(store.delete_event_manual(rid, eid, expected_version=expected))

        if method != "GET":
            return _error(404, "接口不存在；请在聊天中使用农事 Skill。")

        if tail == ["capabilities"]:
            sid = values.get("session_id", [None])[0]
            config = get_session_config(sid) if sid else None
            if sid and config is None:
                return _error(404, "对话不存在")
            active_names = get_active_tool_names()
            ready = {"AgriRead", "AgriPreview"} <= active_names
            spatial_ready = {"ParcelInspect", "ParcelImportPreview", "ParcelEditPreview", "ParcelCommit", "ParcelExport"} <= active_names
            model = bool(config and config.get("model"))
            capabilities = [
                {
                    "id": "structured_record",
                    "name": "农事 Skill 记录",
                    "available": ready,
                    "description": "内置 Skill 提取、校验和预览；明确确认后写入范式化 SQLite。",
                },
                {
                    "id": "spatial_parcels",
                    "name": "受控田块空间治理",
                    "available": spatial_ready,
                    "description": "不可变田块几何版本、WGS-84 椭球测地校验、四口径对账与三轨 GIS 双向交换。",
                },
                {
                    "id": "text_extraction",
                    "name": "通用 Agent 对话",
                    "available": ready and model,
                    "description": "由当前对话模型调度内置农事与空间 Skill；未配置模型时不可自动提取。",
                },
                *AttachmentStore.capabilities(config),
            ]
            return _json_response({"capabilities": capabilities, "skills": _skill_summaries(), "mcp_status": _mcp_connection_status()})

        if tail not in (["context"], ["records"]) and not (len(tail) in (2, 3) and tail[0] == "records"):
            return _error(404, "接口不存在")
        store = SQLiteStore()
        if tail == ["context"]:
            return _json_response(store.context())
        if tail == ["records"]:
            return _json_response({
                "records": store.list_records(
                    values.get("plot_id", [None])[0],
                    values.get("season_id", [None])[0],
                )
            })
        rid = _valid_id(tail[1])
        if not rid:
            return _error(404, "记录不存在")
        if len(tail) == 2:
            return _json_response(store.get_record(rid))
        if tail[2] == "export":
            return _json_response(
                store.get_record(rid),
                headers=f'Content-Disposition: attachment; filename="agri-record-{rid}.json"\r\n',
            )
        return _error(404, "接口不存在")
    except Exception as exc:
        return _failure(exc)
