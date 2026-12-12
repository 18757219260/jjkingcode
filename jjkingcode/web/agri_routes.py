"""Web adapter for the built-in farming module and its attachment integration."""
from __future__ import annotations

import re
import sys
from urllib.parse import parse_qs, unquote

from jjkingcode.common.media import MediaError
from jjkingcode.domains.agri_structed import agent_tools
from jjkingcode.domains.agri_structed.storage import SQLiteStore
from jjkingcode.domains.agri_structed.validation import RecordError
from jjkingcode.skill import loader
from jjkingcode.tools.registry import get_active_tool_names
from .attachments import AttachmentStore
from .attachment_routes import get_attachments
from .responses import RouteResponse, json_response as _json_response, error as _error, valid_id as _valid_id, failure as _failure


def register_agri_tools() -> None:
    def sources(uid, sid, identifiers):
        try:
            return get_attachments().review_sources(uid, sid, identifiers)
        except MediaError as exc:
            raise RecordError(exc.message, code=exc.code, status=exc.status, details=exc.details) from exc

    def guard(db, uid, sid, expected):
        try:
            AttachmentStore.guard_sources(db, uid, sid, expected)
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
        if name and re.search(r"agri|农事|农业|水稻|小麦|施肥|灌溉", name + description, re.I):
            items.append({"name": name, "description": description, "status": "available"})
    return {"status": "available" if items else "not_ready", "items": items}


def _mcp_connection_status() -> dict:
    module = sys.modules.get("jjkingcode.mcp_client.tools")
    getter = getattr(module, "get_connect_errors", None) if module else None
    if not callable(getter):
        return {"status": "unknown", "errors_count": None, "message": "未发现可安全读取的缓存状态；本页面不会初始化或连接 MCP。"}
    try:
        errors = getter()
        count = sum(bool(value) for value in errors.values()) if isinstance(errors, dict) else 0
    except Exception:
        return {"status": "unknown", "errors_count": None, "message": "缓存状态读取失败；本页面不会初始化或连接 MCP。"}
    return {"status": "unknown", "errors_count": count, "message": f"连接状态未知；缓存连接错误 {count} 项，不代表已连接。"}


def _draft(method, tail, values, body, uid, get_session_config):
    sid = _valid_id(tail[1])
    config = get_session_config(uid, sid) if sid else None
    if config is None:
        return _error(404, "会话不存在")
    if method == "GET" and len(tail) == 2:
        draft = agent_tools.draft_review(str(uid), sid)
        if draft and draft["status"] == "preview":
            info = {}
            media = get_attachments()
            for evidence in draft["field_evidence"]:
                aid = evidence["attachment_id"]
                if aid not in info:
                    try:
                        info[aid] = media.metadata(str(uid), aid)["attachment"]
                    except MediaError:
                        info[aid] = {}
                evidence["playable"] = (info[aid].get("session_id") == sid and
                    info[aid].get("content_type", "").startswith(("audio/", "video/")))
        return _json_response({"draft": draft})
    if method == "PATCH" and len(tail) == 3:
        if not isinstance(body, dict):
            return _error(400, "请求体必须是 JSON 对象")
        from .platform_routes import _active_tools
        if config.get("permission_mode") == "plan" or "AgriCommit" not in _active_tools(config):
            return _error(403, "当前会话不允许修改农事草稿")
        identifier = _valid_id(tail[2])
        if not identifier:
            return _error(404, "草稿不存在")
        updated = agent_tools.patch_draft(str(uid), sid, identifier, body)
        if updated and updated["status"] == "preview":
            info = {}
            media = get_attachments()
            for evidence in updated["field_evidence"]:
                aid = evidence["attachment_id"]
                if aid not in info:
                    try:
                        info[aid] = media.metadata(str(uid), aid)["attachment"]
                    except MediaError:
                        info[aid] = {}
                evidence["playable"] = (info[aid].get("session_id") == sid and
                    info[aid].get("content_type", "").startswith(("audio/", "video/")))
        return _json_response({"draft": updated})
    if method == "DELETE" and len(tail) == 3:
        identifier = _valid_id(tail[2])
        if not identifier:
            return _error(404, "草稿不存在")
        return _json_response(agent_tools.discard_draft(str(uid), sid, identifier))
    if method == "POST" and len(tail) == 4 and tail[3] == "confirm":
        if not isinstance(body, dict) or set(body) != {"digest", "acknowledge_warnings", "allow_duplicate"} \
                or not isinstance(body["digest"], str) or not re.fullmatch(r"[a-f0-9]{64}", body["digest"]) \
                or type(body["acknowledge_warnings"]) is not bool or type(body["allow_duplicate"]) is not bool:
            return _error(400, "请确认所显示草稿的精确版本及警告选项")
        from .platform_routes import _active_tools
        if config.get("permission_mode") == "plan" or "AgriCommit" not in _active_tools(config):
            return _error(403, "当前会话不允许保存农事记录")
        identifier = _valid_id(tail[2])
        if not identifier:
            return _error(404, "草稿不存在")
        receipt = agent_tools.confirm_draft(str(uid), sid, identifier, **body)
        return _json_response(receipt)
    if method == "GET" and len(tail) == 3 and tail[2] == "evidence":
        aid, version = (values.get(key, [None])[0] for key in ("attachment_id", "version"))
        draft = agent_tools.draft_review(str(uid), sid)
        if not draft or draft["status"] != "preview" or not any(
                source["attachment_id"] == aid and source["attachment_version"] == version
                for source in draft["field_evidence"]):
            return _error(404, "草稿证据不存在或已更新")
        mime, data = get_attachments().review_audio(str(uid), sid, aid, version)
        return RouteResponse(200, mime, data,
                             "Cache-Control: private, no-store\r\nX-Content-Type-Options: nosniff\r\n")
    return _error(404, "接口不存在")


def route(method: str, path: str, query: str, body: object, uid: int, *, get_session_config) -> RouteResponse:
    """The only write is explicit owner confirmation of an immutable draft."""
    parts = path.rstrip("/").split("/")
    method = method.upper()
    if parts[:3] != ["", "api", "agri"]:
        return _error(404, "接口不存在；请在聊天中使用农事 Skill。")
    tail = [unquote(value) for value in parts[3:]]
    values = parse_qs(query)
    try:
        if len(tail) >= 2 and tail[0] == "drafts":
            return _draft(method, tail, values, body, uid, get_session_config)
        if method == "GET" and tail == ["plots", "geometries"]:
            store = SQLiteStore()
            return _json_response(store.list_plot_geometries(str(uid)))
        if method == "POST" and tail == ["plots"]:
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            unknown = set(body) - {"name", "area_mu", "geometry", "geometry_name", "source", "approximate"}
            if unknown:
                return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
            store = SQLiteStore()
            return _json_response(
                store.create_plot(
                    str(uid),
                    name=body.get("name"),
                    area_mu=body.get("area_mu"),
                    geometry=body.get("geometry"),
                    geometry_name=body.get("geometry_name"),
                    source=body.get("source", "map_draw"),
                    approximate=bool(body.get("approximate", False)),
                )
            )
        if len(tail) == 3 and tail[0] == "plots" and tail[2] == "geometries":
            plot_id = _valid_id(tail[1])
            if not plot_id:
                return _error(404, "管理分区不存在")
            if method != "POST":
                return _error(405, "不支持的请求方法")
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            for flag in ("approximate", "apply_area_mu", "fill_empty_area"):
                if flag in body and type(body[flag]) is not bool:
                    return _error(400, f"{flag} 必须为布尔值")
            store = SQLiteStore()
            if "items" in body:
                unknown = set(body) - {"items", "apply_area_mu", "fill_empty_area"}
                if unknown:
                    return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
                return _json_response(
                    store.add_plot_geometries(
                        str(uid),
                        plot_id,
                        items=body["items"],
                        apply_area_mu=body.get("apply_area_mu", False),
                        fill_empty_area=body.get("fill_empty_area", False),
                    )
                )
            if "geometry" not in body:
                return _error(400, "请求体须包含 geometry 对象或 items 数组")
            unknown = set(body) - {"geometry", "name", "source", "approximate", "apply_area_mu", "fill_empty_area"}
            if unknown:
                return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
            return _json_response(
                store.add_plot_geometry(
                    str(uid),
                    plot_id,
                    geometry=body["geometry"],
                    name=body.get("name"),
                    source=body.get("source", "map_draw"),
                    approximate=body.get("approximate", False),
                    apply_area_mu=body.get("apply_area_mu", False),
                    fill_empty_area=body.get("fill_empty_area", False),
                )
            )
        if len(tail) == 4 and tail[0] == "plots" and tail[2] == "geometries":
            plot_id = _valid_id(tail[1])
            geometry_id = _valid_id(tail[3])
            if not plot_id or not geometry_id:
                return _error(404, "地块边界不存在")
            store = SQLiteStore()
            if method == "PATCH":
                if not isinstance(body, dict):
                    return _error(400, "请求体必须是 JSON 对象")
                unknown = set(body) - {"name", "geometry", "source", "approximate"}
                if unknown:
                    return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
                if "approximate" in body and type(body["approximate"]) is not bool:
                    return _error(400, "approximate 必须为布尔值")
                kwargs = {}
                if "name" in body:
                    kwargs["name"] = body["name"]
                if "geometry" in body:
                    kwargs["geometry"] = body["geometry"]
                if "source" in body:
                    kwargs["source"] = body["source"]
                if "approximate" in body:
                    kwargs["approximate"] = body["approximate"]
                return _json_response(store.update_plot_geometry(str(uid), plot_id, geometry_id, **kwargs))
            if method == "DELETE":
                return _json_response(store.delete_plot_geometry(str(uid), plot_id, geometry_id))
            return _error(405, "不支持的请求方法")
        if len(tail) == 3 and tail[0] == "plots" and tail[2] == "geometry":
            plot_id = _valid_id(tail[1])
            if not plot_id:
                return _error(404, "地块不存在")
            store = SQLiteStore()
            if method == "GET":
                return _json_response(store.get_plot_geometry(str(uid), plot_id))
            if method == "PUT":
                if not isinstance(body, dict) or "geometry" not in body:
                    return _error(400, "请求体须包含 geometry 对象")
                unknown = set(body) - {"geometry", "name", "source", "approximate", "apply_area_mu", "fill_empty_area"}
                if unknown:
                    return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
                for flag in ("approximate", "apply_area_mu", "fill_empty_area"):
                    if flag in body and type(body[flag]) is not bool:
                        return _error(400, f"{flag} 必须为布尔值")
                return _json_response(
                    store.set_plot_geometry(
                        str(uid),
                        plot_id,
                        geometry=body["geometry"],
                        name=body.get("name"),
                        source=body.get("source", "map_draw"),
                        approximate=body.get("approximate", False),
                        apply_area_mu=body.get("apply_area_mu", False),
                        fill_empty_area=body.get("fill_empty_area", False),
                    )
                )
            if method == "DELETE":
                return _json_response(store.delete_plot_geometry(str(uid), plot_id))
            return _error(405, "不支持的请求方法")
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
            return _json_response(store.update_plot(str(uid), plot_id, **kwargs))
        if method == "POST" and tail == ["seasons"]:
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            unknown = set(body) - {"plot_id", "label", "crop_type", "wheat_type"}
            if unknown:
                return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
            store = SQLiteStore()
            return _json_response(
                store.create_season(
                    str(uid),
                    plot_id=body.get("plot_id"),
                    label=body.get("label"),
                    crop_type=body.get("crop_type"),
                    wheat_type=body.get("wheat_type"),
                )
            )
        if method == "PATCH" and len(tail) == 2 and tail[0] == "seasons":
            season_id = _valid_id(tail[1])
            if not season_id:
                return _error(404, "作季不存在")
            if not isinstance(body, dict):
                return _error(400, "请求体必须是 JSON 对象")
            unknown = set(body) - {"label", "crop_type", "wheat_type"}
            if unknown:
                return _error(400, f"包含不支持的字段：{', '.join(sorted(unknown))}")
            store = SQLiteStore()
            kwargs = {}
            if "label" in body:
                kwargs["label"] = body["label"]
            if "crop_type" in body:
                kwargs["crop_type"] = body["crop_type"]
            if "wheat_type" in body:
                kwargs["wheat_type"] = body["wheat_type"]
            return _json_response(store.update_season(str(uid), season_id, **kwargs))
        if method == "DELETE" and len(tail) == 2 and tail[0] == "seasons":
            season_id = _valid_id(tail[1])
            if not season_id:
                return _error(404, "作季不存在")
            store = SQLiteStore()
            return _json_response(store.delete_season(str(uid), season_id))
        if method == "DELETE" and len(tail) == 2 and tail[0] == "plots":
            plot_id = _valid_id(tail[1])
            if not plot_id:
                return _error(404, "地块不存在")
            mode = values.get("mode", [None])[0]
            if mode is None and isinstance(body, dict):
                mode = body.get("mode")
            mode_clean = str(mode or "detach").strip()
            store = SQLiteStore()
            return _json_response(store.delete_plot(str(uid), plot_id, mode=mode_clean))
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
                    str(uid),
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
                    str(uid),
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
                    str(uid),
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
                        str(uid),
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
                return _json_response(store.delete_event_manual(str(uid), rid, eid, expected_version=expected))
        if method != "GET":
            return _error(404, "接口不存在；请在聊天中使用农事 Skill。")
        if tail == ["capabilities"]:
            sid = values.get("session_id", [None])[0]
            config = get_session_config(uid, sid) if sid else None
            if sid and config is None:
                return _error(404, "对话不存在")
            ready = {"AgriRead", "AgriPreview", "AgriCommit"} <= get_active_tool_names()
            model = bool(config and config.get("model"))
            capabilities = [
                {"id": "structured_record", "name": "农事 Skill 记录", "available": ready,
                 "description": "内置 Skill 提取、校验和预览；明确确认后写入 SQLite。"},
                {"id": "text_extraction", "name": "通用 Agent 对话", "available": ready and model,
                 "description": "由当前对话模型调度内置农事 Skill；未配置模型时不可自动提取。"},
                *AttachmentStore.capabilities(config),
            ]
            return _json_response({"capabilities": capabilities, "skills": _skill_summaries(), "mcp_status": _mcp_connection_status()})
        if tail not in (["context"], ["records"]) and not (len(tail) in (2, 3) and tail[0] == "records"):
            return _error(404, "接口不存在")
        store = SQLiteStore()
        if tail == ["context"]:
            return _json_response(store.context(str(uid)))
        if tail == ["records"]:
            return _json_response({"records": store.list_records(str(uid), values.get("plot_id", [None])[0], values.get("season_id", [None])[0])})
        rid = _valid_id(tail[1])
        if not rid:
            return _error(404, "记录不存在")
        if len(tail) == 2:
            return _json_response(store.get_record(str(uid), rid))
        if tail[2] == "export":
            return _json_response(store.get_record(str(uid), rid), headers=f'Content-Disposition: attachment; filename="agri-record-{rid}.json"\r\n')
        return _error(404, "接口不存在")
    except Exception as exc:
        return _failure(exc)
