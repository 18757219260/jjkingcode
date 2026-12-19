"""Web command operations using the existing runtime and domain services.

Command output is rendered as Markdown in the chat, so handlers emit tables,
lists and fenced blocks instead of terminal-style line dumps (single newlines
collapse into one paragraph in Markdown).
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from jjkingcode.tools.command_output import emit
from jjkingcode.web.commands import CommandContext, CommandResult, subcommand_help


# ── Markdown helpers ──────────────────────────────────────────────────────

def _cell(value) -> str:
    text = "" if value is None else str(value)
    return " ".join(text.replace("\\", "\\\\").replace("|", "\\|").split())


def _code(value) -> str:
    text = " ".join(str(value).split())
    if not text:
        return ""
    fence = "``" if "`" in text else "`"
    return f"{fence}{text}{fence}"


def _table(headers: list[str], rows: list[list]) -> None:
    emit("| " + " | ".join(headers) + " |")
    emit("|" + "|".join(" --- " for _ in headers) + "|")
    for row in rows:
        emit("| " + " | ".join(_cell(value) for value in row) + " |")
    emit()


def _clip(text, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _usage(text: str) -> None:
    emit(f"用法：{_code(text)}")


_GOAL_STATUS = {"active": "推进中", "paused": "已暂停", "completed": "已完成", "complete": "已完成"}
_TASK_STATUS = {"pending": "待办", "in_progress": "进行中", "completed": "已完成", "cancelled": "已取消"}
_SCOPE_LABELS = {"user": "用户", "project": "项目", "builtin": "内置", "external": "外部"}


# ── Commands ──────────────────────────────────────────────────────────────

def _help_args(item: dict) -> str:
    if item["argument_hint"]:
        return item["argument_hint"]
    subs = item["subcommands"]
    if not subs:
        return ""
    shown = "|".join(subs[:4])
    return f"[{shown}|…]" if len(subs) > 4 else f"[{shown}]"


def command_help(_args: str, ctx: CommandContext):
    from jjkingcode.web.commands import CATEGORY_ORDER, command_catalog
    catalog = command_catalog(ctx.config)
    aliases: dict[str, list[str]] = {}
    groups: dict[str, list[dict]] = {}
    for item in catalog:
        if item["alias_of"]:
            aliases.setdefault(item["alias_of"], []).append("/" + item["name"])
        else:
            groups.setdefault(item.get("category") or "其他", []).append(item)
    # A list wraps cleanly in the narrow chat column; a 3-column table broke words mid-phrase.
    emit("### 可用命令")
    for category in [*CATEGORY_ORDER, *(name for name in groups if name not in CATEGORY_ORDER)]:
        if not groups.get(category):
            continue
        emit(f"#### {category}")
        for item in groups[category]:
            line = f"- {_code('/' + item['name'])} {' '.join(item['description'].split())}"
            if aliases.get(item["name"]):
                line += "（别名 " + "、".join(_code(alias) for alias in aliases[item["name"]]) + "）"
            args = _help_args(item)
            if args:
                line += f" · {_code(args)}"
            emit(line)
        emit()
    emit("在输入框键入 `/` 可搜索命令；选中后按 Enter 直接执行，按 Tab 只补全。")


def command_clear(_args: str, _ctx: CommandContext):
    return CommandResult("Conversation cleared.", clear_history=True)


def _active_tool_schemas(config: dict) -> list:
    from jjkingcode.tools.registry import get_tool_schemas

    tool_schemas = get_tool_schemas(
        disabled_tools=config.get("disabled_tools") or (),
        config=config,
    )
    allowed = config.get("_allowed_tools")
    if isinstance(allowed, (list, tuple, set, frozenset)):
        allowed_set = set(allowed)
        tool_schemas = [s for s in tool_schemas if s.get("name") in allowed_set]
    return tool_schemas


def build_context_summary(state, config: dict) -> dict:
    """Compute structured context token usage and budget breakdown for Web UI and /context."""
    from jjkingcode.core.compaction import context_budget_summary, estimate_tokens
    from jjkingcode.common import context
    from jjkingcode.memory import get_memory_context
    from jjkingcode.prompts import pick_base_prompt
    from jjkingcode.core.providers import detect_provider
    from jjkingcode.skill import load_skills

    model = config.get("model", "")
    provider = detect_provider(model) if model else ""

    def estimate(text: str) -> int:
        return estimate_tokens([{"role": "system", "content": text}]) if text else 0

    base_prompt = pick_base_prompt(provider, model)
    env_block = context._render_env_block(config)
    cmd_block = context._render_commands_block(config)
    memory_text = get_memory_context(config=config)
    project_root = config.get("_worktree_cwd") or config.get("_project_root")
    skills_text = "\n".join(
        f"{skill.name}: {skill.description} {' '.join(skill.triggers or [])}"
        for skill in load_skills(project_root=project_root)
    )
    tool_schemas = _active_tool_schemas(config)
    actual_system_prompt = config.get("_system_prompt")
    if not actual_system_prompt:
        parts = [base_prompt, env_block, cmd_block, memory_text, skills_text]
        actual_system_prompt = "\n\n".join(p for p in parts if p)

    summary = context_budget_summary(
        state,
        config,
        system_prompt=actual_system_prompt,
        tool_schemas=tool_schemas,
    )
    limit = summary["limit"]
    system_parts = estimate(base_prompt) + estimate(env_block) + estimate(cmd_block)
    categories = [
        {"key": "system", "label": "系统提示词", "tokens": system_parts},
        {"key": "tools", "label": "工具定义", "tokens": summary["tools_tokens"]},
        {"key": "memory", "label": "记忆", "tokens": estimate(memory_text)},
        {"key": "skills", "label": "Skills", "tokens": estimate(skills_text)},
        {"key": "messages", "label": "对话消息", "tokens": summary["messages_tokens"]},
    ]
    for item in categories:
        item["ratio"] = (item["tokens"] / limit) if limit else None
    used = summary["prompt_tokens"]
    return {
        "model": model,
        "provider": provider,
        "prompt_tokens": used,
        "limit": limit,
        "ratio": (used / limit) if limit else None,
        "calibrated": bool(summary["calibrated"]),
        "reserve": summary["reserve"],
        "safety": summary["safety"],
        "threshold": summary["threshold"],
        "free_space": summary["free_space"],
        "categories": categories,
    }


def command_context(_args: str, ctx: CommandContext):
    data = build_context_summary(ctx.state, ctx.config)
    limit = data["limit"]
    used = data["prompt_tokens"]
    calib_note = "（已按真实用量校准）" if data["calibrated"] else "（估算）"
    emit(f"### 上下文用量 · {_code(data['model'])}")
    if limit:
        emit(f"**{used:,} / {limit:,}** Token，{data['ratio']:.1%}{calib_note}")
    else:
        emit(f"**{used:,}** Token{calib_note}；上下文上限未知")
    emit()
    _table(["类别", "Token", "占比"], [
        [c["label"], f"{c['tokens']:,}", f"{c['ratio']:.1%}" if c["ratio"] is not None else "—"]
        for c in data["categories"]
    ])
    if limit:
        _table(["预算项", "Token"], [
            ["输出预留", f"{data['reserve']:,}"],
            ["安全余量", f"{data['safety']:,}"],
            ["自动压缩阈值", f"{data['threshold']:,}"],
            ["剩余空间", f"{data['free_space']:,}"],
        ])


def command_plan(args: str, ctx: CommandContext):
    from jjkingcode.common.plan import enter_plan_mode, exit_plan_mode, get_plan_path
    arg = args.strip()
    lower = arg.lower()
    if lower in {"exit", "off", "cancel"}:
        if ctx.config.get("permission_mode") != "plan":
            emit("当前未处于只读规划模式。")
            return
        prev, _content = exit_plan_mode(ctx.config)
        ctx.update({"permission_mode": prev})
        emit(f"已退出规划模式，权限恢复为 {_code(prev)}。")
        return
    if lower == "approve":
        if ctx.config.get("permission_mode") == "plan":
            prev, content = exit_plan_mode(ctx.config)
            ctx.update({"permission_mode": prev})
        else:
            plan_path = get_plan_path(ctx.config)
            content = plan_path.read_text(encoding="utf-8").strip() if plan_path.is_file() else ""
        if not content:
            emit("当前会话尚未生成执行计划。")
            return
        return CommandResult(
            output="已批准执行计划，正在恢复权限并开始实施。",
            prompt_to_run="请严格按照已批准的执行计划开始实施，并在完成后完成验证。",
        )
    enter_plan_mode(ctx.config, arg)
    ctx.update({"permission_mode": "plan"})
    if arg:
        return CommandResult(
            output="已进入只读规划模式，正在生成执行计划。",
            prompt_to_run=(
                f"请针对以下需求进行只读调研，并将清晰可执行的实施计划写入计划文件，"
                f"完成后给出简要摘要并等待我在「执行计划」面板批准：\n\n{arg}"
            ),
        )
    emit("已进入**只读规划模式**（`plan`）。你可以在右侧工作台「时间线 → 执行计划」审阅计划并点击批准。")


def command_btw(args: str, ctx: CommandContext):
    question = args.strip()
    if not question:
        _usage("/btw <快速插问内容>")
        return
    if ctx.session is None:
        emit("请在 Web 会话中使用 `/btw <问题>` 发起侧问。")
        return
    reply = ctx.session.ask_btw(question)
    emit(reply.get("answer") or "（无回复）")


def command_goal(args: str, ctx: CommandContext):
    if ctx.session is None:
        emit("请在 Web 会话中使用 `/goal` 管理长任务目标。")
        return
    arg = args.strip()
    lower = arg.lower()
    if not arg:
        goal = ctx.session.get_goal()
        if not goal:
            emit("当前会话尚未设定长任务目标。用法：`/goal <目标描述>`")
            return
        _table(["项目", "值"], [
            ["目标", goal["text"]],
            ["状态", _GOAL_STATUS.get(goal["status"], goal["status"])],
            ["自动推进", f"{goal['auto_turns_used']} / {goal['max_auto_turns']} 轮"],
        ])
        return
    if lower in {"pause", "resume", "done", "complete"}:
        action = "complete" if lower == "done" else lower
        goal = ctx.session.update_goal_status(action)
        if not goal:
            emit("当前会话没有活动目标。")
            return
        emit(f"目标状态已更新为：{_GOAL_STATUS.get(goal['status'], goal['status'])}。")
        return
    if lower == "clear":
        ctx.session.clear_goal()
        emit("已清除当前会话目标。")
        return
    goal = ctx.session.set_goal(arg)
    return CommandResult(
        output=f"已设定会话目标（自动推进上限 {goal['max_auto_turns']} 轮）：{goal['text']}",
        prompt_to_run=f"请围绕当前会话目标开始推进并逐步验收：\n\n{goal['text']}",
    )


def command_compact(args: str, ctx: CommandContext):
    from jjkingcode.core.compaction import manual_compact
    _success, message = manual_compact(ctx.state, ctx.config, focus=args.strip())
    if message == "Not enough messages to compact.":
        message = "当前对话消息较少，暂无需压缩。"
    emit(message)


def command_status(_args: str, ctx: CommandContext):
    from jjkingcode import VERSION
    from jjkingcode.core.compaction import context_budget_summary
    from jjkingcode.core.providers import detect_provider
    model = ctx.config.get("model", "unknown")
    tool_schemas = _active_tool_schemas(ctx.config)
    summary = context_budget_summary(
        ctx.state,
        ctx.config,
        system_prompt=ctx.config.get("_system_prompt"),
        tool_schemas=tool_schemas,
    )
    used, limit = summary["prompt_tokens"], summary["limit"]
    if limit:
        context_text = f"~{used:,} / {limit:,}（{used / limit:.0%}）"
    else:
        context_text = f"~{used:,} / 未知"
    rows = [
        ("版本", _cell(VERSION)),
        ("模型", f"{_code(model)}（{_cell(detect_provider(model))}）"),
        ("权限模式", _code(ctx.config.get("permission_mode", "auto"))),
        ("会话", _code(ctx.config.get("_session_id", "N/A"))),
        ("轮次", _cell(getattr(ctx.state, "turn_count", 0))),
        ("消息数", _cell(len(getattr(ctx.state, "messages", [])))),
        ("累计输入", f"~{getattr(ctx.state, 'total_input_tokens', 0):,} Token"),
        ("累计输出", f"~{getattr(ctx.state, 'total_output_tokens', 0):,} Token"),
        ("上下文", _cell(context_text)),
    ]
    if limit:
        rows.append(("自动压缩阈值", f"{summary['threshold']:,}"))
    emit("### 会话状态")
    emit("| 项目 | 值 |")
    emit("| --- | --- |")
    for label, value in rows:
        emit(f"| {label} | {value} |")


def command_export(args: str, ctx: CommandContext):
    if ctx.session is None:
        emit("请使用当前Web会话的导出入口。")
        return
    sid = quote(ctx.session.session_id, safe="")
    raw_fmt = args.strip().lower()
    fmt = "zip" if raw_fmt == "zip" else "md"
    if raw_fmt and raw_fmt not in {"md", "zip"}:
        emit("Web 端仅支持 `md` 或 `zip` 浏览器下载（已忽略多余参数），请使用下方默认链接：")
        emit()
    suffix = "?format=zip" if fmt == "zip" else ""
    label = "下载当前会话 ZIP 归档" if fmt == "zip" else "下载当前会话 Markdown"
    emit(f"[{label}](/api/sessions/{sid}/export{suffix})")
    emit()
    emit("导出遵循当前工作台权限，不会写入服务器任意路径。")


def _configured_providers(ctx: CommandContext) -> set[str]:
    try:
        keys = ctx.safe_config().get("api_keys_configured") or {}
    except Exception:
        keys = {}
    return {provider for provider, configured in keys.items() if configured}


def command_model(args: str, ctx: CommandContext):
    from jjkingcode.core.providers import PROVIDERS, detect_provider
    model = args.strip()
    configured = _configured_providers(ctx)
    if not model:
        current = ctx.config.get("model", "")
        current_provider = detect_provider(current) if current else ""
        emit(f"**当前模型**：{_code(current) or '未设置'}（{current_provider or '未知供应商'}）")
        emit()
        rows = []
        for name, provider in PROVIDERS.items():
            models = provider.get("models", [])
            if models and (name in configured or name == current_provider):
                rows.append((name, models))
        if rows:
            emit("| 供应商 | 可选模型 |")
            emit("| --- | --- |")
            for name, models in rows:
                names = []
                for item in models:
                    full = item if item.startswith(f"{name}/") else f"{name}/{item}"
                    label = _code(full.split("/", 1)[1])
                    names.append(f"**{label}**" if full == current else label)
                emit(f"| {_cell(name)} | {'、'.join(names)} |")
            emit()
        else:
            emit("尚未配置任何供应商密钥，请在设置中添加。")
            emit()
        emit("在输入框键入 `/model ` 可从已配置模型中直接选择；也可输入 `/model 供应商/模型`。"
             "`/model ollama` 列出本地 Ollama 模型。")
        return
    if model == "ollama":
        from jjkingcode.core.providers import DEFAULT_OLLAMA_BASE_URL, list_ollama_models
        models = list_ollama_models(ctx.config.get("ollama_base_url", DEFAULT_OLLAMA_BASE_URL))
        if models:
            emit("**本地 Ollama 模型**")
            emit()
            for item in models:
                emit(f"- {_code('ollama/' + item if not item.startswith('ollama/') else item)}")
        else:
            emit("未发现本地 Ollama 模型。")
        return
    if "/" not in model and ":" in model:
        provider, rest = model.split(":", 1)
        if provider in PROVIDERS:
            model = provider + "/" + rest
    if model.lower() in PROVIDERS and PROVIDERS[model.lower()].get("models"):
        model = PROVIDERS[model.lower()]["models"][0]
    from jjkingcode.core.providers import _explicit_provider_for_model
    if _explicit_provider_for_model(model) is None:
        emit(f"未识别的模型或供应商：{_code(model)}。")
        emit()
        emit("请使用 `/model 供应商/模型` 格式（例如 `/model deepseek/deepseek-flash`），或输入 `/model` 查看可选列表。")
        return
    try:
        ctx.update({"model": model})
    except ValueError as exc:
        emit(f"切换模型失败：{exc}")
        return
    provider = detect_provider(model)
    emit(f"已切换模型：{_code(model)}（{provider}）")
    if configured and provider not in configured and PROVIDERS.get(provider, {}).get("api_key_env"):
        emit()
        emit(f"注意：供应商 {_code(provider)} 尚未配置密钥，发送消息前请在设置中添加。")


def command_config(args: str, ctx: CommandContext):
    if not args:
        emit("### 会话配置")
        emit("```json")
        emit(json.dumps(ctx.safe_config(), ensure_ascii=False, indent=2))
        emit("```")
        emit("修改：`/config 键=值`（值按 JSON 解析，失败时按字符串）。密钥请使用设置面板。")
        return
    key, separator, raw = args.partition("=")
    key = key.strip()
    safe = ctx.safe_config()
    from jjkingcode.web.api import _SECRET_KEYS, _WRITABLE_CONFIG_KEYS
    readable = key in safe
    writable = key in _WRITABLE_CONFIG_KEYS - _SECRET_KEYS
    if (separator and not writable) or (not separator and not readable):
        return CommandResult("此字段不可通过命令访问；密钥请使用网页设置面板。",
                             display_command="/config [受限字段]")
    if not separator:
        current = safe[key]
        value = current if isinstance(current, str) else json.dumps(current, ensure_ascii=False, indent=2)
        if "\n" in value:
            emit(f"{_code(key)} =")
            emit("```json")
            emit(value)
            emit("```")
        else:
            emit(f"{_code(key)} = {_code(value)}")
        return
    raw = raw.strip()
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    try:
        ctx.update({key: value})
    except ValueError as exc:
        emit(f"设置 {_code(key)} 失败：{exc}")
        return
    emit(f"已设置 {_code(key)} = {_code(json.dumps(value, ensure_ascii=False))}")


def command_thinking(args: str, ctx: CommandContext):
    from jjkingcode.core.providers import detect_provider
    arg = args.strip().lower()
    if arg in {"on", "1", "true", "enable"}:
        enabled = True
    elif arg in {"off", "0", "false", "disable"}:
        enabled = False
    elif not arg:
        current = ctx.config.get("thinking")
        if current is None:
            current = (ctx.config.get("_provider_name") or detect_provider(ctx.config.get("model", ""))) == "deepseek"
        enabled = not current
    else:
        emit(f"无效参数 {_code(arg)}。用法：`/thinking [on|off]`")
        return
    ctx.update({"thinking": bool(enabled)})
    emit("深度思考：**" + ("已开启" if enabled else "已关闭") + "**")


def command_permissions(args: str, ctx: CommandContext):
    from jjkingcode.tools import permissions
    from jjkingcode.core import runtime
    live = runtime.get_ctx(ctx.config)
    arg = args.strip()
    if not arg:
        current = ctx.config.get("permission_mode", "auto")
        help_text = subcommand_help("permissions")
        emit("### 权限模式")
        # Two columns: the mode cell never wraps, so the current marker stays on one line.
        _table(["模式", "说明"], [
            [f"{_code(mode)} ✓ 当前" if mode == current else _code(mode), help_text.get(mode, "")]
            for mode in permissions.PERMISSION_MODES
        ])
        emit(f"本次运行时临时授权：{len(live.approved_sigs)} 条；已保存到会话：{len(permissions.saved_signatures(ctx.config))} 条。")
        emit()
        emit("切换：`/permissions 模式`；清空临时授权：`/permissions clear`。")
        return
    if arg in {"clear", "reset"}:
        count = len(live.approved_sigs)
        live.approved_sigs.clear()
        emit(f"已清空 {count} 条临时授权。")
        return
    words = arg.split(None, 1)
    verb, rest = words[0], words[1] if len(words) == 2 else ''
    if verb in {'allow-bash', 'allow-bash-session'}:
        from jjkingcode.tools.security import bash_grant_signature
        display = f'/permissions {verb} [命令已隐藏]'
        signature = bash_grant_signature(rest)
        if not signature:
            return CommandResult('只能记住一条字面 Bash 命令；组合命令或动态语法请逐条授权或使用一次性审批。',
                                 display_command=display)
        temporary = verb == 'allow-bash-session'
        grants = live.approved_sigs if temporary else permissions.saved_signatures(ctx.config)
        if signature not in grants and len(grants) >= 1000:
            return CommandResult('当前会话的授权数量已达上限，请先清理。', display_command=display)
        grants.add(signature)
        if not temporary:
            ctx.config['always_allow'] = sorted(grants)
            if ctx.session is not None:
                ctx.session.update_config({})
        scope = '仅本次会话运行时' if temporary else '保存到当前 Web 会话'
        return CommandResult(f'已记住 Bash 命令（{scope}）：{_code(signature)}', display_command=display)
    if verb in {"allow", "remember", "forget"}:
        signatures = rest.split()
        if not signatures or len(signatures) > 100 or any(len(value) > 1024 for value in signatures):
            _usage(f"/permissions {verb} <签名> [<签名> ...]")
            return
        saved = permissions.saved_signatures(ctx.config)
        if verb == "forget":
            updated = set() if signatures == ["all"] else saved - set(signatures)
        else:
            if not all(permissions.is_current_grant_signature(key) for key in signatures):
                emit('授权格式无效。Bash 请使用 `/permissions allow-bash` 登记完整命令。')
                return
            updated = saved | set(signatures)
        if len(updated) > 1000:
            emit("当前会话保存的权限签名过多，请先清理。")
            return
        ctx.config["always_allow"] = sorted(updated)
        if ctx.session is not None:
            ctx.session.update_config({})
        emit(f"当前 Web 会话已保存 {len(updated)} 条授权；全局配置未改变。")
        return
    try:
        mode = permissions.normalize_permission_mode(arg)
        ctx.update({"permission_mode": mode})
    except ValueError:
        valid = " / ".join(_code(m) for m in permissions.PERMISSION_MODES)
        emit(f"未知的权限模式 {_code(arg)}。可选模式：{valid}")
        return
    emit(f"权限模式已切换为 {_code(mode)}：{subcommand_help('permissions').get(mode, '')}")


def command_skills(_args: str, ctx: CommandContext):
    from jjkingcode.web.platform_routes import skill_catalog
    # Use the same catalog as the workbench, including availability information.
    skills = skill_catalog(ctx.config)["skills"]
    emit(f"### 可用 Skill（{len(skills)}）")
    if not skills:
        emit("暂无已安装的 Skill。")
        return
    emit("| Skill | 说明 | 状态 |")
    emit("| --- | --- | --- |")
    for skill in skills:
        status = "可用" if skill["available"] else "当前工具配置不可用"
        emit(f"| {_code('/' + skill['name'])} | {_cell(_clip(skill.get('description', ''), 160))} | {status} |")
    emit()
    emit("在输入框键入 `/技能名 任务描述` 即可直接调用。")


def command_memory(args: str, ctx: CommandContext):
    from jjkingcode.memory import search_memory
    from jjkingcode.memory.scan import scan_all_memories, memory_freshness_text, verified_epoch
    if args.strip() == "consolidate":
        from jjkingcode.memory import consolidate_session
        saved = consolidate_session(getattr(ctx.state, "messages", []), ctx.config)
        if saved:
            emit(f"已整理 {len(saved)} 条记忆：")
            emit()
            for name in saved:
                emit(f"- {_code(name)}")
        else:
            emit("没有值得新增保存的内容。")
    elif args.strip():
        results = search_memory(args.strip())
        emit(f"### 记忆搜索：{_cell(args.strip())}（{len(results)} 条）")
        if not results:
            emit("未找到匹配的记忆。")
            return
        for item in results:
            emit(f"- **{_cell(item.name)}** `{item.type}|{item.scope}` — {_cell(item.description)}")
            if item.content:
                emit(f"  > {_clip(item.content, 160)}")
    else:
        headers = scan_all_memories()
        emit(f"### 记忆（{len(headers)}）")
        if not headers:
            emit("暂无记忆。")
            return
        for header in headers:
            stale = " ⚠️ 可能过期" if memory_freshness_text(verified_epoch(header.last_verified, header.created, header.mtime_s)) else ""
            emit(f"- {_code(header.filename)} `{header.type or '?'}|{header.scope}`{stale} — {_cell(header.description or '')}")


def command_agents(_args: str, _ctx: CommandContext):
    try:
        from jjkingcode.multi_agent.tools import get_agent_manager
        tasks = get_agent_manager().list_tasks()
    except ImportError:
        emit("子代理系统未初始化。")
        return
    labels = {"pending": "排队中", "running": "运行中", "completed": "已完成",
              "failed": "失败", "cancelled": "已取消"}
    emit(f"### 子代理任务（{len(tasks)}）")
    if not tasks:
        emit("本进程还没有派出过子代理。")
        return
    emit("| 名称 | 状态 | 轮次 | Token（入/出） | 任务 |")
    emit("| --- | --- | --- | --- | --- |")
    for task in tasks:
        emit(f"| {_code(task.name)} | {labels.get(task.status, task.status)} | {task.turn_count} | "
             f"{task.total_input_tokens:,} / {task.total_output_tokens:,} | {_cell(_clip(task.prompt, 80))} |")


def command_mcp(args: str, _ctx: CommandContext):
    from jjkingcode.mcp_client.client import get_mcp_manager
    from jjkingcode.mcp_client.config import load_mcp_configs, add_server_to_user_config, remove_server_from_user_config
    from jjkingcode.mcp_client.tools import reload_mcp, refresh_server
    parts = args.split()
    sub = parts[0].lower() if parts else "list"
    if sub == "reload":
        if len(parts) > 1:
            error = refresh_server(parts[1])
            if error and "is disabled, not configured, or not approved" in error:
                error = f"未找到已配置的 MCP 服务 `{parts[1]}`（或已停用/未获项目信任）。"
            emit(f"重新连接 {_code(parts[1])} 失败：{error}" if error else f"已重新连接 MCP 服务 {_code(parts[1])}")
        else:
            results = reload_mcp()
            if not results:
                emit("没有已配置的 MCP 服务。")
            for name, error in results.items():
                emit(f"- {_code(name)}：{'❌ ' + str(error) if error else '✅ 已连接'}")
        return
    if sub == "add":
        if len(parts) < 3:
            _usage("/mcp add <名称> <命令> [参数...]  或  /mcp add <名称> --transport http|sse <url>")
            return
        name = parts[1].strip()
        if not name or any(ch in name for ch in ("/", "\\", "\n", "\r", "\x00")):
            emit("MCP 服务名称不能包含斜杠或控制字符。")
            return
        if "--transport" in parts:
            index = parts.index("--transport")
            if index + 2 >= len(parts) or parts[index + 1] not in {"http", "sse"}:
                _usage("/mcp add <名称> --transport http|sse <url>")
                return
            url = parts[index + 2]
            if not url.startswith(("http://", "https://")):
                emit("HTTP/SSE 地址必须以 `http://` 或 `https://` 开头。")
                return
            raw = {"type": parts[index + 1], "url": url}
        else:
            raw = {"type": "stdio", "command": parts[2], "args": parts[3:]}
        add_server_to_user_config(name, raw)
        emit(f"已添加 MCP 服务 {_code(name)}；使用 `/mcp reload` 连接。")
        return
    if sub == "remove":
        if len(parts) != 2:
            _usage("/mcp remove <名称>")
        else:
            removed = remove_server_from_user_config(parts[1])
            if removed:
                try:
                    refresh_server(parts[1])
                except Exception:
                    pass
            emit(f"已移除 MCP 服务 {_code(parts[1])}" if removed else f"未找到服务 {_code(parts[1])}。")
        return
    if sub != "list":
        _usage("/mcp list|reload|add|remove")
        return
    servers = get_mcp_manager().list_servers()
    if not servers:
        emit("已配置 MCP 服务但尚未连接，使用 `/mcp reload`。" if load_mcp_configs() else "没有已配置的 MCP 服务。")
        return
    emit(f"### MCP 服务（{len(servers)}）")
    for server in servers:
        emit(f"- **{_cell(server.status_line())}**")
        for tool in server._tools:
            emit(f"  - {_code(tool.qualified_name)} — {_cell(_clip(tool.description, 120))}")


def command_plugin(args: str, _ctx: CommandContext):
    from jjkingcode.plugin import (
        install_plugin, uninstall_plugin, enable_plugin, disable_plugin,
        disable_all_plugins, update_plugin, list_plugins, get_plugin,
        PluginScope,
    )
    parts = args.split(None, 1)
    sub, rest = (parts[0].lower(), parts[1].strip() if len(parts) > 1 else "") if parts else ("", "")
    if not sub:
        plugins = list_plugins()
        emit(f"### 已安装插件（{len(plugins)}）")
        if not plugins:
            emit("暂无插件。安装：`/plugin install 名称@git地址`。")
            return
        emit("| 插件 | 范围 | 状态 | 说明 |")
        emit("| --- | --- | --- | --- |")
        for plugin in plugins:
            description = plugin.manifest.description if plugin.manifest else ""
            emit(f"| {_code(plugin.name)} | {_SCOPE_LABELS.get(plugin.scope.value, plugin.scope.value)} | "
                 f"{'已启用' if plugin.enabled else '已停用'} | "
                 f"{_cell(_clip(description, 120))} |")
        return
    operations = {"uninstall": uninstall_plugin, "enable": enable_plugin,
                  "disable": disable_plugin, "update": update_plugin}
    from jjkingcode.plugin.loader import sync_plugin_tools
    if sub in operations:
        if not rest:
            _usage(f"/plugin {sub} <名称>")
            return
        _success, message = operations[sub](rest)
        if _success:
            try:
                sync_plugin_tools()
            except Exception:
                pass
        emit(message)
    elif sub == "disable-all":
        _success, message = disable_all_plugins()
        if _success:
            try:
                sync_plugin_tools()
            except Exception:
                pass
        emit(message)
    elif sub == "install":
        if not rest:
            _usage("/plugin install 名称@git地址 [--project]")
            return
        project = " --project" in rest
        _success, message = install_plugin(rest.replace("--project", "").strip(),
                                           scope=PluginScope("project" if project else "user"))
        if _success:
            try:
                sync_plugin_tools()
            except Exception:
                pass
        emit(message)
    elif sub == "info":
        entry = get_plugin(rest) if rest else None
        if entry is None:
            emit("未找到插件。用法：`/plugin info <名称>`")
            return
        rows = [["名称", entry.name], ["范围", _SCOPE_LABELS.get(entry.scope.value, entry.scope.value)],
                ["来源", entry.source],
                ["状态", "已启用" if entry.enabled else "已停用"]]
        if entry.manifest:
            rows += [["版本", entry.manifest.version], ["说明", entry.manifest.description],
                     ["工具", "、".join(entry.manifest.tools or []) or "—"],
                     ["Skills", "、".join(entry.manifest.skills or []) or "—"]]
        _table(["项目", "值"], rows)
    else:
        emit("未知的插件子命令，使用 `/help` 查看。")


def command_tasks(args: str, ctx: CommandContext):
    from jjkingcode.task import list_tasks, get_task, create_task, update_task, delete_task, clear_all_tasks
    from jjkingcode.task.types import TaskStatus
    parts = args.split(None, 1)
    sub, rest = (parts[0].lower(), parts[1].strip() if len(parts) > 1 else "") if parts else ("", "")
    if not sub:
        tasks = list_tasks(config=ctx.config)
        resolved = {task.id for task in tasks if task.status == TaskStatus.COMPLETED}
        emit(f"### 任务（已完成 {len(resolved)} / {len(tasks)}）")
        if not tasks:
            emit("暂无任务。新建：`/tasks create 标题`。")
        for task in tasks:
            emit(f"- {task.one_line(resolved)}")
        return
    if sub == "create":
        if not rest:
            _usage("/tasks create <标题>")
            return
        task = create_task(rest, description="(created via Web command)", config=ctx.config)
        emit(f"已创建任务 #{task.id}：{task.subject}")
    elif sub in {"start", "done", "cancel"}:
        status = {"start": "in_progress", "done": "completed", "cancel": "cancelled"}[sub]
        if not rest:
            _usage(f"/tasks {sub} <编号>")
            return
        task, _fields = update_task(rest, status=status, config=ctx.config)
        emit(f"任务 #{rest} → {_TASK_STATUS.get(status, status)}" if task else f"未找到任务 #{rest}。")
    elif sub == "delete":
        removed = delete_task(rest, config=ctx.config) if rest else False
        emit(f"已删除任务 #{rest}。" if removed else "未找到任务。用法：`/tasks delete <编号>`")
    elif sub == "get":
        task = get_task(rest, config=ctx.config) if rest else None
        if task is None:
            emit("未找到任务。用法：`/tasks get <编号>`")
            return
        desc = task.description
        if desc in {"(created via Web command)", "(created via Web UI)"}:
            desc = "—"
        emit(f"### #{task.id} {_cell(task.subject)}")
        _table(["项目", "值"], [
            ["状态", _TASK_STATUS.get(task.status.value, task.status.value)], ["描述", desc], ["负责人", task.owner or "—"],
            ["进行中描述", task.active_form or "—"], ["被阻塞于", ", ".join(task.blocked_by) or "—"],
            ["阻塞", ", ".join(task.blocks) or "—"], ["元数据", json.dumps(task.metadata, ensure_ascii=False)],
            ["创建时间", task.created_at], ["更新时间", task.updated_at],
        ])
    elif sub == "clear":
        clear_all_tasks(config=ctx.config)
        emit("已删除全部任务。")
    else:
        emit("未知的任务子命令，使用 `/help` 查看。")
