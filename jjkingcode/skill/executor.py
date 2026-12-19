"""Skill execution: inline (current conversation) or forked (sub-agent)."""
from __future__ import annotations

from typing import Generator

from .loader import SkillDef, build_skill_prompt


def final_answer(messages: list) -> str:
    """Return the last assistant answer, excluding tool results and thinking."""
    for message in reversed(messages):
        if message.get("role") == "assistant":
            content = message.get("content")
            return content.strip() if isinstance(content, str) else ""
    return ""


def _forward_run(events, state):
    from jjkingcode.core.providers import TextChunk
    start = len(state.messages)
    streamed = False
    try:
        for event in events:
            streamed = streamed or isinstance(event, TextChunk)
            yield event
    finally:
        close = getattr(events, "close", None)
        if close:
            close()
    if not streamed:
        answer = final_answer(state.messages[start:])
        if answer:
            yield TextChunk(answer)


def skill_fingerprint(skill: SkillDef) -> str:
    """Identify the loaded instructions and execution policy, never credentials."""
    import hashlib
    import json
    value = {"name": skill.name, "prompt": skill.prompt, "model": skill.model,
             "tools": skill.tools, "context": skill.context}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def skill_config(skill: SkillDef, config: dict) -> dict:
    """Apply a Skill's restrictions without widening its caller's tool surface."""
    from jjkingcode.tools.registry import intersect_tool_limits

    result = {**config, "_skill_run": True,
              "_interaction_skill": {"name": skill.name, "sha256": skill_fingerprint(skill)}}
    if skill.model:
        result["model"] = skill.model
    allowed = intersect_tool_limits(
        config.get("_allowed_tools"),
        config.get("_active_tool_names"),
        skill.tools or None,
    )
    if allowed is not None:
        result["_allowed_tools"] = allowed
    return result


def execute_skill(
    skill: SkillDef,
    args: str,
    state,
    config: dict,
    system_prompt: str,
) -> Generator:
    """Execute a skill.

    If skill.context == "fork", runs as an isolated sub-agent and yields its events.
    Otherwise (inline), injects the rendered prompt into the current agent loop.

    Args:
        skill: SkillDef to execute
        args: raw argument string from user (after the trigger word)
        state: AgentState
        config: config dict (may contain _depth, model, etc.)
        system_prompt: current system prompt string
    Yields:
        agent events (TextChunk, ToolStart, ToolEnd, TurnDone, …)
    """
    message = build_skill_prompt(skill, args)
    config = skill_config(skill, config)

    if skill.context == "fork":
        yield from _execute_forked(skill, message, config, system_prompt)
    else:
        message = _inline_input(skill, args, message, state, config)
        yield from _execute_inline(message, state, config, system_prompt)


def _inline_input(skill, args, full, state, config):
    """Reuse instructions only for a verified reply in the same live run chain."""
    run_id = config.get('_web_run_id')
    if not run_id or skill.arguments:
        return full
    import hashlib

    def digest(text):
        return hashlib.sha256((text or '').encode()).digest()

    origin = config.get('_interaction_origin_run')
    identity = (skill_fingerprint(skill), skill.file_path, digest(config.get('_interaction_task_prompt')))
    previous = getattr(state, '_inline_anchor', None)
    if previous and origin and previous[:2] == (origin, identity):
        index, fingerprint = previous[2:]
        candidate = state.messages[index] if index < len(state.messages) else {}
        anchor = candidate.get('content')
        if candidate.get('role') == 'user' and isinstance(anchor, str) and digest(anchor) == fingerprint:
            delta = f'[Continue Skill: {skill.name}]\n{args}'
            if len(delta) < len(full):
                config['_inline_fallback'] = (anchor, full)
                state._inline_anchor = (run_id, identity, index, fingerprint)
                return delta
    state._inline_anchor = (run_id, identity, len(state.messages), digest(full))
    return full


def _execute_inline(message: str, state, config: dict, system_prompt: str) -> Generator:
    """Run skill prompt inline in the current conversation."""
    from jjkingcode.core import agent as _agent
    yield from _forward_run(_agent.run(message, state, config, system_prompt,
                          depth=config.get("_depth", 0), cancel_check=config.get("_cancel_check")), state)


def _execute_forked(
    skill: SkillDef,
    message: str,
    config: dict,
    system_prompt: str,
) -> Generator:
    """Run skill as an isolated sub-agent (separate conversation context)."""
    from jjkingcode.core import agent as _agent

    # Build a sub-agent config with depth tracking
    depth = config.get("_depth", 0) + 1
    sub_config = {**config, "_depth": depth, "_system_prompt": system_prompt}

    # Run in fresh state (no shared history)
    sub_state = _agent.AgentState()
    yield from _forward_run(_agent.run(message, sub_state, sub_config, system_prompt,
                          depth=depth, cancel_check=config.get("_cancel_check")), sub_state)
