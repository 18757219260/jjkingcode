"""Native Web management and workflow REST APIs (MCP, Plugins, Memory, Tasks, Context, Plan, Goal)."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field

from jjkingcode.common.media import MediaError
from jjkingcode.web.protocol import Identifier, PublicModel
from .context import owned_chat

router = APIRouter(tags=["management"])


# ── Request models ─────────────────────────────────────────────────────────

class McpAddReq(PublicModel):
    name: str = Field(min_length=1, max_length=120)
    transport: Literal["stdio", "http", "sse"] = "stdio"
    command: str = Field(default="", max_length=512)
    args: list[str] = Field(default_factory=list, max_length=64)
    url: str = Field(default="", max_length=2048)
    headers: dict[str, str] = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)
    connect: bool = True


class McpImportReq(PublicModel):
    raw_json: str = Field(min_length=2, max_length=65536)
    connect: bool = True


class McpReloadReq(PublicModel):
    name: str | None = Field(default=None, max_length=120)


class PluginInstallReq(PublicModel):
    identifier: str = Field(min_length=1, max_length=512)


class MemorySaveReq(PublicModel):
    name: str = Field(min_length=1, max_length=120)
    scope: Literal["user", "project"] = "user"
    content: str = Field(min_length=1, max_length=32768)
    session_id: Identifier | None = None
    original_name: str | None = Field(default=None, max_length=120)
    original_scope: Literal["user", "project"] | None = None


class MemoryConsolidateReq(PublicModel):
    session_id: Identifier


class TaskCreateReq(PublicModel):
    subject: str = Field(min_length=1, max_length=240)
    description: str = Field(default="", max_length=4000)
    active_form: str = Field(default="", max_length=200)
    owner: str = Field(default="", max_length=120)


class TaskUpdateReq(PublicModel):
    subject: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=4000)
    status: Literal["pending", "in_progress", "completed", "cancelled"] | None = None
    active_form: str | None = Field(default=None, max_length=200)
    owner: str | None = Field(default=None, max_length=120)


class CompactReq(PublicModel):
    focus: str = Field(default="", max_length=1000)


class PlanEnterReq(PublicModel):
    task_description: str = Field(default="", max_length=4000)
    start_turn: bool = False


class PlanApproveReq(PublicModel):
    start_execution: bool = True
    prompt: str = Field(default="", max_length=4000)


class PlanReviseReq(PublicModel):
    feedback: str = Field(min_length=1, max_length=4000)


class GoalSetReq(PublicModel):
    text: str = Field(min_length=1, max_length=2000)
    max_auto_turns: int = Field(default=5, ge=1, le=20)
    start_turn: bool = False


class GoalContinueReq(PublicModel):
    extra_turns: int = Field(default=5, ge=1, le=20)
    start_turn: bool = True


# ── Helpers ────────────────────────────────────────────────────────────────

def _session_scope_config(chat) -> dict:
    return {
        **(chat.config or {}),
        "_session_id": chat.session_id,
        "_worktree_cwd": chat.project_path,
        "_project_root": chat.project_path,
    }


def _serialize_plugin(entry) -> dict:
    from jjkingcode.plugin.store import _is_git_url
    manifest = entry.manifest
    return {
        "name": entry.name,
        "scope": entry.scope.value,
        "source": entry.source,
        "is_git": _is_git_url(entry.source or ""),
        "enabled": bool(entry.enabled),
        "install_dir": str(entry.install_dir),
        "version": manifest.version if manifest else "",
        "description": manifest.description if manifest else "",
        "tools": list(manifest.tools or []) if manifest else [],
        "skills": list(manifest.skills or []) if manifest else [],
        "tags": list(manifest.tags or []) if manifest else [],
    }


# ── MCP Management ─────────────────────────────────────────────────────────

@router.get("/api/platform/mcp")
def list_mcp_servers():
    from jjkingcode.mcp_client.client import get_mcp_manager
    from jjkingcode.mcp_client.config import load_mcp_configs

    configs = load_mcp_configs()
    connected = {client.config.name: client for client in get_mcp_manager().list_servers()}
    names = sorted(set(configs) | set(connected))
    items = []
    for name in names:
        cfg = configs.get(name)
        client = connected.get(name)
        transport = (
            client.config.transport.value
            if client is not None
            else (cfg.transport.value if cfg is not None else "stdio")
        )
        command = client.config.command if client is not None else (cfg.command if cfg is not None else "")
        args = list(client.config.args) if client is not None else (list(cfg.args) if cfg is not None else [])
        url = client.config.url if client is not None else (cfg.url if cfg is not None else "")
        state = client.state.value if client is not None else "disconnected"
        tools = [
            {
                "name": t.tool_name,
                "qualified_name": t.qualified_name,
                "description": t.description,
            }
            for t in (client._tools if client is not None else [])
        ]
        items.append({
            "name": name,
            "transport": transport,
            "command": command,
            "args": args,
            "url": url,
            "state": state,
            "error": getattr(client, "_last_error", "") if client is not None else "",
            "tools": tools,
            "status_line": client.status_line() if client is not None else f"{name} (未连接)",
        })
    return {"servers": items}


def _validate_single_line_name(value: str, label: str, *, forbid_spaces: bool = False) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise HTTPException(400, f"{label}不能为空")
    if any(ch in cleaned for ch in ("/", "\\", "\n", "\r", "\x00")):
        raise HTTPException(400, f"{label}不能包含斜杠（/、\\）或控制字符")
    if forbid_spaces and any(ch.isspace() for ch in cleaned):
        raise HTTPException(400, f"{label}不能包含空格")
    return cleaned


def _sync_plugins_best_effort() -> None:
    try:
        from jjkingcode.plugin.loader import sync_plugin_tools
        sync_plugin_tools()
    except Exception:
        pass


def _build_mcp_raw(
    name: str,
    transport: str,
    *,
    command: str = "",
    args: list[str] | None = None,
    url: str = "",
    headers: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
) -> tuple[str, dict]:
    clean_name = _validate_single_line_name(name, "MCP 服务名称", forbid_spaces=True)
    if transport not in ("stdio", "http", "sse"):
        raise HTTPException(400, f"服务 {clean_name} 的传输方式不支持：{transport}")
    if transport == "stdio":
        clean_cmd = command.strip()
        if not clean_cmd or len(clean_cmd) > 512:
            raise HTTPException(400, f"服务 {clean_name}（stdio）必须填写有效的启动命令")
        arg_list = list(args or [])
        if len(arg_list) > 64 or any(not isinstance(a, str) for a in arg_list):
            raise HTTPException(400, f"服务 {clean_name} 的参数列表无效或超出数量限制")
        raw = {
            "type": "stdio",
            "command": clean_cmd,
            "args": arg_list,
            **({"env": env} if env else {}),
        }
    else:
        clean_url = url.strip()
        if (
            not clean_url.startswith(("http://", "https://"))
            or len(clean_url) > 2048
            or any(ch.isspace() or ord(ch) < 32 for ch in clean_url)
        ):
            raise HTTPException(400, f"服务 {clean_name}（{transport.upper()}）必须填写有效的 http:// 或 https:// 地址")
        raw = {
            "type": transport,
            "url": clean_url,
            **({"headers": headers} if headers else {}),
        }
    return clean_name, raw


def _try_connect_mcp(name: str) -> str:
    try:
        from jjkingcode.mcp_client.tools import refresh_server
        return str(refresh_server(name) or "")
    except Exception as exc:
        return str(exc)


@router.post("/api/platform/mcp")
def add_mcp_server(body: McpAddReq):
    from jjkingcode.mcp_client.config import add_server_to_user_config
    name, raw = _build_mcp_raw(
        body.name,
        body.transport,
        command=body.command,
        args=body.args,
        url=body.url,
        headers=body.headers,
        env=body.env,
    )
    add_server_to_user_config(name, raw)
    connect_error = _try_connect_mcp(name) if body.connect else ""
    return {"ok": True, "name": name, "connect_error": connect_error}


@router.post("/api/platform/mcp/import")
def import_mcp_servers(body: McpImportReq):
    from jjkingcode.mcp_client.config import add_server_to_user_config
    try:
        parsed = json.loads(body.raw_json)
    except ValueError as exc:
        raise HTTPException(400, f"JSON 解析失败：{exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(400, "请粘贴 JSON 对象，例如 {\"mcpServers\": {\"github\": {...}}}")
    entries = parsed["mcpServers"] if isinstance(parsed.get("mcpServers"), dict) else parsed
    if not isinstance(entries, dict) or not entries:
        raise HTTPException(400, "未找到可导入的 MCP 服务配置")
    if len(entries) > 32:
        raise HTTPException(400, "单次最多导入 32 个 MCP 服务")

    prepared: list[tuple[str, dict]] = []
    for raw_name, cfg in entries.items():
        if not isinstance(cfg, dict):
            raise HTTPException(400, f"服务 {raw_name} 的配置必须是 JSON 对象")
        raw_type = cfg.get("type") or cfg.get("transport")
        if raw_type:
            transport = str(raw_type).strip().lower()
        elif cfg.get("url"):
            transport = "http"
        else:
            transport = "stdio"
        headers = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
        env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
        if any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items()):
            raise HTTPException(400, f"服务 {raw_name} 的 headers 键值必须为字符串")
        if any(not isinstance(k, str) or not isinstance(v, str) for k, v in env.items()):
            raise HTTPException(400, f"服务 {raw_name} 的 env 键值必须为字符串")
        args_val = cfg.get("args", [])
        if not isinstance(args_val, list):
            raise HTTPException(400, f"服务 {raw_name} 的 args 必须是字符串数组")
        prepared.append(_build_mcp_raw(
            str(raw_name),
            transport,
            command=str(cfg.get("command") or ""),
            args=args_val,
            url=str(cfg.get("url") or ""),
            headers=headers,
            env=env,
        ))

    imported: list[str] = []
    results: dict[str, str] = {}
    for name, raw in prepared:
        add_server_to_user_config(name, raw)
        imported.append(name)
        if body.connect:
            results[name] = _try_connect_mcp(name)
    return {"ok": True, "imported": imported, "results": results}


@router.delete("/api/platform/mcp/{name}")
def remove_mcp_server(name: str):
    from jjkingcode.mcp_client.config import remove_server_from_user_config
    removed = remove_server_from_user_config(name)
    if not removed:
        raise HTTPException(404, f"未找到用户级 MCP 服务：{name}")
    # Immediately disconnect any live client and unregister its tools so the UI doesn't show a ghost server.
    try:
        from jjkingcode.mcp_client.tools import refresh_server
        refresh_server(name)
    except Exception:
        pass
    return {"ok": True, "name": name}


@router.post("/api/platform/mcp/reload")
def reload_mcp_servers(body: McpReloadReq):
    from jjkingcode.mcp_client.tools import refresh_server, reload_mcp
    if body.name:
        error = refresh_server(body.name)
        return {"ok": not bool(error), "results": {body.name: error or ""}}
    results = reload_mcp()
    return {
        "ok": all(not err for err in results.values()),
        "results": {k: str(v or "") for k, v in results.items()},
    }


# ── Plugin Management ──────────────────────────────────────────────────────

@router.get("/api/platform/plugins")
def list_platform_plugins():
    from jjkingcode.plugin import list_plugins
    installed = [_serialize_plugin(item) for item in list_plugins()]
    return {"plugins": installed}


@router.post("/api/platform/plugins/install")
def install_platform_plugin(body: PluginInstallReq):
    from jjkingcode.plugin import PluginScope, install_plugin
    ok, message = install_plugin(body.identifier.strip(), scope=PluginScope.USER)
    if not ok:
        raise HTTPException(400, message)
    _sync_plugins_best_effort()
    return {"ok": True, "message": message}


@router.post("/api/platform/plugins/disable-all")
def disable_all_platform_plugins():
    from jjkingcode.plugin import disable_all_plugins
    ok, message = disable_all_plugins()
    _sync_plugins_best_effort()
    return {"ok": ok, "message": message}


@router.post("/api/platform/plugins/{name}/{action}")
def operate_platform_plugin(name: str, action: Literal["enable", "disable", "update"]):
    from jjkingcode.plugin import disable_plugin, enable_plugin, update_plugin
    fn = {"enable": enable_plugin, "disable": disable_plugin, "update": update_plugin}[action]
    ok, message = fn(name)
    if not ok:
        raise HTTPException(400, message)
    _sync_plugins_best_effort()
    return {"ok": True, "message": message}


@router.delete("/api/platform/plugins/{name}")
def uninstall_platform_plugin(name: str):
    from jjkingcode.plugin import uninstall_plugin
    ok, message = uninstall_plugin(name)
    if not ok:
        raise HTTPException(404, message)
    _sync_plugins_best_effort()
    return {"ok": True, "message": message}


# ── Memory Management ──────────────────────────────────────────────────────

@router.get("/api/platform/memories")
def list_platform_memories(
    request: Request,
    q: str = Query(default="", max_length=200),
    session_id: Identifier | None = None,
):
    from jjkingcode.memory import search_memory
    from jjkingcode.memory.scan import memory_freshness_text, verified_epoch
    from jjkingcode.memory.store import load_index

    cfg = _session_scope_config(owned_chat(session_id, request)) if session_id else {}
    entries = search_memory(q.strip(), config=cfg) if q.strip() else load_index("all", config=cfg)
    items = []
    for item in entries:
        mtime_s = 0.0
        try:
            if item.file_path:
                mtime_s = Path(item.file_path).stat().st_mtime
        except OSError:
            pass
        stale_note = memory_freshness_text(verified_epoch(item.last_verified, item.created, mtime_s)) or ""
        items.append({
            "name": item.name,
            "scope": item.scope,
            "content": item.content,
            "created": item.created,
            "last_verified": item.last_verified,
            "stale": bool(stale_note),
        })
    return {"memories": items}


@router.post("/api/platform/memories")
def save_platform_memory(body: MemorySaveReq, request: Request):
    from jjkingcode.memory.store import MemoryEntry, delete_memory, load_entries, save_memory
    name = _validate_single_line_name(body.name, "记忆标题")
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "记忆正文内容不能为空")
    cfg = _session_scope_config(owned_chat(body.session_id, request)) if body.session_id else {}
    today = datetime.now().strftime("%Y-%m-%d")

    orig_name = (body.original_name or "").strip() or None
    orig_scope = body.original_scope or body.scope
    lookup_name = orig_name or name
    lookup_scope = orig_scope if orig_name else body.scope
    existing = next((item for item in load_entries(lookup_scope, config=cfg) if item.name == lookup_name), None)

    entry = MemoryEntry(
        name=name,
        description=name,
        type="user",
        content=content,
        scope=body.scope,
        created=(existing.created if existing and existing.created else today),
        last_verified=today,
        source="web_ui",
    )
    save_memory(entry, scope=body.scope, config=cfg)
    if orig_name and (orig_name != name or orig_scope != body.scope):
        delete_memory(orig_name, scope=orig_scope, config=cfg)
    return {"ok": True, "name": entry.name, "scope": entry.scope}


@router.delete("/api/platform/memories/{name}")
def delete_platform_memory(
    name: str,
    request: Request,
    scope: Literal["user", "project"] = Query(default="user"),
    session_id: Identifier | None = None,
):
    from jjkingcode.memory.store import delete_memory
    cfg = _session_scope_config(owned_chat(session_id, request)) if session_id else {}
    delete_memory(name, scope=scope, config=cfg)
    return {"ok": True, "name": name, "scope": scope}


@router.post("/api/platform/memories/consolidate")
def consolidate_platform_memory(body: MemoryConsolidateReq, request: Request):
    from jjkingcode.memory import consolidate_session
    chat = owned_chat(body.session_id, request)
    cfg = _session_scope_config(chat)
    saved = consolidate_session(getattr(chat._agent_state, "messages", []), cfg)
    return {"ok": True, "saved": list(saved or [])}


# ── Session Tasks ──────────────────────────────────────────────────────────

@router.get("/api/sessions/{sid}/tasks")
def get_session_tasks(sid: Identifier, request: Request):
    from jjkingcode.task import list_tasks
    chat = owned_chat(sid, request)
    tasks = list_tasks(config=_session_scope_config(chat))
    return {"tasks": [t.to_dict() for t in tasks]}


@router.post("/api/sessions/{sid}/tasks")
def post_session_task(sid: Identifier, body: TaskCreateReq, request: Request):
    from jjkingcode.task import create_task
    subject = body.subject.strip()
    if not subject:
        raise HTTPException(400, "任务标题不能为空")
    chat = owned_chat(sid, request)
    task = create_task(
        subject,
        description=body.description.strip() or "(created via Web UI)",
        active_form=body.active_form.strip(),
        config=_session_scope_config(chat),
    )
    if body.owner.strip():
        from jjkingcode.task import update_task
        updated, _ = update_task(task.id, owner=body.owner.strip(), config=_session_scope_config(chat))
        if updated is not None:
            task = updated
    return {"task": task.to_dict()}


@router.patch("/api/sessions/{sid}/tasks/{tid}")
def patch_session_task(sid: Identifier, tid: str, body: TaskUpdateReq, request: Request):
    from jjkingcode.task import update_task
    chat = owned_chat(sid, request)
    kwargs = {}
    if body.subject is not None:
        subject = body.subject.strip()
        if not subject:
            raise HTTPException(400, "任务标题不能为空")
        kwargs["subject"] = subject
    if body.description is not None:
        kwargs["description"] = body.description.strip()
    if body.status is not None:
        kwargs["status"] = body.status
    if body.active_form is not None:
        kwargs["active_form"] = body.active_form.strip()
    if body.owner is not None:
        kwargs["owner"] = body.owner.strip()
    task, _fields = update_task(tid, config=_session_scope_config(chat), **kwargs)
    if task is None:
        raise HTTPException(404, f"未找到任务 #{tid}")
    return {"task": task.to_dict()}


@router.delete("/api/sessions/{sid}/tasks/{tid}")
def delete_session_task(sid: Identifier, tid: str, request: Request):
    from jjkingcode.task import delete_task
    chat = owned_chat(sid, request)
    if not delete_task(tid, config=_session_scope_config(chat)):
        raise HTTPException(404, f"未找到任务 #{tid}")
    return {"ok": True, "id": tid}


@router.delete("/api/sessions/{sid}/tasks")
def clear_session_tasks(sid: Identifier, request: Request):
    from jjkingcode.task import clear_all_tasks
    chat = owned_chat(sid, request)
    clear_all_tasks(config=_session_scope_config(chat))
    return {"ok": True}


# ── Context Usage, Compact & Clear ─────────────────────────────────────────

@router.get("/api/sessions/{sid}/context")
def get_session_context(sid: Identifier, request: Request):
    from jjkingcode.web.command_handlers import build_context_summary
    chat = owned_chat(sid, request)
    return build_context_summary(chat._agent_state, _session_scope_config(chat))


@router.post("/api/sessions/{sid}/compact")
def post_session_compact(sid: Identifier, body: CompactReq, request: Request):
    chat = owned_chat(sid, request)
    return chat.compact_context(body.focus)


@router.post("/api/sessions/{sid}/clear")
def post_session_clear(sid: Identifier, request: Request):
    chat = owned_chat(sid, request)
    if not chat.is_idle():
        raise HTTPException(409, "任务运行中，请先停止再清空对话")
    chat.clear_messages()
    return {"ok": True}


# ── Plan Mode Interactive Controls ─────────────────────────────────────────

@router.post("/api/sessions/{sid}/plan/enter")
def post_plan_enter(sid: Identifier, body: PlanEnterReq, request: Request):
    from jjkingcode.common.plan import enter_plan_mode
    chat = owned_chat(sid, request)
    if not chat.is_idle():
        raise HTTPException(409, "任务运行中，请等待结束后再进入规划模式")
    cfg = _session_scope_config(chat)
    path = enter_plan_mode(cfg, body.task_description.strip())
    chat.update_config({"permission_mode": "plan"})
    started = False
    if body.start_turn and body.task_description.strip():
        started = chat.submit_prompt(
            "请针对以下需求进行只读调研，并将清晰可执行的实施计划写入计划文件，"
            f"完成后给出简要摘要并等待我在「执行计划」面板批准：\n\n{body.task_description.strip()}"
        )
    return {"ok": True, "active": True, "plan_path": str(path), "started": started}


@router.post("/api/sessions/{sid}/plan/exit")
def post_plan_exit(sid: Identifier, request: Request):
    from jjkingcode.common.plan import exit_plan_mode
    chat = owned_chat(sid, request)
    if not chat.is_idle():
        raise HTTPException(409, "任务运行中，请先停止后再退出规划模式")
    if chat.config.get("permission_mode") != "plan":
        return {"ok": True, "active": False, "permission_mode": chat.config.get("permission_mode", "auto")}
    prev, _content = exit_plan_mode(_session_scope_config(chat))
    chat.update_config({"permission_mode": prev})
    return {"ok": True, "active": False, "permission_mode": prev}


@router.post("/api/sessions/{sid}/plan/approve")
def post_plan_approve(sid: Identifier, body: PlanApproveReq, request: Request):
    from jjkingcode.common.plan import exit_plan_mode, get_plan_path
    chat = owned_chat(sid, request)
    if not chat.is_idle():
        raise HTTPException(409, "任务运行中，请等待结束后再批准计划")
    cfg = _session_scope_config(chat)
    if chat.config.get("permission_mode") == "plan":
        prev, content = exit_plan_mode(cfg)
        chat.update_config({"permission_mode": prev})
    else:
        prev = chat.config.get("permission_mode", "auto")
        plan_path = get_plan_path(cfg)
        content = plan_path.read_text(encoding="utf-8").strip() if plan_path.is_file() else ""
    if not content:
        raise HTTPException(400, "当前会话尚无可供批准的执行计划")
    started = False
    if body.start_execution:
        exec_prompt = body.prompt.strip() or "我已批准上述执行计划，请按计划开始实施并在完成后验证。"
        started = chat.submit_prompt(exec_prompt)
    return {"ok": True, "permission_mode": prev, "started": started}


@router.post("/api/sessions/{sid}/plan/revise")
def post_plan_revise(sid: Identifier, body: PlanReviseReq, request: Request):
    from jjkingcode.common.plan import enter_plan_mode
    chat = owned_chat(sid, request)
    if not chat.is_idle():
        raise HTTPException(409, "任务运行中，请等待结束后再提交修改意见")
    if chat.config.get("permission_mode") != "plan":
        enter_plan_mode(_session_scope_config(chat))
        chat.update_config({"permission_mode": "plan"})
    started = chat.submit_prompt(f"请根据以下反馈修订执行计划并更新计划文件（暂不执行代码修改）：\n\n{body.feedback.strip()}")
    return {"ok": True, "active": True, "started": started}


# ── Session Goal (/goal) ───────────────────────────────────────────────────

@router.get("/api/sessions/{sid}/goal")
def get_session_goal(sid: Identifier, request: Request):
    chat = owned_chat(sid, request)
    return {"goal": chat.get_goal()}


@router.put("/api/sessions/{sid}/goal")
def put_session_goal(sid: Identifier, body: GoalSetReq, request: Request):
    chat = owned_chat(sid, request)
    try:
        goal = chat.set_goal(body.text, max_auto_turns=body.max_auto_turns)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    started = False
    if body.start_turn and chat.is_idle():
        started = chat.submit_prompt(f"请围绕当前会话目标开始推进并逐步验收：\n\n{goal['text']}")
    return {"goal": goal, "started": started}


@router.post("/api/sessions/{sid}/goal/{action}")
def post_session_goal_action(
    sid: Identifier,
    action: Literal["pause", "resume", "complete", "continue"],
    request: Request,
    body: GoalContinueReq | None = None,
):
    chat = owned_chat(sid, request)
    extra = body.extra_turns if body is not None else 5
    goal = chat.update_goal_status(action, extra_turns=extra)
    if goal is None:
        raise HTTPException(404, "当前会话没有目标")
    started = False
    should_start = (
        action == "continue" and (body.start_turn if body is not None else True)
    ) or (action == "resume" and body is not None and body.start_turn)
    if should_start and chat.is_idle():
        started = chat.submit_prompt(
            f"[继续推进目标] 请继续完成会话目标并验证结果；完成后在回复末尾输出 `[GOAL_COMPLETED]`：\n\n{goal['text']}"
        )
    return {"goal": goal, "started": started}


@router.delete("/api/sessions/{sid}/goal")
def delete_session_goal(sid: Identifier, request: Request):
    chat = owned_chat(sid, request)
    chat.clear_goal()
    return {"ok": True, "goal": None}
