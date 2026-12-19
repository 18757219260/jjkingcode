"""Interaction helpers for the Web runtime; no server stdin fallback."""
from __future__ import annotations

import json

from jjkingcode.tools.registry import ToolOutcome


def _is_in_web_turn(config: dict) -> bool:
    from jjkingcode.core import runtime
    return bool(runtime.get_ctx(config).in_web_turn)


def question_tool(params: dict, config: dict) -> str:
    allowed = {'question', 'options', 'allow_freetext', 'form', 'form_file'}
    if not isinstance(params, dict) or set(params) - allowed or 'question' not in params:
        return ToolOutcome('Error: AskUserQuestion accepts question, options, allow_freetext, form or form_file only.', 'error', 'invalid_parameters')
    return _ask_user_question(config=config, **params)


def _ask_user_question(question: str, options: list[dict] | None = None,
                       allow_freetext: bool = True, config: dict | None = None,
                       *, form: dict | None = None, form_file: str | None = None) -> str:
    from jjkingcode.core import runtime
    config = config or {}
    ctx = runtime.get_ctx(config)
    callback = ctx.on_user_input
    control = config.get("_turn_control")
    if ctx.in_web_turn and callback and isinstance(control, runtime.TurnControl):
        if control.interaction is not None:
            return ToolOutcome('Error: a user-input request is already pending for this turn.', 'error', 'interaction_pending')
        cancel = config.get("_cancel_check")
        if callable(cancel) and cancel():
            return ToolOutcome('Denied: operation cancelled before requesting user input.', 'denied', 'cancelled')
        spec = {"question": question, "options": options, "allow_freetext": allow_freetext,
                "form": form, "form_file": form_file}
        origin = {"run_id": config.get("_web_run_id"),
                  "tool_call_id": config.get("_model_tool_call_id"),
                  "tool_path": config.get("_model_tool_path", []),
                  "skill": config.get("_interaction_skill"),
                  "allowed_tools": sorted(config.get("_active_tool_names") or ()),
                  "workspace": config.get("_worktree_cwd")}
        interaction = callback(spec, origin)
        if not isinstance(interaction, dict) or not interaction.get("interaction_id"):
            return ToolOutcome(json.dumps(interaction, ensure_ascii=False, allow_nan=False), 'error', 'interaction_rejected')
        control.interaction = interaction
        return json.dumps({"interaction_id": interaction["interaction_id"], "status": "pending",
                           "schema_sha256": interaction.get("schema_sha256"), "await_input": True},
                          ensure_ascii=False, allow_nan=False)
    return (
        "[Interactive Web input is unavailable in this call context. Ask this question and its "
        "options directly in your reply, then wait for the user's next message. "
        "Do not infer an answer or treat this tool result as consent.]"
    )
