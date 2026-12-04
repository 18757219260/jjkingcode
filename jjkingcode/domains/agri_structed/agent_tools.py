"""agri structed 的三个工具；身份与附件来源由服务端绑定，交互与权限由宿主负责。"""
from __future__ import annotations

import copy
import hmac

from .drafts import DraftStore, expired
from .evidence import LOCATORS, bind_evidence
from .storage import SQLiteStore, encode, record_payload
from .validation import RecordError, field_value


_attachment_sources = None
_attachment_guard = None

_PAYLOAD_KEYS = {"data", "context", "plot_id", "season_id", "record_id", "field_meta",
                 "attachment_ids", "raw_inputs", "start_new"}
_PAYLOAD_PROPERTIES = {
    "data": {"type": "object"},
    "context": {"type": "object"},
    "plot_id": {"type": "string"},
    "season_id": {"type": "string"},
    "record_id": {"type": "string", "description": "Existing record to read as context or promote from unassigned storage."},
    "start_new": {"type": "boolean"},
    "field_meta": {"type": "object"},
    "attachment_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
    "raw_inputs": {"type": "array", "items": {"type": "string"}},
}


def _identity(config):
    uid, sid = config.get("_authenticated_user_id"), config.get("_session_id")
    if config.get("_command_surface") != "web" or isinstance(uid, bool) or not isinstance(uid, (str, int)) or not str(uid) or not isinstance(sid, str) or not sid:
        raise RecordError("缺少服务端认证的用户/会话上下文。", code="invalid_identity", status=403)
    return str(uid), sid


def _check_keys(params, allowed):
    if not isinstance(params, dict) or set(params) - allowed:
        raise RecordError("工具参数包含未知字段；不能自行指定用户身份。", code="invalid_payload")


def _pending(uid, sid, *, current=None):
    preview = current if current is not None else DraftStore().current(uid, sid)
    if preview is None or expired(preview) or SQLiteStore().saved_draft(uid, sid, preview["id"]):
        return None
    return preview


def _receipt(row):
    return {"status": "saved", "record_id": row["id"], "plot_id": row.get("plot_id"),
            "season_id": row.get("season_id"), "save_mode": row["record"]["metadata"]["assignment_state"]}


def draft_review(uid, sid):
    """Read a durable review or its receipt; never expose a continuation token."""
    preview = DraftStore().current(uid, sid)
    if preview is None:
        return None
    saved = SQLiteStore().saved_draft(uid, sid, preview["id"], preview["digest"])
    if saved:
        return {"preview_id": preview["id"], **_receipt(saved)}
    return {"preview_id": preview["id"], "status": "expired" if expired(preview) else "preview",
            **{key: preview[key] for key in ("expires_at", "digest", "markdown", "warnings",
                                             "possible_duplicates", "field_evidence")}}


def confirm_draft(uid, sid, identifier, *, digest=None, acknowledge_warnings=False,
                  allow_duplicate=False):
    """Called only by the approved tool or an explicit owner-bound UI confirmation."""
    if not isinstance(identifier, str) or not identifier:
        raise RecordError("请提供预览编号", code="preview_not_found", status=404)
    store = SQLiteStore()
    with DraftStore(store).locked(uid, sid) as (_, preview):
        saved = store.saved_draft(uid, sid, identifier, digest)
        if saved:
            return _receipt(saved)
        if preview is None:
            raise RecordError("预览不存在", code="preview_not_found", status=404)
        if preview["id"] != identifier or digest is not None and not hmac.compare_digest(preview["digest"], digest):
            raise RecordError("已有更新的预览，请核对最新版本", code="preview_changed", status=409)
        if preview["attachment_versions"] and _attachment_guard is None:
            raise RecordError("附件校验尚未就绪，未保存草稿", code="attachment_not_ready", status=503)
        return _receipt(store.commit(uid, sid, preview, confirmed=True,
            acknowledge_warnings=acknowledge_warnings,
            allow_duplicate=allow_duplicate, attachment_guard=_attachment_guard))


def _build_snapshot(params, config):
    _check_keys(params, _PAYLOAD_KEYS)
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
    current = DraftStore().current(uid, sid)
    previous_id = current["id"] if current is not None else None
    previous = _pending(uid, sid, current=current) if current is not None else None
    if params.get("start_new") or params.get("record_id") or previous and (
        any(key in previous["context"] and previous["context"][key] != value for key, value in requested_context.items())
        or params.get("plot_id") and previous.get("plot_id") != params["plot_id"]
        or params.get("season_id") and previous.get("season_id") != params["season_id"]
    ):
        previous = None
    context = {**(previous["context"] if previous else {}), **requested_context}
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
        verified, attachment_inputs, versions = _attachment_sources(uid, sid, ids)
        if config.get("_attachment_sources") and [source for source in verified if source.get("attachment_id") in turn_ids] != config["_attachment_sources"]:
            raise RecordError("本轮附件文字已变化，请重新核对", code="attachment_changed", status=409)
        if previous and any(versions.get(aid) != version for aid, version in previous["attachment_versions"].items()):
            raise RecordError("前轮附件校对版本已变化；请引用新版并重新生成草稿。", code="attachment_changed", status=409)
        sources.extend(verified)
    data["raw_inputs"] = list(dict.fromkeys([*inherited_inputs, *inputs, *attachment_inputs]))
    data["sources"] = list({encode({key: value for key, value in source.items() if key != "id"}): source for source in sources}.values())
    data["record"].setdefault("metadata", {}).pop("sources", None)
    if len(encode(data)) > 128 * 1024:
        raise RecordError("预览输入过大，请拆分记录", code="input_too_large", status=413)
    preview = SQLiteStore().preview(
        uid, sid, data, context=context,
        plot_id=params.get("plot_id") or (previous.get("plot_id") if previous else None),
        season_id=params.get("season_id") or (previous.get("season_id") if previous else None),
        record_id=params.get("record_id"), base_preview=previous,
    )
    return uid, sid, bind_evidence(preview, verified, versions), previous_id, previous is not None


def _prepare(params, config):
    uid, sid, preview, previous_id, inherited = _build_snapshot(params, config)
    DraftStore().replace(uid, sid, preview, previous_id=previous_id, inherited=inherited)
    return {"preview_id": preview["id"], **{key: preview[key] for key in (
        "status", "can_save", "save_mode", "markdown", "questions", "missing_fields", "warnings",
        "unknown_fields", "possible_duplicates", "base_version", "calculated")}}


def _commit(params, config):
    _check_keys(params, {"preview_id", "acknowledge_warnings", "allow_duplicate"})
    if not isinstance(params.get("preview_id"), str) or not params["preview_id"].strip():
        raise RecordError("请先生成并核对农事预览", code="invalid_payload")
    for key in ("acknowledge_warnings", "allow_duplicate"):
        if key in params and type(params[key]) is not bool:
            raise RecordError("确认选项必须为布尔值")
    uid, sid = _identity(config)
    approval = {"name": "AgriCommit", "input": params}
    if config.get("permission_mode") == "plan" or config.get("_tool_confirmation") != approval:
        raise RecordError("请在草稿卡确认保存，或在宿主审批中确认本次保存请求。",
                          code="confirmation_required", status=403)
    return confirm_draft(uid, sid, params["preview_id"],
                         acknowledge_warnings=params.get("acknowledge_warnings", False),
                         allow_duplicate=params.get("allow_duplicate", False))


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
    if action == "plot_geometry":
        plot_id = params.get("plot_id")
        if not isinstance(plot_id, str) or not plot_id.strip():
            raise RecordError("查询地块边界须提供有效的 plot_id", code="invalid_payload")
        return store.get_plot_geometry(uid, plot_id.strip())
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
        return {"sources": [source for source in config.get("_attachment_sources", []) if not any(source.get(key) is not None for key in LOCATORS)]}
    if action == "pending":
        return {"preview": _pending(uid, sid)}
    raise RecordError("不支持的农事查询类型")


def _tool(function):
    def invoke(params, config):
        try:
            return encode(function(params, config))
        except RecordError as exc:
            return encode({"status": "error", "error": exc.message, "code": exc.code, "details": exc.details})
        except (ValueError, TypeError) as exc:
            return encode({"status": "error", "error": str(exc), "code": "invalid_payload"})
    return invoke


def register(*, attachment_sources=None, attachment_guard=None):
    from jjkingcode.tools.registry import ToolDef, register_tool
    global _attachment_sources, _attachment_guard
    _attachment_sources = attachment_sources
    _attachment_guard = attachment_guard
    definitions = [
        ("AgriPreview", "Create a restart-safe draft without writing a business record. Return can_save/save_mode, warnings, calculated values and at most two optional questions. Preserve verbatim field_meta.raw quotes from the reviewed source for verifiable field evidence. Missing dates or amounts do not block saving. Use event_id with intent=supplement/correct for changes; start_new=true only for a separate record or a new version after attachment conflict.",
         _PAYLOAD_PROPERTIES, ["data"], _prepare),
        ("AgriCommit", "Save a reviewed AgriPreview draft to SQLite by preview_id. Requires explicit host approval for this exact call. Warning and duplicate acknowledgments must reflect the user's decision; version checks always apply.",
         {"preview_id": {"type": "string", "description": "The preview_id obtained from AgriPreview."},
          "acknowledge_warnings": {"type": "boolean", "description": "Set to true to acknowledge warnings after user confirmation."},
          "allow_duplicate": {"type": "boolean", "description": "Set to true if user confirms duplicate entry."}},
         ["preview_id"], _commit),
        ("AgriRead", "Read the authenticated user's context, plot boundary geometry, records, unassigned records, pending preview or verified attachment sources. Ownership is provided by the server, never by tool arguments. For a large single record, request fields (e.g. record.extensions, field_meta) to avoid output truncation; the result maps requested paths to values.", {
            "action": {"type": "string", "enum": ["context", "plot_geometry", "records", "record", "unassigned", "pending", "sources"]},
            "record_id": {"type": "string"}, "plot_id": {"type": "string"}, "season_id": {"type": "string"},
            "fields": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16,
                       "description": "Optional field paths for action=record; returns only these values. Omit for the existing full response."}}, [], _read),
    ]
    for name, description, properties, required, function in definitions:
        register_tool(ToolDef(name=name, schema={"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}},
            func=_tool(function), read_only=name != "AgriCommit", concurrent_safe=(name == "AgriRead"),
            cacheable=False, invalidates_cache=name == "AgriCommit",
            requires_confirmation=name == "AgriCommit"))
