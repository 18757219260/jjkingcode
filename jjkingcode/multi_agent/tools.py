"""Multi-agent tool registrations.

Registers the following tools into the central tool_registry:
  Agent            — spawn a sub-agent (sync or background)
  SendMessage      — send a message to a named background agent
  CheckAgentResult — check status/result of a background agent
  ListAgentTasks   — list all active/finished agent tasks
  ListAgentTypes   — list available agent type definitions
"""
from __future__ import annotations

from jjkingcode.tools.registry import ToolDef, register_tool
from .subagent import SubAgentManager, get_agent_definition, load_agent_definitions


# ── Singleton manager ──────────────────────────────────────────────────────

_agent_manager: SubAgentManager | None = None


def get_agent_manager(config: dict | None = None) -> SubAgentManager:
    """Return (and lazily create) the process-wide SubAgentManager."""
    global _agent_manager
    if _agent_manager is None:
        if config is not None:
            max_depth = int(config.get("max_agent_depth", 3))
            max_concurrent = int(config.get("max_concurrent_agents", 3))
        else:
            try:
                from jjkingcode.common.config import DEFAULTS
                max_depth = int(DEFAULTS.get("max_agent_depth", 3))
                max_concurrent = int(DEFAULTS.get("max_concurrent_agents", 3))
            except Exception:
                max_depth = 3
                max_concurrent = 3
        _agent_manager = SubAgentManager(max_concurrent=max_concurrent, max_depth=max_depth)
    return _agent_manager


# ── Tool implementations ───────────────────────────────────────────────────

def _agent_tool(params: dict, config: dict) -> str:
    """Spawn a sub-agent.

    Reads from config:
      _system_prompt  — injected by agent.py run(), used as base system prompt
      _depth          — current nesting depth (prevents infinite recursion)
    """
    mgr = get_agent_manager(config)

    prompt = params["prompt"]
    wait = params.get("wait", True)
    isolation = params.get("isolation", "")
    name = params.get("name", "")
    model_override = params.get("model", "")
    subagent_type = params.get("subagent_type", "")
    context = params.get("context")
    tools = params.get("tools")

    system_prompt = config.get("_system_prompt", "You are a helpful assistant.")
    depth = config.get("_depth", 0)

    # Preserve the parent's effective tool surface as an upper bound for spawn().
    _EXCLUDE_SUBAGENT_KEYS = {"_depth", "_system_prompt", "_cancel_check", "_on_subagent_event"}
    eff_config = {k: v for k, v in config.items() if k not in _EXCLUDE_SUBAGENT_KEYS}
    if model_override:
        from jjkingcode.core.providers import resolve_subagent_model
        eff_config["model"] = resolve_subagent_model(model_override, eff_config)
        eff_config.pop("_provider_name", None)

    # Resolve agent definition
    agent_def = None
    if subagent_type:
        agent_def = get_agent_definition(subagent_type)
        if agent_def is None:
            return (
                f"Error: unknown subagent_type '{subagent_type}'. "
                "Use ListAgentTypes to see available types."
            )

    from jjkingcode.core import runtime
    parent_state = config.get("_parent_state") or runtime.get_ctx(config).agent_state

    # A front end may observe the child's progress under this Agent call's id.
    relay = config.get("_on_subagent_event")
    parent_call_id = config.get("_tool_call_id", "")
    on_event = None
    if callable(relay) and parent_call_id:
        resolved_type = subagent_type or "general-purpose"

        def on_event(task, event):
            relay(parent_call_id, task, event, resolved_type)

    task = mgr.spawn(
        prompt, eff_config, system_prompt,
        depth=depth,
        agent_def=agent_def,
        isolation=isolation,
        name=name,
        parent_state=parent_state,
        context=context,
        tools=tools,
        on_event=on_event,
    )

    if task.status == "failed":
        return f"Error spawning agent: {task.result}"

    if wait:
        mgr.wait(task.id, timeout=300)
        if task.status in ("pending", "running") and not task.result:
            result = (
                f"(timed out waiting for completion — status: {task.status}; "
                f"Task ID: {task.id}. Use CheckAgentResult to poll.)"
            )
        else:
            result = task.result or f"(no output — status: {task.status})"
        header = f"[Agent: {task.name}"
        if subagent_type:
            header += f" ({subagent_type})"
        if task.worktree_branch:
            header += f", branch: {task.worktree_branch}"
        header += f", tokens: {task.total_input_tokens} in / {task.total_output_tokens} out]"
        return f"{header}\n\n{result}"
    else:
        info_parts = [f"Task ID: {task.id}", f"Name: {task.name}", f"Status: {task.status}"]
        if subagent_type:
            info_parts.append(f"Type: {subagent_type}")
        if task.worktree_branch:
            info_parts.append(f"Worktree branch: {task.worktree_branch}")
        info_parts.append(f"Tokens: {task.total_input_tokens} in / {task.total_output_tokens} out")
        info_parts.append("Use CheckAgentResult or SendMessage to interact with this agent.")
        return "\n".join(info_parts)


def _send_message(params: dict, config: dict) -> str:
    mgr = get_agent_manager()
    target = params["to"]
    message = params["message"]
    ok = mgr.send_message(target, message)
    if ok:
        return f"Message queued for agent '{target}'. It will be processed after current work completes."
    task_id = mgr._by_name.get(target, target)
    task = mgr.tasks.get(task_id)
    if task is None:
        return f"Error: no agent found with id or name '{target}'"
    return f"Error: agent '{target}' is not running (status: {task.status}). Cannot send message."


def _check_agent_result(params: dict, config: dict) -> str:
    mgr = get_agent_manager(config)
    task_id = params["task_id"]
    task = mgr.tasks.get(task_id)
    if task is None:
        return f"Error: no task with id '{task_id}'"
    lines = [f"Status: {task.status}", f"Name: {task.name}"]
    if task.worktree_branch:
        lines.append(f"Worktree branch: {task.worktree_branch}")
    lines.append(f"Tokens: {task.total_input_tokens} in / {task.total_output_tokens} out")
    if task.result:
        lines.append(f"\nResult:\n{task.result}")
    return "\n".join(lines)


def _list_agent_tasks(params: dict, config: dict) -> str:
    mgr = get_agent_manager()
    tasks = mgr.list_tasks()
    if not tasks:
        return "No sub-agent tasks."
    lines = ["ID           | Name     | Status    | Worktree branch | Prompt"]
    lines.append("-------------|----------|-----------|-----------------|------")
    for t in tasks:
        prompt_short = t.prompt[:50] + ("..." if len(t.prompt) > 50 else "")
        wt = t.worktree_branch[:15] if t.worktree_branch else "-"
        lines.append(f"{t.id} | {t.name[:8]:8s} | {t.status:9s} | {wt:15s} | {prompt_short}")
    return "\n".join(lines)


def _list_agent_types(params: dict, config: dict) -> str:
    defs = load_agent_definitions()
    if not defs:
        return "No agent types available."
    lines = ["Available agent types:", ""]
    for aname, d in sorted(defs.items()):
        model_info = f"  model: {d.model}" if d.model else ""
        tools_info = f"  tools: {', '.join(d.tools)}" if d.tools else ""
        lines.append(f"  {aname:20s}  [{d.source:8s}]  {d.description}")
        if model_info:
            lines.append(f"                           {model_info}")
        if tools_info:
            lines.append(f"                           {tools_info}")
    lines.append("")
    lines.append(
        "Create custom agents: place .md files in ~/.jjkingcode/agents/ or .jjkingcode/agents/"
    )
    return "\n".join(lines)


# ── Tool registrations ─────────────────────────────────────────────────────

register_tool(ToolDef(
    name="Agent",
    schema={
        "name": "Agent",
        "description": (
            "Spawn a specialized sub-agent with separate history and thread, optionally in an isolated Git worktree."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "Self-contained task",
                },
                "subagent_type": {
                    "type": "string",
                    "description": (
                        "general-purpose, coder, reviewer, tester or custom; see ListAgentTypes."
                    ),
                },
                "name": {
                    "type": "string",
                    "description": (
                        "Background address for SendMessage."
                    ),
                },
                "model": {
                    "type": "string",
                    "description": (
                        "Inherit unless fast/haiku (provider lightweight) or provider/model; unavailable providers fall back."
                    ),
                },
                "wait": {
                    "type": "boolean",
                    "description": (
                        "Default true; false runs in background."
                    ),
                },
                "isolation": {
                    "type": "string",
                    "enum": ["worktree"],
                    "description": (
                        "Temporary checkout on a separate branch."
                    ),
                },
                "context": {
                    "type": "object",
                    "description": (
                        "Structured task, planning or domain data."
                    ),
                },
                "tools": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Narrow parent/type permissions; [] disables tools."
                    ),
                },
            },
            "required": ["prompt"],
        },
    },
    func=_agent_tool,
    read_only=False,
    concurrent_safe=False,
))

register_tool(ToolDef(
    name="SendMessage",
    schema={
        "name": "SendMessage",
        "description": (
            "Send a follow-up message to a running background agent. "
            "The message is queued and processed after the agent finishes its current work. "
            "Reference agents by the name set via Agent(name=...) or by task ID."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "to":      {"type": "string", "description": "Agent name or task ID"},
                "message": {"type": "string", "description": "Message to send to the agent"},
            },
            "required": ["to", "message"],
        },
    },
    func=_send_message,
    read_only=False,
    concurrent_safe=True,
))

register_tool(ToolDef(
    name="CheckAgentResult",
    schema={
        "name": "CheckAgentResult",
        "description": "Check the status and result of a spawned sub-agent task.",
        "input_schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID returned by Agent tool"},
            },
            "required": ["task_id"],
        },
    },
    func=_check_agent_result,
    read_only=True,
    concurrent_safe=True,
))

register_tool(ToolDef(
    name="ListAgentTasks",
    schema={
        "name": "ListAgentTasks",
        "description": "List all sub-agent tasks and their statuses.",
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
    func=_list_agent_tasks,
    read_only=True,
    concurrent_safe=True,
))

register_tool(ToolDef(
    name="ListAgentTypes",
    schema={
        "name": "ListAgentTypes",
        "description": (
            "List all available agent types (built-in and custom). "
            "Use the type names as subagent_type when calling Agent."
        ),
        "input_schema": {
            "type": "object",
            "properties": {},
        },
    },
    func=_list_agent_types,
    read_only=True,
    concurrent_safe=True,
))
