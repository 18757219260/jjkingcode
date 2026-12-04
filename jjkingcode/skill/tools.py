"""Skill tool: lets the model invoke skills by name via tool call."""
from __future__ import annotations

import json

from jjkingcode.tools.registry import ToolDef, register_tool
from .loader import load_skills, build_skill_prompt
from .executor import skill_config, final_answer as _final_answer


_SKILL_SCHEMA = {
    "name": "Skill",
    "description": (
        "Invoke a named skill (reusable prompt template). "
        "Use SkillList to see available skills and their triggers."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Skill name (e.g. 'commit', 'review')",
            },
            "args": {
                "type": "string",
                "description": "Arguments to pass to the skill (replaces $ARGUMENTS)",
                "default": "",
            },
        },
        "required": ["name"],
    },
}

_SKILL_LIST_SCHEMA = {
    "name": "SkillList",
    "description": "List all available skills with their names, triggers, and descriptions.",
    "input_schema": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}


_JSON_TYPE_NAMES = {
    dict: "object", list: "array", bool: "boolean",
    int: "number", float: "number", type(None): "null",
}

_USAGE_EXAMPLE = 'Example: {"name": "commit", "args": "fix login bug"}'


def _json_type(value) -> str:
    return _JSON_TYPE_NAMES.get(type(value), type(value).__name__)


def _coerce_args(raw) -> str | None:
    """Normalize the `args` param to a string, or None if it can't be.

    Weak models on OpenAI-compatible providers often ignore the declared
    string type and wrap the value (`{"args": "..."}`), split it into a list,
    or send null. Accept the unambiguous shapes rather than failing the call.
    """
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict) and len(raw) == 1:
        (value,) = raw.values()
        return value if isinstance(value, str) else None
    if isinstance(raw, list) and all(isinstance(v, str) for v in raw):
        return " ".join(raw)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return str(raw)
    return None


def _clone_context_messages(messages: list) -> list:
    """Clone message history for an inline sub-agent with cleanly paired tool turns.

    Prior messages provide multi-turn context (e.g. conversational clarifications),
    but the current turn may contain an active assistant message with pending/unanswered
    tool calls (including the Skill tool call currently being executed) or completed
    parallel sibling tool calls.

    To ensure standard API compatibility (OpenAI/Anthropic/Gemini) without orphan
    tool messages or dangling tool calls:
    1. For assistant messages with tool_calls:
       - Match tool_calls against immediately following 'tool' response messages.
       - Keep only tool_calls that have matching responses.
       - If some tool_calls have responses, keep the assistant message with those
         completed tool_calls, followed by their corresponding tool responses.
       - If no tool_calls have responses:
         * If assistant has non-empty text content, keep it as a text-only turn.
         * If assistant has no text content, drop the empty turn entirely.
    2. Drop any orphan 'tool' messages that are not preceded by a matching assistant call.
    3. Retain all user, system, and plain assistant messages unmodified.
    """
    if not messages:
        return []

    cloned: list[dict] = []
    i = 0
    n = len(messages)
    while i < n:
        msg = messages[i]
        role = msg.get("role")
        if role == "assistant":
            tcs = msg.get("tool_calls") or []
            if tcs:
                valid_ids = {tc.get("id") for tc in tcs if tc.get("id")}
                answered_ids = set()
                tool_msgs = []
                j = i + 1
                while j < n and messages[j].get("role") == "tool":
                    tid = messages[j].get("tool_call_id")
                    if tid and tid in valid_ids:
                        answered_ids.add(tid)
                        tool_msgs.append(messages[j])
                    j += 1

                kept_tcs = [dict(tc) for tc in tcs if tc.get("id") in answered_ids]
                content = str(msg.get("content") or "").strip()
                if kept_tcs:
                    new_msg = dict(msg)
                    new_msg["tool_calls"] = kept_tcs
                    cloned.append(new_msg)
                    for tm in tool_msgs:
                        if tm.get("tool_call_id") in answered_ids:
                            cloned.append(dict(tm))
                elif content:
                    new_msg = dict(msg)
                    new_msg.pop("tool_calls", None)
                    cloned.append(new_msg)
                # If neither kept_tcs nor content, the empty assistant turn is dropped.
                i = j
                continue
            else:
                cloned.append(dict(msg))
            i += 1
        elif role == "tool":
            # Orphan tool message without a preceding assistant — skip
            i += 1
        else:
            cloned.append(dict(msg))
            i += 1

    return cloned


def _skill_tool(params: dict, config: dict) -> str:
    """Execute a skill by name and return its output."""
    skill_name = params.get("name", "")
    if not isinstance(skill_name, str):
        return (
            f'Error: Skill "name" must be a string (got {_json_type(skill_name)}). '
            f"{_USAGE_EXAMPLE}"
        )
    skill_name = skill_name.strip()

    raw_args = params.get("args", "")
    args = _coerce_args(raw_args)
    if args is None:
        got = _json_type(raw_args)
        if isinstance(raw_args, dict) and raw_args:
            # Name the keys: a model that sent {"corpus": …, "k": …} can see
            # which of its own fields to fold into the one string.
            got += f" with keys {sorted(map(str, raw_args))}"
        return (
            f'Error: Skill "args" must be a string (got {got}). '
            f"{_USAGE_EXAMPLE}"
        )

    # Look up by name first, then by trigger on one snapshot
    project_root = config.get("_worktree_cwd") or config.get("_project_root")
    skills = load_skills(project_root=project_root)
    skill = next((s for s in skills if s.name == skill_name), None)
    if skill is None and skill_name:
        first_word = skill_name.split()[0]
        for s in skills:
            if any(first_word == trig or trig.startswith(first_word + " ") for trig in s.triggers):
                skill = s
                break
    if skill is None:
        names = [s.name for s in skills]
        return f"Error: skill '{skill_name}' not found. Available: {', '.join(names)}"

    message = build_skill_prompt(skill, args)

    # Run inline via agent and collect text output
    from jjkingcode.core import agent as _agent
    from jjkingcode.core.quota import QuotaExceeded
    from jjkingcode.tools.registry import ToolOutcome
    from jjkingcode.core.providers import TextChunk
    system_prompt = config.get("_system_prompt", "")

    # Streamed text is only the fallback (see _final_answer). ThinkingChunk
    # also carries `.text`, so match the type: reasoning must not be returned.
    streamed: list[str] = []
    sub_state = _agent.AgentState()
    from jjkingcode.core import runtime
    ctx = runtime.get_ctx(config) if hasattr(runtime, "get_ctx") else None
    if getattr(skill, "context", "inline") == "inline" and ctx:
        parent_state = getattr(ctx, "agent_state", None)
        if parent_state and getattr(parent_state, "messages", None):
            # Prior messages provide multi-turn context (e.g. conversational clarifications)
            sub_state.messages = _clone_context_messages(parent_state.messages)

    prior_len = len(sub_state.messages)
    sub_config = skill_config(skill, {**config, "_depth": config.get("_depth", 0) + 1})
    nested_handler = getattr(ctx, "on_nested_event", None)
    try:
        for event in _agent.run(message, sub_state, sub_config, system_prompt,
                                depth=sub_config["_depth"], cancel_check=config.get("_cancel_check")):
            if isinstance(event, _agent.QuotaPause):
                raise QuotaExceeded(event.reason, key=event.key, scope=event.scope, unit=event.unit, limit=event.limit)
            if isinstance(event, _agent.RunFailure):
                partial = "".join(streamed).strip()
                msg = f"{partial}\n\n[Failed: {event.reason}]" if partial else event.reason
                return ToolOutcome(msg, 'error', event.category)
            if isinstance(event, TextChunk):
                streamed.append(event.text)
            elif isinstance(event, _agent.PermissionRequest):
                if nested_handler:
                    nested_handler(event)
                else:
                    event.granted = False
                    event.denial_reason = "No interactive approval channel available for nested skill execution"
            elif nested_handler and isinstance(event, (_agent.ToolStart, _agent.ToolEnd)):
                nested_handler(event)
    except QuotaExceeded:
        raise
    except Exception as e:
        return ToolOutcome(f"Skill execution error: {type(e).__name__}", 'error', 'skill_failed')

    control = sub_config.get("_turn_control")
    if isinstance(control, runtime.TurnControl) and control.stop_event is not None:
        return ToolOutcome(control.stop_event.reason, 'error', 'nested_run_stopped')
    if isinstance(control, runtime.TurnControl) and control.interaction is not None:
        return json.dumps({"interaction_id": control.interaction["interaction_id"],
                           "status": "pending", "await_input": True}, ensure_ascii=False)
    return (
        _final_answer(sub_state.messages[prior_len:])
        or "".join(streamed).strip()
        or "(skill completed with no text output)"
    )


def _skill_list_tool(params: dict, config: dict) -> str:
    project_root = (config or {}).get("_worktree_cwd") or (config or {}).get("_project_root")
    skills = load_skills(project_root=project_root)
    if not skills:
        return "No skills available."
    lines = ["Available skills:\n"]
    for s in skills:
        triggers = ", ".join(s.triggers)
        hint = f"  args: {s.argument_hint}" if s.argument_hint else ""
        when = f"\n    when: {s.when_to_use}" if s.when_to_use else ""
        lines.append(f"- **{s.name}** [{triggers}]{hint}\n  {s.description}{when}")
    return "\n".join(lines)


def _register() -> None:
    register_tool(ToolDef(
        name="Skill",
        schema=_SKILL_SCHEMA,
        func=_skill_tool,
        read_only=False,
        concurrent_safe=False,
        may_request_input=True,
    ))
    register_tool(ToolDef(
        name="SkillList",
        schema=_SKILL_LIST_SCHEMA,
        func=_skill_list_tool,
        read_only=True,
        concurrent_safe=True,
    ))


_register()
