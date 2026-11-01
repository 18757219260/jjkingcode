"""Web command operations using the existing runtime and domain services."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from jjkingcode.tools.command_output import emit
from jjkingcode.web.commands import CommandContext, CommandResult, command_meta


def command_help(_args: str, ctx: CommandContext):
    emit("JjKingCode — Web commands")
    for name, (description, subcommands) in sorted(command_meta(ctx.config).items()):
        suffix = " [" + ", ".join(subcommands) + "]" if subcommands else ""
        emit(f"/{name} — {description}{suffix}")


def command_clear(_args: str, _ctx: CommandContext):
    return CommandResult("Conversation cleared.", clear_history=True)


def command_context(_args: str, ctx: CommandContext):
    from jjkingcode.core.compaction import estimate_tokens, get_context_limit
    from jjkingcode.common import context
    from jjkingcode.memory import get_memory_context
    from jjkingcode.prompts import pick_base_prompt
    from jjkingcode.core.providers import detect_provider
    from jjkingcode.skill import load_skills
    from jjkingcode.tools.registry import get_tool_schemas

    model = ctx.config.get("model", "")
    provider = detect_provider(model) if model else ""
    limit = get_context_limit(model, ctx.config) or 0
    def estimate(text):
        return estimate_tokens([{"role": "system", "content": text}]) if text else 0
    system = (estimate(pick_base_prompt(provider, model))
              + estimate(context._render_env_block(ctx.config))
              + estimate(context._render_commands_block(ctx.config)))
    tools = estimate(json.dumps(get_tool_schemas(ctx.config.get("tool_profile", "standard"),
                                                ctx.config.get("disabled_tools") or ())))
    skills = estimate("\n".join(f"{skill.name}: {skill.description} {' '.join(skill.triggers or [])}"
                                for skill in load_skills()))
    categories = [("System prompt", system), ("System tools", tools),
                  ("Memory files", estimate(get_memory_context())), ("Skills", skills),
                  ("Messages", estimate_tokens(getattr(ctx.state, "messages", [])))]
    used = sum(value for _, value in categories)
    emit(f"Context Usage — {model}")
    emit(f"Estimated tokens: {used:,} / {limit:,}" if limit else f"Estimated tokens: {used:,}; context limit unknown")
    for name, count in categories:
        ratio = f" ({count / limit:.1%})" if limit else ""
        emit(f"{name}: {count:,}{ratio}")
    if limit:
        emit(f"Free space: {max(0, limit - used):,}")


def command_cost(_args: str, ctx: CommandContext):
    from jjkingcode.common.config import calc_cost
    incoming = getattr(ctx.state, "total_input_tokens", 0)
    outgoing = getattr(ctx.state, "total_output_tokens", 0)
    cache_read = getattr(ctx.state, "total_cache_read_tokens", 0)
    cache_write = getattr(ctx.state, "total_cache_write_tokens", 0)
    cost = calc_cost(ctx.config.get("model", ""), incoming, outgoing, cache_read, cache_write)
    emit(f"Input tokens: {incoming:,}\nOutput tokens: {outgoing:,}")
    emit(f"Cache read: {cache_read:,}\nCache write: {cache_write:,}\nEst. cost: ${cost:.4f} USD")


def command_compact(args: str, ctx: CommandContext):
    from jjkingcode.core.compaction import manual_compact
    _success, message = manual_compact(ctx.state, ctx.config, focus=args.strip())
    emit(message)


def command_status(_args: str, ctx: CommandContext):
    from jjkingcode import VERSION
    from jjkingcode.core.compaction import estimate_tokens, get_context_limit
    from jjkingcode.core.providers import detect_provider
    model = ctx.config.get("model", "unknown")
    emit(f"Version: {VERSION}\nModel: {model} ({detect_provider(model)})")
    emit(f"Permissions: {ctx.config.get('permission_mode', 'auto')}")
    emit(f"Session: {ctx.config.get('_session_id', 'N/A')}\nTurns: {getattr(ctx.state, 'turn_count', 0)}")
    emit(f"Messages: {len(getattr(ctx.state, 'messages', []))}")
    emit(f"Tokens: ~{getattr(ctx.state, 'total_input_tokens', 0)} in / ~{getattr(ctx.state, 'total_output_tokens', 0)} out")
    emit(f"Context: ~{estimate_tokens(getattr(ctx.state, 'messages', []))} / {get_context_limit(model, ctx.config)}")


def command_history(_args: str, ctx: CommandContext):
    if ctx.session is None:
        emit("请在已登录的Web会话中查看历史。")
        return
    messages = ctx.session.get_messages()
    emit(f"Web history ({len(messages)} messages; model-only inputs excluded):")
    for message in messages:
        emit(f"[{message.get('role', 'unknown')}] {message.get('content', '')}")


def command_export(_args: str, ctx: CommandContext):
    if ctx.session is None:
        emit("请使用当前Web会话的导出入口。")
        return
    sid = quote(ctx.session.session_id, safe="")
    emit(f"[下载当前会话](/api/sessions/{sid}/export)")
    emit("导出遵循当前账号权限，不会写入服务器任意路径。")


def command_model(args: str, ctx: CommandContext):
    from jjkingcode.core.providers import PROVIDERS, detect_provider
    model = args.strip()
    if not model:
        current = ctx.config.get("model", "")
        emit(f"Current model: {current} (provider: {detect_provider(current)})")
        for name, provider in PROVIDERS.items():
            models = provider.get("models", [])
            if models:
                emit(f"{name}: {', '.join(models)}")
        emit("Use /model provider/model; /model ollama lists local models.")
        return
    if model == "ollama":
        from jjkingcode.core.providers import list_ollama_models
        models = list_ollama_models(ctx.config.get("ollama_base_url", "http://localhost:11434"))
        emit("Available Ollama models: " + ", ".join(models) if models else "No local Ollama models found.")
        return
    if "/" not in model and ":" in model:
        provider, rest = model.split(":", 1)
        if provider in PROVIDERS:
            model = provider + "/" + rest
    if model.lower() in PROVIDERS and PROVIDERS[model.lower()].get("models"):
        model = PROVIDERS[model.lower()]["models"][0]
    ctx.update({"model": model})
    emit(f"Model set to {model} (provider: {detect_provider(model)})")


def command_config(args: str, ctx: CommandContext):
    if not args:
        emit(json.dumps(ctx.safe_config(), ensure_ascii=False, indent=2))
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
        emit(f"{key} = {safe[key]}")
        return
    raw = raw.strip()
    try:
        value = json.loads(raw)
    except ValueError:
        value = raw
    ctx.update({key: value})
    emit(f"Set {key} = {value!r}")


def command_verbose(_args: str, ctx: CommandContext):
    enabled = not ctx.config.get("verbose", False)
    ctx.update({"verbose": enabled})
    emit("Verbose mode: " + ("ON" if enabled else "OFF"))


def command_thinking(args: str, ctx: CommandContext):
    from jjkingcode.core.providers import detect_provider
    arg = args.strip().lower()
    if arg in {"on", "1", "true", "enable"}:
        enabled = True
    elif arg in {"off", "0", "false", "disable"}:
        enabled = False
    else:
        current = ctx.config.get("thinking")
        if current is None:
            current = (ctx.config.get("_provider_name") or detect_provider(ctx.config.get("model", ""))) == "deepseek"
        enabled = not current
    ctx.update({"thinking": bool(enabled)})
    emit("Extended thinking: " + ("ON" if enabled else "OFF"))


def command_permissions(args: str, ctx: CommandContext):
    from jjkingcode.tools import permissions
    from jjkingcode.core import runtime
    live = runtime.get_ctx(ctx.config)
    arg = args.strip()
    if not arg:
        emit(f"Permission mode: {ctx.config.get('permission_mode', 'auto')}. Available modes: {', '.join(permissions.PERMISSION_MODES)}")
        emit(f"Session grants: {len(live.approved_sigs)}; saved session grants: {len(permissions.saved_signatures(ctx.config))}")
        return
    if arg in {"clear", "reset"}:
        count = len(live.approved_sigs)
        live.approved_sigs.clear()
        emit(f"Cleared {count} session permission grant(s).")
        return
    verb, _, rest = arg.partition(" ")
    if verb in {"allow", "remember", "forget"}:
        signatures = rest.split()
        if not signatures or len(signatures) > 100 or any(len(value) > 1024 for value in signatures):
            emit(f"Usage: /permissions {verb} <signature> [<signature> ...]")
            return
        saved = permissions.saved_signatures(ctx.config)
        if verb == "forget":
            updated = set() if signatures == ["all"] else saved - set(signatures)
        else:
            updated = saved | set(signatures)
        if len(updated) > 1000:
            emit("当前会话保存的权限签名过多，请先清理。")
            return
        ctx.config["always_allow"] = sorted(updated)
        if ctx.session is not None:
            ctx.session.update_config({})
        emit(f"Saved permission grants for this Web session: {len(updated)}. Global configuration was not changed.")
        return
    mode = permissions.normalize_permission_mode(arg)
    ctx.update({"permission_mode": mode})
    emit(f"Permission mode set to: {mode}")


def command_skills(_args: str, ctx: CommandContext):
    from jjkingcode.web.platform_routes import skill_catalog
    # Use the same catalog as the workbench, including availability information.
    skills = skill_catalog(ctx.config)["skills"]
    emit(f"Available skills ({len(skills)}):")
    for skill in skills:
        availability = "" if skill["available"] else " [当前工具配置不可用]"
        emit(f"{skill['name']}{availability}: {skill.get('description', '')}")


def command_memory(args: str, ctx: CommandContext):
    from jjkingcode.memory import search_memory
    from jjkingcode.memory.scan import scan_all_memories, memory_freshness_text, verified_epoch
    if args.strip() == "consolidate":
        from jjkingcode.memory import consolidate_session
        saved = consolidate_session(getattr(ctx.state, "messages", []), ctx.config)
        emit(f"Consolidated {len(saved)} memory/memories: {', '.join(saved)}" if saved else "Nothing new worth saving.")
    elif args.strip():
        results = search_memory(args.strip())
        emit(f"Memories ({len(results)} results):")
        for item in results:
            emit(f"[{item.type}|{item.scope}] {item.name}: {item.description}\n{item.content[:120]}")
    else:
        headers = scan_all_memories()
        emit(f"Memories ({len(headers)}):")
        for header in headers:
            stale = " (stale)" if memory_freshness_text(verified_epoch(header.last_verified, header.created, header.mtime_s)) else ""
            emit(f"[{header.type or '?'}|{header.scope}] {header.filename}{stale}: {header.description or ''}")


def command_agents(_args: str, _ctx: CommandContext):
    try:
        from jjkingcode.multi_agent.tools import get_agent_manager
        tasks = get_agent_manager().list_tasks()
    except ImportError:
        emit("Sub-agent system not initialized.")
        return
    emit(f"Sub-agent tasks ({len(tasks)}):")
    for task in tasks:
        emit(f"{task.id} [{task.status}] {task.name}: {task.prompt[:100]}")


def command_mcp(args: str, _ctx: CommandContext):
    from jjkingcode.mcp_client.client import get_mcp_manager
    from jjkingcode.mcp_client.config import load_mcp_configs, add_server_to_user_config, remove_server_from_user_config
    from jjkingcode.mcp_client.tools import reload_mcp, refresh_server
    parts = args.split()
    sub = parts[0].lower() if parts else "list"
    if sub == "reload":
        if len(parts) > 1:
            error = refresh_server(parts[1])
            emit(f"Failed to reload '{parts[1]}': {error}" if error else f"Reloaded MCP server: {parts[1]}")
        else:
            for name, error in reload_mcp().items():
                emit(f"{name}: {error or 'connected'}")
        return
    if sub == "add":
        if len(parts) < 3:
            emit("Usage: /mcp add <name> <command> [args...] or --transport http|sse <url>")
            return
        name = parts[1]
        if "--transport" in parts:
            index = parts.index("--transport")
            if index + 2 >= len(parts) or parts[index + 1] not in {"http", "sse"}:
                emit("Usage: /mcp add <name> --transport http|sse <url>")
                return
            raw = {"type": parts[index + 1], "url": parts[index + 2]}
        else:
            raw = {"type": "stdio", "command": parts[2], "args": parts[3:]}
        add_server_to_user_config(name, raw)
        emit(f"Added MCP server '{name}'; use /mcp reload to connect.")
        return
    if sub == "remove":
        if len(parts) != 2:
            emit("Usage: /mcp remove <name>")
        else:
            removed = remove_server_from_user_config(parts[1])
            emit(f"Removed MCP server '{parts[1]}'" if removed else f"Server '{parts[1]}' not found.")
        return
    if sub != "list":
        emit("Use /mcp list|reload|add|remove")
        return
    servers = get_mcp_manager().list_servers()
    if not servers:
        emit("MCP servers configured but not connected; use /mcp reload." if load_mcp_configs() else "No MCP servers configured.")
    for server in servers:
        emit(server.status_line())
        for tool in server._tools:
            emit(f"  {tool.qualified_name}: {tool.description}")


def command_plugin(args: str, _ctx: CommandContext):
    from jjkingcode.plugin import (
        install_plugin, uninstall_plugin, enable_plugin, disable_plugin,
        disable_all_plugins, update_plugin, list_plugins, get_plugin,
        PluginScope, recommend_plugins, format_recommendations,
    )
    parts = args.split(None, 1)
    sub, rest = (parts[0].lower(), parts[1].strip() if len(parts) > 1 else "") if parts else ("", "")
    if not sub:
        plugins = list_plugins()
        emit(f"Installed plugins ({len(plugins)}):")
        for plugin in plugins:
            description = plugin.manifest.description if plugin.manifest else ""
            emit(f"{plugin.name} [{plugin.scope.value}] {'enabled' if plugin.enabled else 'disabled'}: {description}")
        return
    operations = {"uninstall": uninstall_plugin, "enable": enable_plugin,
                  "disable": disable_plugin, "update": update_plugin}
    if sub in operations:
        if not rest:
            emit(f"Usage: /plugin {sub} <name>")
            return
        _success, message = operations[sub](rest)
        emit(message)
    elif sub == "disable-all":
        _success, message = disable_all_plugins()
        emit(message)
    elif sub == "install":
        if not rest:
            emit("Usage: /plugin install name@git_url [--project]")
            return
        project = " --project" in rest
        _success, message = install_plugin(rest.replace("--project", "").strip(),
                                           scope=PluginScope("project" if project else "user"))
        emit(message)
    elif sub == "recommend":
        if rest:
            recommendations = recommend_plugins(rest)
        else:
            from itertools import islice
            from jjkingcode.plugin.recommend import recommend_from_files
            recommendations = recommend_from_files(list(islice(Path.cwd().glob("**/*"), 200)))
        emit(format_recommendations(recommendations))
    elif sub == "info":
        entry = get_plugin(rest) if rest else None
        if entry is None:
            emit("Plugin not found. Use /plugin info <name>")
            return
        emit(f"Name: {entry.name}\nScope: {entry.scope.value}\nSource: {entry.source}\nEnabled: {entry.enabled}")
        if entry.manifest:
            emit(f"Version: {entry.manifest.version}\nDescription: {entry.manifest.description}")
            emit("Tools: " + ", ".join(entry.manifest.tools or []))
            emit("Skills: " + ", ".join(entry.manifest.skills or []))
    else:
        emit("Unknown plugin subcommand. Use /help")


def command_tasks(args: str, ctx: CommandContext):
    from jjkingcode.task import list_tasks, get_task, create_task, update_task, delete_task, clear_all_tasks
    from jjkingcode.task.types import TaskStatus
    parts = args.split(None, 1)
    sub, rest = (parts[0].lower(), parts[1].strip() if len(parts) > 1 else "") if parts else ("", "")
    if not sub:
        tasks = list_tasks(config=ctx.config)
        resolved = {task.id for task in tasks if task.status == TaskStatus.COMPLETED}
        emit(f"Tasks ({len(resolved)}/{len(tasks)} completed):")
        for task in tasks:
            emit(task.one_line(resolved, colorize=False))
        return
    if sub == "create":
        if not rest:
            emit("Usage: /tasks create <subject>")
            return
        task = create_task(rest, description="(created via Web command)", config=ctx.config)
        emit(f"Task #{task.id} created: {task.subject}")
    elif sub in {"start", "done", "cancel"}:
        status = {"start": "in_progress", "done": "completed", "cancel": "cancelled"}[sub]
        if not rest:
            emit(f"Usage: /tasks {sub} <task_id>")
            return
        task, _fields = update_task(rest, status=status, config=ctx.config)
        emit(f"Task #{rest} → {status}" if task else f"Task #{rest} not found.")
    elif sub == "delete":
        removed = delete_task(rest, config=ctx.config) if rest else False
        emit(f"Task #{rest} deleted." if removed else "Task not found. Use /tasks delete <task_id>")
    elif sub == "get":
        task = get_task(rest, config=ctx.config) if rest else None
        if task is None:
            emit("Task not found. Use /tasks get <task_id>")
            return
        emit(f"#{task.id} [{task.status.value}] {task.subject}\nDescription: {task.description}")
        emit(f"Owner: {task.owner or ''}\nActive form: {task.active_form or ''}")
        emit(f"Blocked by: {', '.join(task.blocked_by)}\nBlocks: {', '.join(task.blocks)}")
        emit(f"Metadata: {task.metadata}\nCreated: {task.created_at}\nUpdated: {task.updated_at}")
    elif sub == "clear":
        clear_all_tasks(config=ctx.config)
        emit("All tasks deleted.")
    else:
        emit("Unknown tasks subcommand. Use /help")
