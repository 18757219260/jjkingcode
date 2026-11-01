"""Web command metadata and dispatch, independent of terminal presentation."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Any

from jjkingcode.tools.command_output import collect_output
from jjkingcode.common.features import disabled_command_message, optional_command_meta, optional_commands


@dataclass
class CommandContext:
    state: Any
    config: dict
    session: Any = None

    def update(self, values: dict) -> None:
        from jjkingcode.web.api import _SECRET_KEYS, _WRITABLE_CONFIG_KEYS
        invalid = set(values) - (_WRITABLE_CONFIG_KEYS - _SECRET_KEYS)
        if invalid:
            raise ValueError("此配置请使用网页设置面板，或不是可写的会话配置。")
        if self.session is not None:
            self.session.update_config(values)
        else:
            self.config.update(values)

    def safe_config(self) -> dict:
        if self.session is not None:
            return self.session.get_safe_config()
        from jjkingcode.web.api import _SAFE_CONFIG_KEYS
        return {key: value for key, value in self.config.items() if key in _SAFE_CONFIG_KEYS}


@dataclass(frozen=True)
class CommandResult:
    output: str = ""
    clear_history: bool = False
    skill: Any = None
    skill_args: str = ""
    display_command: str | None = None


# Keep one catalog for dispatch, help, the model prompt and the browser.
_CORE = {
    "help": ("help", "显示可用命令", ()),
    "clear": ("clear", "清空当前会话", ()),
    "reset": ("clear", "清空当前会话", ()),
    "context": ("context", "查看上下文估算", ()),
    "cost": ("cost", "查看用量和估算费用", ()),
    "compact": ("compact", "压缩当前会话上下文", ()),
    "status": ("status", "查看当前会话状态", ()),
    "history": ("history", "查看当前Web会话历史", ()),
    "export": ("export", "下载当前Web会话", ()),
    "model": ("model", "查看或切换模型", ()),
    "config": ("config", "查看或修改会话配置", ()),
    "verbose": ("verbose", "切换详细输出", ()),
    "thinking": ("thinking", "切换深度思考", ()),
    "permissions": ("permissions", "管理当前会话工具权限", ("auto", "accept-edits", "accept-all", "manual", "plan", "clear", "allow", "forget")),
    "skills": ("skills", "列出可用Skill", ()),
    "memory": ("memory", "查看或搜索记忆", ("consolidate",)),
    "agents": ("agents", "查看后台Agent", ()),
    "mcp": ("mcp", "管理MCP服务", ("reload", "add", "remove", "list")),
    "plugin": ("plugin", "管理插件", ("install", "uninstall", "enable", "disable", "disable-all", "update", "recommend", "info")),
    "tasks": ("tasks", "管理任务", ("create", "delete", "get", "clear", "start", "done", "cancel")),
    "task": ("tasks", "管理任务", ("create", "delete", "get", "clear", "start", "done", "cancel")),
}
_RETIRED = {
    "copy": "请使用网页消息的复制按钮。",
    "image": "请使用对话中的图片或附件入口。",
    "img": "请使用对话中的图片或附件入口。",
    "voice": "请使用对话中的网页语音输入。",
    "save": "Web会话自动保存到当前账号；需要文件时使用会话导出。",
    "search": "旧终端文件会话搜索已退役；本轮未新增Web全文搜索。",
}


def _handler(name: str):
    def invoke(args, state, config, *, session=None):
        module = import_module("jjkingcode.web.command_handlers")
        return getattr(module, "command_" + name)(args, CommandContext(state, config, session))
    return invoke


def core_commands() -> dict:
    return {name: _handler(spec[0]) for name, spec in _CORE.items()}


def commands(config: dict | None = None) -> dict:
    return {**core_commands(), **optional_commands(config, "web")}


def command_meta(config: dict | None = None, surface: str = "web") -> dict:
    if surface != "web":
        return {}
    meta = {name: (description, list(subcommands))
            for name, (_, description, subcommands) in _CORE.items()}
    meta.update(optional_command_meta(config, "web"))
    return meta


def execute(line: str, state, config: dict, *, session=None) -> CommandResult:
    parts = line.removeprefix("/").split(None, 1)
    if not line.startswith("/") or not parts:
        return CommandResult("请输入有效的Web命令，使用 /help 查看。")
    name, args = parts[0].lower(), parts[1].strip() if len(parts) > 1 else ""
    config["_command_surface"] = "web"
    message = disabled_command_message(name, config, "web")
    if message:
        return CommandResult(message)
    available = commands(config)
    handler = available.get(name)
    if handler is None:
        from jjkingcode.skill import find_skill
        skill = find_skill(line)
        if skill is not None:
            return CommandResult(skill=skill, skill_args=args)
        return CommandResult(_RETIRED.get(name, f"未知命令 /{name}。使用 /help 查看当前Web能力。"))
    with collect_output() as output:
        if name in _CORE:
            result = handler(args, state, config, session=session)
        else:
            result = handler(args, state, config)
    result = result if isinstance(result, CommandResult) else CommandResult()
    return CommandResult(output="".join(output).strip() or result.output,
                         clear_history=result.clear_history, skill=result.skill,
                         skill_args=result.skill_args, display_command=result.display_command)
