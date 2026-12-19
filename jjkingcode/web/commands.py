"""Web command metadata and dispatch."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Any

from jjkingcode.tools.command_output import collect_output
from jjkingcode.web.config_policy import safe_session_config, validate_command_updates


@dataclass
class CommandContext:
    state: Any
    config: dict
    session: Any = None

    def update(self, values: dict) -> None:
        validate_command_updates(values)
        if self.session is not None:
            self.session.update_config(values)
        else:
            self.config.update(values)

    def safe_config(self) -> dict:
        if self.session is not None:
            return self.session.get_safe_config()
        return safe_session_config(self.config)


@dataclass(frozen=True)
class CommandResult:
    output: str = ""
    clear_history: bool = False
    skill: Any = None
    skill_args: str = ""
    display_command: str | None = None
    prompt_to_run: str | None = None


# Per-subcommand help shown by /help and the browser completion menu.
_TASK_SUBCOMMANDS = {
    "create": "新建任务：<标题>",
    "get": "查看任务详情：<编号>",
    "start": "标记为进行中：<编号>",
    "done": "标记为已完成：<编号>",
    "cancel": "标记为已取消：<编号>",
    "delete": "删除任务：<编号>",
    "clear": "删除全部任务",
}
_SUBCOMMANDS = {
    "plan": {
        "exit": "退出规划模式并恢复原权限",
        "approve": "批准当前计划并开始执行",
    },
    "goal": {
        "pause": "暂停自动推进",
        "resume": "恢复自动推进",
        "done": "标记目标已完成",
        "clear": "清除当前会话目标",
    },
    "export": {
        "md": "下载 Markdown 对话记录",
        "zip": "下载包含对话与运行日志的 ZIP 归档",
    },
    "permissions": {
        "plan": "只读规划：禁止改文件和跑脚本",
        "manual": "手动确认：读写和命令都先询问",
        "auto": "自动判断：安全操作直接执行，其余询问",
        "accept-edits": "自动写文件：运行非只读命令前询问",
        "accept-all": "完全放行：高危与强制确认项除外",
        "clear": "清空本次运行时的临时授权",
        "allow": "保存授权签名到当前会话：<签名…>",
        "allow-bash": "记住一条 Bash 命令（保存到会话）：<命令>",
        "allow-bash-session": "记住一条 Bash 命令（仅本次运行时）：<命令>",
        "forget": "删除已保存的授权签名：<签名…> 或 all",
    },
    "thinking": {"on": "开启深度思考", "off": "关闭深度思考"},
    "memory": {"consolidate": "把本会话中值得保留的内容写入记忆"},
    "mcp": {
        "list": "列出 MCP 服务与工具",
        "reload": "重新连接全部服务，或指定 <名称>",
        "add": "添加服务：<名称> <命令> [参数…] 或 --transport http|sse <url>",
        "remove": "移除服务：<名称>",
    },
    "plugin": {
        "info": "查看插件详情：<名称>",
        "install": "安装插件：<名称@git地址> [--project]",
        "uninstall": "卸载插件：<名称>",
        "enable": "启用插件：<名称>",
        "disable": "停用插件：<名称>",
        "disable-all": "停用全部插件",
        "update": "更新插件：<名称>",
    },
    "tasks": _TASK_SUBCOMMANDS,
}
# Free-form argument hints for commands whose arguments are not a fixed list.
_ARG_HINTS = {
    "plan": "[任务描述|exit|approve]",
    "btw": "<插问内容>",
    "goal": "[目标描述|pause|resume|done|clear]",
    "model": "[供应商/模型]",
    "config": "[键[=值]]",
    "compact": "[关注点]",
    "memory": "[关键词|consolidate]",
}
# Native Web UI action triggered when invoked without arguments from the browser.
_UI_ACTIONS = {
    "plan": "open_workbench:plan",
    "btw": "btw",
    "goal": "open_dialog:goal",
    "context": "open_dialog:context",
    "clear": "confirm:clear",
    "export": "download:export",
    "config": "open_settings:basic",
    "mcp": "open_settings:mcp",
    "plugin": "open_settings:plugins",
    "memory": "open_settings:memory",
    "tasks": "open_workbench:tasks",
    "skills": "open_workbench:skills",
}
# Groups used by /help and the browser completion menu, in display order.
CATEGORY_ORDER = ("对话与上下文", "模型与模式", "扩展与管理")
_CATEGORIES = {
    "help": "对话与上下文", "btw": "对话与上下文", "clear": "对话与上下文",
    "context": "对话与上下文", "compact": "对话与上下文", "status": "对话与上下文",
    "export": "对话与上下文",
    "model": "模型与模式", "thinking": "模型与模式", "permissions": "模型与模式",
    "plan": "模型与模式", "goal": "模型与模式",
    "skills": "扩展与管理", "memory": "扩展与管理", "mcp": "扩展与管理",
    "plugin": "扩展与管理", "agents": "扩展与管理", "tasks": "扩展与管理",
    "config": "扩展与管理",
}


def _subs(name: str) -> tuple:
    return tuple(_SUBCOMMANDS.get(name, {}))


# Keep one catalog for dispatch, help, the model prompt and the browser.
_CORE = {
    "help": ("help", "显示可用命令", ()),
    "plan": ("plan", "进入只读规划模式并生成执行计划", _subs("plan")),
    "btw": ("btw", "轻量侧问（不污染主对话、运行中也可问）", ()),
    "goal": ("goal", "设定或管理长任务目标与有界自动推进", _subs("goal")),
    "clear": ("clear", "清空当前会话", ()),
    "reset": ("clear", "清空当前会话", ()),
    "context": ("context", "查看上下文用量与占比", ()),
    "compact": ("compact", "压缩当前会话上下文", ()),
    "status": ("status", "查看当前会话状态", ()),
    "export": ("export", "导出当前会话（Markdown / ZIP）", _subs("export")),
    "model": ("model", "查看或切换模型", ()),
    "config": ("config", "打开设置面板或修改会话配置", ()),
    "thinking": ("thinking", "切换深度思考", _subs("thinking")),
    "permissions": ("permissions", "管理当前会话工具权限", _subs("permissions")),
    "skills": ("skills", "打开技能中心或列出可用 Skill", ()),
    "memory": ("memory", "打开记忆管理或搜索记忆", _subs("memory")),
    "agents": ("agents", "查看子代理任务", ()),
    "mcp": ("mcp", "打开 MCP 管理面板或操作 MCP 服务", _subs("mcp")),
    "plugin": ("plugin", "打开插件管理面板或操作插件", _subs("plugin")),
    "tasks": ("tasks", "打开任务清单面板或管理任务", _subs("tasks")),
    "task": ("tasks", "打开任务清单面板或管理任务", _subs("tasks")),
}


def _handler(name: str):
    def invoke(args, state, config, *, session=None):
        module = import_module("jjkingcode.web.command_handlers")
        return getattr(module, "command_" + name)(args, CommandContext(state, config, session))
    return invoke


def core_commands() -> dict:
    return {name: _handler(spec[0]) for name, spec in _CORE.items()}


def commands(config: dict | None = None) -> dict:
    return core_commands()


def command_meta(config: dict | None = None) -> dict:
    return {
        name: (description, list(subcommands))
        for name, (_, description, subcommands) in _CORE.items()
    }


def command_catalog(config: dict | None = None) -> list[dict]:
    """Browser completion metadata: descriptions, subcommand help, aliases, hints and Web UI actions."""
    items = []
    for name, (description, subcommands) in sorted(command_meta(config).items()):
        spec = _CORE.get(name)
        key = spec[0] if spec else name
        details = _SUBCOMMANDS.get(key, {})
        hint = _ARG_HINTS.get(key, "")
        items.append({
            "name": name,
            "description": description,
            "subcommands": list(subcommands),
            "subcommand_details": [{"name": sub, "description": details.get(sub, "")}
                                   for sub in subcommands],
            "argument_hint": hint,
            "takes_args": bool(subcommands) or bool(hint),
            "alias_of": key if spec and key != name else None,
            "ui_action": _UI_ACTIONS.get(key),
            "category": _CATEGORIES.get(key, ""),
            "category_order": (CATEGORY_ORDER.index(_CATEGORIES[key])
                               if key in _CATEGORIES else len(CATEGORY_ORDER)),
        })
    return items


def subcommand_help(name: str) -> dict:
    spec = _CORE.get(name)
    return dict(_SUBCOMMANDS.get(spec[0] if spec else name, {}))


def execute(line: str, state, config: dict, *, session=None) -> CommandResult:
    parts = line.removeprefix("/").split(None, 1)
    if not line.startswith("/") or not parts:
        return CommandResult("请输入有效的Web命令，使用 /help 查看。")
    name, args = parts[0].lower(), parts[1].strip() if len(parts) > 1 else ""
    config["_command_surface"] = "web"
    available = commands(config)
    handler = available.get(name)
    if handler is None:
        from jjkingcode.skill import find_skill
        skill = find_skill(line)
        if skill is not None:
            return CommandResult(skill=skill, skill_args=args)
        return CommandResult(f"未知命令 /{name}。使用 /help 查看当前Web能力。")
    with collect_output() as output:
        result = handler(args, state, config, session=session)
    result = result if isinstance(result, CommandResult) else CommandResult()
    return CommandResult(
        output="".join(output).strip() or result.output,
        clear_history=result.clear_history,
        skill=result.skill,
        skill_args=result.skill_args,
        display_command=result.display_command,
        prompt_to_run=result.prompt_to_run,
    )
