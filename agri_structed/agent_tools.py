"""agri structed 的三个工具；身份、附件来源与逐次用户确认由宿主绑定。"""
from __future__ import annotations

import copy
import datetime as dt
import threading
from collections import OrderedDict

from .field_state import field_value
from .storage import SQLiteStore, encode, record_payload
from .validation import RecordError


_lock = threading.RLock()
_previews: OrderedDict[tuple, dict] = OrderedDict()
_latest: dict[tuple, str] = {}
_committed: set[tuple] = set()
_attachment_sources = None


def _identity(config):
    uid, sid = config.get("_authenticated_user_id"), config.get("_session_id")
    if config.get("_command_surface") != "web" or isinstance(uid, bool) or not isinstance(uid, (str, int)) or not str(uid) or not isinstance(sid, str) or not sid:
        raise RecordError("缺少服务端认证的用户/会话上下文。", code="invalid_identity", status=403)
    return str(uid), sid


def _check_keys(params, allowed):
    if not isinstance(params, dict) or set(params) - allowed:
        raise RecordError("工具参数包含未知字段；不能自行指定用户身份。", code="invalid_payload")


def _lookup(params, config):
    uid, sid = _identity(config)
    identifier = params.get("preview_id")
    if not isinstance(identifier, str):
        raise RecordError("请提供预览编号", code="preview_not_found", status=404)
    key = (uid, sid, identifier)
    with _lock:
        preview = _previews.get(key)
        if preview is None:
            raise RecordError("预览不存在或进程已重启，请重新预览", code="preview_not_found", status=404)
        if _latest.get((uid, sid)) != identifier:
            raise RecordError("已有更新的预览，请核对最新版本", code="preview_changed", status=409)
        return key, copy.deepcopy(preview)


def _prepare(params, config):
    _check_keys(params, {"data", "context", "plot_id", "season_id", "record_id", "field_meta", "attachment_ids", "raw_inputs", "start_new"})
    uid, sid = _identity(config)
    if not isinstance(params.get("start_new", False), bool):
        raise RecordError("start_new 必须为布尔值")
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
    with _lock:
        previous_key = (uid, sid, _latest.get((uid, sid)))
        previous = copy.deepcopy(_previews.get(previous_key)) if previous_key not in _committed else None
    if params.get("start_new") or params.get("record_id") or previous and (
        dt.datetime.fromisoformat(previous["expires_at"]) <= dt.datetime.now(dt.timezone.utc)
        or any(key in previous["context"] and previous["context"][key] != value for key, value in requested_context.items())
        or params.get("plot_id") and previous.get("plot_id") != params["plot_id"]
        or params.get("season_id") and previous.get("season_id") != params["season_id"]
    ):
        previous = None
    context = {**(previous["context"] if previous else {}), **requested_context}
    inherited_sources = previous["sources"] if previous else []
    inherited_inputs = previous["raw_inputs"] if previous else []
    inputs = params.get("raw_inputs", data.get("raw_inputs", []))
    if not isinstance(inputs, list) or any(not isinstance(value, str) for value in inputs):
        raise RecordError("raw_inputs 必须为文本数组")
    data["raw_inputs"] = [*inherited_inputs, *inputs]
    supplied_sources = [*data.get("sources", []), *data["record"].get("metadata", {}).get("sources", [])]
    if any(not isinstance(source, dict) or source.get("attachment_id") or source.get("kind") in {"attachment", "transcript"} for source in supplied_sources):
        raise RecordError("附件来源由服务端核对；请通过 attachment_ids 引用附件")
    ids = params.get("attachment_ids", [])
    if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids):
        raise RecordError("附件编号必须为文本数组")
    turn_ids = config.get("_attachment_ids", [])
    ids = list(dict.fromkeys([*turn_ids, *ids, *[source["attachment_id"] for source in inherited_sources if source.get("attachment_id")]]))
    if len(ids) > 5:
        raise RecordError("单次最多引用5个附件")
    sources = [*inherited_sources, *supplied_sources]
    if ids:
        if _attachment_sources is None:
            raise RecordError("附件功能尚未就绪", code="attachment_not_ready", status=503)
        verified, attachment_inputs = _attachment_sources(uid, sid, ids)
        if config.get("_attachment_sources") and [source for source in verified if source.get("attachment_id") in turn_ids] != config["_attachment_sources"]:
            raise RecordError("本轮附件文字已变化，请重新核对", code="attachment_changed", status=409)
        for source in inherited_sources:
            if source.get("attachment_id") and not any(source.get(key) is not None for key in ("page", "sheet", "start_seconds", "end_seconds")):
                if not any(item.get("attachment_id") == source["attachment_id"] and item.get("raw") == source.get("raw") for item in verified):
                    raise RecordError("前轮附件文字已变化，请重新核对", code="attachment_changed", status=409)
        sources.extend(verified)
        data["raw_inputs"].extend(attachment_inputs)
    data["sources"] = list({encode({key: value for key, value in source.items() if key != "id"}): source for source in sources}.values())
    data["record"].setdefault("metadata", {}).pop("sources", None)
    if len(encode(data)) > 128 * 1024:
        raise RecordError("预览输入过大，请拆分记录", code="input_too_large", status=413)
    preview = SQLiteStore().preview(uid, sid, data, context=context,
        plot_id=params.get("plot_id") or (previous.get("plot_id") if previous else None),
        season_id=params.get("season_id") or (previous.get("season_id") if previous else None),
        record_id=params.get("record_id"), base_preview=previous)
    key = (uid, sid, preview["id"])
    with _lock:
        now = dt.datetime.now(dt.timezone.utc)
        for old_key, value in list(_previews.items()):
            if dt.datetime.fromisoformat(value["expires_at"]) <= now:
                _previews.pop(old_key)
                _committed.discard(old_key)
                if _latest.get(old_key[:2]) == old_key[2]:
                    _latest.pop(old_key[:2], None)
        _previews[key] = copy.deepcopy(preview)
        _latest[(uid, sid)] = preview["id"]
        while len(_previews) > 256:
            old_key, _ = _previews.popitem(last=False)
            _committed.discard(old_key)
            if _latest.get(old_key[:2]) == old_key[2]:
                _latest.pop(old_key[:2], None)
    return {"preview_id": preview["id"], **{key: preview[key] for key in (
        "status", "can_save", "save_mode", "markdown", "questions", "missing_fields", "warnings",
        "unknown_fields", "possible_duplicates", "base_version", "calculated")}}


def _commit(params, config):
    _check_keys(params, {"preview_id", "acknowledge_warnings", "allow_duplicate"})
    proof = config.get("_tool_confirmation")
    if not isinstance(proof, dict) or proof.get("name") != "AgriCommit" or proof.get("input") != params:
        raise RecordError("提交必须经过当前聊天的逐次用户确认", code="confirmation_required", status=403)
    for key in ("acknowledge_warnings", "allow_duplicate"):
        if key in params and not isinstance(params[key], bool):
            raise RecordError("确认选项必须为布尔值")
    key, preview = _lookup(params, config)
    result = SQLiteStore().commit(key[0], key[1], preview, confirmed=True,
        acknowledge_warnings=params.get("acknowledge_warnings", bool(preview["warnings"])),
        allow_duplicate=params.get("allow_duplicate", False))
    with _lock:
        _committed.add(key)
    return {"status": "saved", "record_id": result["id"], "plot_id": result.get("plot_id"),
            "season_id": result.get("season_id"), "save_mode": result["record"]["metadata"]["assignment_state"]}


def _read(params, config):
    _check_keys(params, {"action", "record_id", "plot_id", "season_id", "fields"})
    uid, sid = _identity(config)
    store = SQLiteStore()
    action = params.get("action", "records")
    fields = params.get("fields")
    if "fields" in params and (action != "record" or not isinstance(fields, list) or not 1 <= len(fields) <= 16
                               or any(not isinstance(path, str) for path in fields)):
        raise RecordError("fields仅用于单条记录读取，须为1至16个字段路径的数组")
    if action == "context":
        return store.context(uid)
    if action in {"records", "unassigned"}:
        rows = store.list_records(uid, params.get("plot_id"), params.get("season_id"))
        return {"records": [row for row in rows if action != "unassigned" or row["record"]["metadata"]["assignment_state"] == "unassigned"]}
    if action == "record":
        record = store.get_record(uid, params.get("record_id", ""))
        if fields is None:
            return record
        holder = {"result": record}
        return {path: field_value(holder, f"result.{path}") for path in fields}
    if action == "sources":
        return {"sources": [source for source in config.get("_attachment_sources", []) if not any(source.get(key) is not None for key in ("page", "sheet", "start_seconds", "end_seconds"))]}
    if action == "pending":
        with _lock:
            key = (uid, sid, _latest.get((uid, sid)))
            value = _previews.get(key) if key not in _committed else None
            return {"preview": copy.deepcopy(value)}
    raise RecordError("不支持的农事查询类型")


def _description(params, config):
    try:
        _, preview = _lookup(params, config)
        return preview["markdown"] + "\n\n是否按这份预览保存当前事实？未知项保持未知。拒绝不会写入。"
    except RecordError as exc:
        return f"无法提交：{exc.message}。请拒绝并重新预览。"


def _tool(function):
    def invoke(params, config):
        try:
            return encode(function(params, config))
        except RecordError as exc:
            return encode({"status": "error", "error": exc.message, "code": exc.code, "details": exc.details})
        except (ValueError, TypeError) as exc:
            return encode({"status": "error", "error": str(exc), "code": "invalid_payload"})
    return invoke


def register(*, attachment_sources=None):
    from jjkingcode.tools.registry import ToolDef, register_tool
    global _attachment_sources
    _attachment_sources = attachment_sources
    definitions = [
        ("AgriPreview", "Preview an agri structed record without writing. Extract supplied facts, show can_save/save_mode and at most two optional questions. Missing dates or amounts do not block saving. Use event_id with intent=supplement/correct for changes; start_new=true only for a separate record. Stop after returning the preview; outer conversation handles confirmation.", {
            "data": {"type": "object"}, "context": {"type": "object"}, "plot_id": {"type": "string"}, "season_id": {"type": "string"},
            "record_id": {"type": "string", "description": "Existing record to read as context or promote from unassigned storage."},
            "start_new": {"type": "boolean"}, "field_meta": {"type": "object"},
            "attachment_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
            "raw_inputs": {"type": "array", "items": {"type": "string"}}}, ["data"], _prepare),
        ("AgriCommit", "Save the latest AgriPreview after explicit user approval. Only the outer conversation may invoke this, not a Skill sub-run. Optional questions may remain unanswered; unassigned facts are saved separately. Every call requires fresh approval.", {
            "preview_id": {"type": "string"}, "acknowledge_warnings": {"type": "boolean"},
            "allow_duplicate": {"type": "boolean"}}, ["preview_id"], _commit),
        ("AgriRead", "Read the authenticated user's context, records, unassigned records, pending preview or verified attachment sources. Ownership is provided by the server, never by tool arguments. For a large single record, request fields (e.g. record.extensions, field_meta) to avoid output truncation; the result maps requested paths to values.", {
            "action": {"type": "string", "enum": ["context", "records", "record", "unassigned", "pending", "sources"]},
            "record_id": {"type": "string"}, "plot_id": {"type": "string"}, "season_id": {"type": "string"},
            "fields": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16,
                       "description": "Optional field paths for action=record; returns only these values. Omit for the existing full response."}}, [], _read),
    ]
    for name, description, properties, required, function in definitions:
        register_tool(ToolDef(name=name, schema={"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}},
            func=_tool(function), read_only=name != "AgriCommit", concurrent_safe=False,
            profiles=frozenset({"agri", "full"}), cacheable=False, invalidates_cache=name == "AgriCommit",
            requires_confirmation=name == "AgriCommit", confirmation_description=_description if name == "AgriCommit" else None))
