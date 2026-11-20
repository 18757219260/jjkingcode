"""Interaction helpers for the existing Web runtime; no server stdin fallback."""
from __future__ import annotations

import json
import threading

from jjkingcode.tools.registry import ToolOutcome

_INPUT_WAIT_TIMEOUT = 300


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
        "[Interactive console input is unavailable. Ask this question and its "
        "options directly in your reply, then wait for the user's next message. "
        "Do not infer an answer or treat this tool result as consent.]"
    )


def ask_input_interactive(prompt: str, config: dict, menu_text: str | None = None,
                          options: list[tuple[str, str]] | None = None) -> str:
    """Wait only for an already-announced, session-bound Web input request."""
    from jjkingcode.core import runtime
    ctx = runtime.get_ctx(config)
    event, request_id = ctx.web_input_event, ctx.web_input_id
    if not ctx.in_web_turn or event is None or not request_id:
        return "n"
    if not event.wait(timeout=_INPUT_WAIT_TIMEOUT):
        return "n"
    if ctx.web_input_event is not event or ctx.web_input_id != request_id:
        return "n"
    return ctx.web_input_value.strip() or "n"


def _sleeptimer(seconds: int, config: dict) -> str:
    import math
    config = config or {}
    if isinstance(seconds, bool):
        return f"Error: invalid seconds value '{seconds}'; must be a positive number."
    try:
        sec = float(seconds)
    except (TypeError, ValueError):
        return f"Error: invalid seconds value '{seconds}'; must be a positive number."
    if not math.isfinite(sec) or sec <= 0 or sec > 86400:
        return f"Error: seconds must be between 1 and 86400 (got {seconds})."

    allow_timer = config.get(
        "allow_background_timers",
        not _is_in_web_turn(config),
    )
    if not allow_timer or _is_in_web_turn(config):
        return (
            "Error: SleepTimer is disabled in Web sessions or by configuration to "
            "prevent unprompted background event pollution."
        )
    from jjkingcode.core import runtime
    callback = runtime.get_ctx(config).run_query
    if not callback:
        return "Error: No active session callback"

    def worker():
        import time
        time.sleep(sec)
        callback(
            "(System Automated Event): The timer has finished. "
            "Please wake up, perform any pending monitoring checks "
            "and report to the user now."
        )

    threading.Thread(target=worker, daemon=True).start()
    return (
        f"Timer successfully scheduled for {seconds} seconds. "
        "You can output your final thoughts and end your turn. "
        "You will be automatically awakened."
    )
