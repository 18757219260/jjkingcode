"""Authenticated HTTP adapters for native skills, observed runs and outputs."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, quote, unquote

from jjkingcode.tools.permissions import PERMISSION_MODES

from jjkingcode.common.media import MediaError
from jjkingcode.skill import loader
from jjkingcode.tools.registry import get_active_tool_names
from . import db
from .responses import RouteResponse, json_response, error, failure, valid_id
from .workspace import Workspace, public_text, TEXT_EDIT_BYTES, SNAPSHOT_BYTES, SNAPSHOT_FILES
from .run_logs import RunLog, LOG_BYTES, PAGE_BYTES
from .run_requests import runtime_catalog
from .frontend_assets import viewer_libraries


_CONTENT_HEADERS = "X-Content-Type-Options: nosniff\r\nCache-Control: private, no-store\r\n"
_HTML_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; sandbox"


def _active_tools(config: dict) -> set[str]:
    active = set(get_active_tool_names(disabled_tools=config.get("disabled_tools")))
    inherited = config.get("_allowed_tools")
    if inherited is not None:
        if not isinstance(inherited, (list, tuple, set, frozenset)) or not all(isinstance(name, str) for name in inherited):
            return set()
        active.intersection_update(inherited)
    return active


def skill_catalog(config: dict) -> dict:
    active = _active_tools(config)
    project_root = config.get("_worktree_cwd") or config.get("_project_root")
    items = []
    for skill in loader.load_skills(project_root=project_root):
        missing = sorted((set(skill.tools) | {"Skill"}) - active)
        items.append({
            "name": public_text(skill.name, 160), "description": public_text(skill.description, 600),
            "source": skill.source, "context": skill.context, "tools": list(skill.tools),
            "argument_hint": public_text(skill.argument_hint, 160),
            "user_invocable": skill.user_invocable,
            "available": skill.user_invocable and not missing,
            "unavailable_tools": missing,
            "readiness": "declared_tools_only",
        })
    return {"skills": items, "profile": "full", "profiles": ["full"],
            "automatic_skill_routing": "Skill" in active,
            "message": "按原生安装目录发现全部 Skill；只核对已声明工具，脚本依赖和模型连接仍由实际执行确认。"}


def selected_skill(name: str, config: dict):
    if not isinstance(name, str) or not name or len(name) > 160:
        raise MediaError("skill_name 必须是已安装技能名称", status=400)
    project_root = config.get("_worktree_cwd") or config.get("_project_root")
    skill = next((item for item in loader.load_skills(project_root=project_root) if item.name == name), None)
    if skill is None:
        raise MediaError("Skill 未安装或已移除，请刷新技能中心", code="skill_not_found", status=404)
    if not skill.user_invocable:
        raise MediaError("此 Skill 不允许用户直接发起", code="skill_not_invocable", status=403)
    active = _active_tools(config)
    missing = sorted((set(skill.tools) | {"Skill"}) - active)
    if missing:
        raise MediaError("当前工具配置不支持此 Skill", code="skill_tools_unavailable", status=409,
                         details={"tools": missing})
    return skill


def _integer(values, key, default, maximum=100000):
    try:
        value = int(values.get(key, [str(default)])[0])
    except (TypeError, ValueError) as exc:
        raise MediaError(f"{key} 必须是非负整数", status=400) from exc
    if not 0 <= value <= maximum:
        raise MediaError(f"{key} 超出允许范围", status=400)
    return value


def route(method: str, path: str, query: str, body: object, uid: int, *,
          get_session_config, base_config: dict, cancel_run, run_action=None) -> RouteResponse:
    method = method.upper()
    values = parse_qs(query)
    parts = path.rstrip("/").split("/")
    try:
        sid = values.get("session_id", [None])[0]
        config = get_session_config(uid, sid) if sid else base_config
        if sid and config is None:
            return error(404, "对话不存在")
        if parts == ["", "api", "skills"] and method == "GET":
            return json_response(skill_catalog(config or {}))
        if parts == ["", "api", "platform", "commands"] and method == "GET":
            from jjkingcode.web.commands import command_meta
            meta = command_meta(config or {}, "web")
            return json_response({
                "commands": [
                    {"name": name, "description": desc, "subcommands": list(subs)}
                    for name, (desc, subs) in sorted(meta.items())
                ]
            })
        if parts == ["", "api", "platform", "capabilities"] and method == "GET":
            from jjkingcode.tools.bwrap import execution_status
            execution = execution_status()
            catalog = skill_catalog(config or {})
            return json_response({
                "skills_count": len(catalog["skills"]), "profile": catalog["profile"],
                "profiles": catalog["profiles"], "permission_modes": list(PERMISSION_MODES),
                "automatic_skill_routing": catalog["automatic_skill_routing"],
                "viewer_libraries": viewer_libraries(),
                "viewers": ["table", "text", "json", "image", "html", "chart", "geojson", "download"],
                "workspace": {"text_edit_max_bytes": TEXT_EDIT_BYTES, "snapshot_max_bytes": SNAPSHOT_BYTES,
                              "snapshot_max_files": SNAPSHOT_FILES, "log_max_bytes": LOG_BYTES,
                              "log_page_bytes": PAGE_BYTES, "runtimes": runtime_catalog(),
                              "script_execution": "Bash" in _active_tools(config or {})
                                  and (config or {}).get("shell_policy") != "deny"
                                  and (config or {}).get("permission_mode") != "plan"
                                  and execution["mode"] != "invalid"
                                  and (execution["mode"] != "bwrap" or execution["bwrap_configured"])},
                "execution": {"trusted_users_only": True, **execution},
                "agri_records": any(item["name"] == "agri-structed" for item in catalog["skills"]),
            })
        if parts == ["", "api", "runs"] and method == "GET":
            return json_response({"runs": db.repo.list_runs(uid, sid,
                limit=_integer(values, "limit", 50, 100), offset=_integer(values, "offset", 0))})
        if parts == ["", "api", "artifacts"] and method == "GET":
            rid = values.get("run_id", [None])[0]
            if rid is not None:
                Workspace().owned_run(uid, rid)
            pid = values.get('project_id', [None])[0]
            scope_key = values.get('scope_key', [None])[0]
            if scope_key is not None and not pid:
                return error(400, '按业务范围查找工件时必须指定项目')
            if pid and not db.repo.get_project(pid):
                return error(404, '项目不存在')
            if scope_key is not None:
                from .artifact_protocol import ScopeKey
                from pydantic import TypeAdapter, ValidationError
                try:
                    scope_key = TypeAdapter(ScopeKey).validate_python(scope_key)
                except ValidationError:
                    return error(400, '工件范围键格式不正确')
            return json_response({"artifacts": db.repo.list_artifacts(uid, session_id=sid, run_id=rid,
                project_id=pid, scope_key=scope_key,
                limit=_integer(values, "limit", 50, 100), offset=_integer(values, "offset", 0))})
        if len(parts) in (4, 5) and parts[:3] == ["", "api", "runs"]:
            rid = valid_id(parts[3])
            if not rid:
                return error(404, "任务不存在")
            workspace = Workspace()
            if len(parts) == 4 and method == "GET":
                return json_response(workspace.get_run(uid, rid, after=_integer(values, "after", 0)))
            run = workspace.owned_run(uid, rid)
            action = parts[4] if len(parts) == 5 else ""
            file_path = values.get("path", [""])[0]
            if action == "files" and method == "GET":
                return json_response(workspace.list_files(uid, rid, file_path))
            if action == "file" and method == "GET":
                download = values.get("download", ["0"])[0] == "1"
                result = workspace.read_file(uid, rid, file_path, binary=download)
                if download:
                    filename = quote(Path(result["path"]).name, safe="")
                    return RouteResponse(200, "application/octet-stream", result["data"],
                        _CONTENT_HEADERS + f"Content-Disposition: attachment; filename*=UTF-8''{filename}\r\n")
                return json_response(result)
            if action == "file" and method == "PUT":
                if not isinstance(body, dict) or set(body) != {"path", "text", "sha256"}:
                    return error(400, "保存只接受 path、text 和 sha256；新建须明确 sha256=null")
                return json_response(workspace.save_file(uid, rid, body["path"], body["text"], body["sha256"]))
            if action == "publish" and method == "POST":
                if not isinstance(body, dict) or not {"path", "sha256"} <= set(body) or set(body) - {"path", "sha256", "title"}:
                    return error(400, "发布只接受文件路径、版本和可选标题")
                if not isinstance(body.get("title", ""), str) or len(body.get("title", "")) > 200:
                    return error(400, "标题须为不超过200字符的文本")
                return json_response(workspace.publish_file(uid, rid, body["path"], body["sha256"], body.get("title", "")))
            if action == "logs" and method == "GET":
                return json_response(RunLog(workspace, uid, rid).read(_integer(values, "cursor", 0, LOG_BYTES)))
            if action in {"execute", "retry"} and method == "POST":
                if run_action is None:
                    return error(503, "任务执行入口不可用")
                if not isinstance(body, dict):
                    return error(400, "执行请求须为JSON对象")
                return json_response(run_action(uid, run["session_id"], rid, action, body))
            if action == "cancel" and method == "POST":
                if not isinstance(body, dict) or body:
                    return error(400, "取消只接受空对象；任务归属由服务端确认")
                if not cancel_run(uid, run["session_id"], rid):
                    return error(409, "此任务已结束或不再是当前活动任务")
                return json_response({"stopping": True, "run_id": rid})
            return error(404, "接口不存在")
        if len(parts) in (4, 5) and parts[:3] == ["", "api", "artifacts"]:
            aid = valid_id(parts[3])
            if not aid:
                return error(404, "工件不存在")
            workspace = Workspace()
            action = unquote(parts[4]) if len(parts) == 5 else ''
            if action == 'review':
                if method == 'GET':
                    from .workbook_review import WorkbookReview
                    sheet, cell = (values.get(name, [None])[0] for name in ('sheet', 'cell'))
                    if not sheet or len(sheet) > 31:
                        return error(400, '请指定工作表')
                    return json_response(WorkbookReview(workspace).read(uid, aid, sheet, cell))
                if method == 'POST' and run_action is not None and isinstance(body, dict):
                    artifact = workspace.artifact(uid, aid)
                    return json_response(run_action(uid, artifact['session_id'], aid, 'review', body))
                return error(400, '无效的工作簿审阅操作')
            if method != 'GET':
                return error(404, '工件不存在')
            if not action:
                return json_response(workspace.artifact(uid, aid))
            if action == "download":
                item = workspace.artifact(uid, aid, read=True)
                filename = quote(item["filename"], safe="")
                return RouteResponse(
                    200,
                    "application/octet-stream",
                    item["data"],
                    _CONTENT_HEADERS + f"Content-Disposition: attachment; filename*=UTF-8''{filename}\r\n",
                )
            if action != "content":
                return error(404, "接口不存在")
            metadata = workspace.artifact(uid, aid)
            kind = metadata["kind"]
            if kind not in {"image", "html"}:
                return error(415, "此类型不提供内嵌内容，请使用预览或下载")
            from jjkingcode.tools.documents import MAX_DOCUMENT_BYTES
            from .artifact_preview import PREVIEW_BYTES, static_report
            limit = PREVIEW_BYTES if kind == "html" else MAX_DOCUMENT_BYTES
            if metadata["size_bytes"] > limit:
                return error(413, "文件超过安全内容预览上限")
            data = workspace.artifact(uid, aid, read=True)["data"]
            if kind == "html":
                return RouteResponse(200, "text/html; charset=utf-8", static_report(data),
                    _CONTENT_HEADERS + f"Content-Security-Policy: {_HTML_CSP}\r\n")
            from jjkingcode.tools.file import normalize_image
            return RouteResponse(200, "image/png", normalize_image(data), _CONTENT_HEADERS)
        return error(404, "接口不存在")
    except Exception as exc:
        return failure(exc)
