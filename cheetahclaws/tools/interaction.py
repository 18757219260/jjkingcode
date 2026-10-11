"""
tools_interaction.py — Interactive input tools for terminal and web sessions.
"""
from __future__ import annotations

import threading
from typing import Optional

def _is_in_web_turn(config: dict) -> bool:
    from cheetahclaws import runtime
    return bool(getattr(runtime.get_ctx(config), 'in_web_turn', False))


# ── options=… helpers (shared menu rendering + reply resolution) ─────────

def _strip_emojis_punct(s: str) -> str:
    """Reduce a label token to lowercase ASCII letters/digits for matching."""
    import re as _re
    return _re.sub(r'[^a-z0-9]+', '', s.lower())


def _format_menu_block(options) -> str:
    """Render an `options` list as a numbered menu suffix.

    Each row reads ``  [N] <label>  (reply N or <value>)`` so users on
    text-only bridges (Slack / WeChat / terminal fallback) know they can
    tap-or-type either the digit, the canonical value, or a leading word
    of the label.
    """
    if not options:
        return ""
    lines: list[str] = []
    for i, (label, value) in enumerate(options, 1):
        lines.append(f"  [{i}] {label}  (reply `{i}` or `{value}`)")
    return "\n".join(lines)


def _build_value_map(options) -> dict:
    """Lookup table for `_resolve_choice`.

    Keys are lowercase strings the user might send — digit ("1"), the
    canonical value ("y"), or any single token in the label
    ("approve" / "reject" / "accept" / "all"). Values are the canonical
    return value the caller should see.

    First-write-wins: if two options would map the same label-word to
    different values (rare), the earlier option keeps the binding so the
    table stays unambiguous.
    """
    if not options:
        return {}
    table: dict[str, str] = {}
    def _put(key: str, value: str) -> None:
        if key and key not in table:
            table[key] = value
    for i, (label, value) in enumerate(options, 1):
        v = str(value)
        _put(str(i), v)
        _put(v.lower(), v)
        # Also accept individual label tokens (so "approve" / "reject" /
        # "accept" / "all" all work for the standard permission options).
        for token in str(label).split():
            _put(_strip_emojis_punct(token), v)
    return table


def _resolve_choice(raw: str, value_map: dict) -> str:
    """Translate a user reply into the option's canonical value.

    Pass-through when no map (caller didn't pass `options`) or when the
    reply isn't a recognized alias — preserves existing behavior for
    free-text questions.
    """
    if not value_map or not isinstance(raw, str):
        return raw
    key = raw.strip().lower()
    return value_map.get(key, raw)


# ── AskUserQuestion ───────────────────────────────────────────────────────

_INPUT_WAIT_TIMEOUT = 300  # seconds before a remote input request times out


def _ask_user_question(
    question: str,
    options: list[dict] | None = None,
    allow_freetext: bool = True,
    config: dict | None = None,
) -> str:
    """Render a question to the user and synchronously return their answer.

    Runs in the agent thread that invoked the tool: prints the question,
    then delegates to ``ask_input_interactive`` so terminal/Telegram/WeChat/
    Slack/Web bridges all read input through their normal path.
    """
    config = config or {}
    options = options or []

    import re as _re
    from cheetahclaws.ui.render import clr
    _clean = _re.sub(r'\*\*(.+?)\*\*', r'\1', question)
    _clean = _re.sub(r'`(.+?)`', r'\1', _clean)
    _clean = _re.sub(r'\*(.+?)\*', r'\1', _clean)

    print()
    print(clr("❓ ", "magenta", "bold") + clr(_clean, "bold"))

    if options:
        print()
        for i, opt in enumerate(options, 1):
            label = opt.get("label", "")
            desc  = opt.get("description", "")
            print(clr(f"  [{i}] ", "cyan") + label + (clr(f" — {desc}", "dim") if desc else ""))
        if allow_freetext:
            print(clr("  [0] ", "dim") + clr("Type a custom answer", "dim"))
        print()

        while True:
            raw = ask_input_interactive(
                "Your choice (number or text): ", config
            ).strip()
            if not raw:
                return ""
            if raw.isdigit():
                idx = int(raw)
                if 1 <= idx <= len(options):
                    return options[idx - 1].get("label", "")
                if idx == 0 and allow_freetext:
                    return ask_input_interactive("Your answer: ", config).strip()
                print(f"Invalid option: {idx}")
                continue
            if allow_freetext:
                return raw
            print("Please choose a number from the list.")

    print()
    return ask_input_interactive("Your answer: ", config).strip()


# ── ask_input_interactive (bridge routing) ────────────────────────────────

def ask_input_interactive(prompt: str, config: dict,
                          menu_text: str = None,
                          options: list[tuple[str, str]] | None = None) -> str:
    """Route input prompt to Telegram / WeChat / Slack bridge or terminal.

    `options` (optional) is a list of ``(button_label, return_value)`` pairs.
    When set, every bridge gives the user a structured way to pick one:

      - **Telegram**: real inline_keyboard buttons; click delivers the value.
      - **Slack / WeChat**: numbered menu rendered into the message; reply
        with the digit, the canonical value, or a label word — all three
        resolve to the value before the caller sees them.
      - **Terminal**: numbered menu printed before the input prompt; same
        digit / value / label-word reply normalization.
      - **Web (chat API)**: existing browser UI handles approval, untouched.

    When ``options`` is None (default), every existing call site keeps its
    current free-text behavior — the helper is purely additive.
    """
    import re as _re
    import threading as _threading
    from cheetahclaws import runtime as _runtime

    _session_ctx = _runtime.get_session_ctx(config.get("_session_id", "default"))

    # Pre-compute the menu block + value map once so every bridge branch
    # sees the same UX. These are no-ops when options is falsy.
    _menu_block = _format_menu_block(options) if options else ""
    _value_map  = _build_value_map(options) if options else {}

    # ── Web (chat API) ────────────────────────────────────────────────────
    if getattr(_session_ctx, 'in_web_turn', False):
        # Permission event is already pushed to WS by ChatSession._run_agent.
        # Just block here until the browser responds via /api/approve.
        evt = _threading.Event()
        _session_ctx.web_input_event = evt
        if not evt.wait(timeout=_INPUT_WAIT_TIMEOUT):
            _session_ctx.web_input_event = None
            return "(timeout: no input received)"
        text = _session_ctx.web_input_value.strip()
        _session_ctx.web_input_event = None
        _session_ctx.web_input_value = ""
        return text

    # ── Terminal ────────────────────────────────────────────────────────────
    try:
        if _menu_block:
            # Print on a fresh line so the menu sits cleanly above the
            # input cursor; the original prompt text (which already shows
            # the canonical hint, e.g. "[y/N/a]") becomes the input prompt
            # below.
            print()
            print(_menu_block)
        rl_prompt = _re.sub(r'(\x1b\[[0-9;]*m)', r'\001\1\002', prompt)
        return _resolve_choice(input(rl_prompt), _value_map)
    except (KeyboardInterrupt, EOFError):
        print()
        return ""


# ── SleepTimer ────────────────────────────────────────────────────────────

def _sleeptimer(seconds: int, config: dict) -> str:
    from cheetahclaws import runtime
    session_ctx = runtime.get_session_ctx(config.get("_session_id", "default"))
    cb = session_ctx.run_query
    if not cb:
        return "Error: No active REPL session (run_query not set for this session)"

    def worker():
        import time
        time.sleep(seconds)
        cb(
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
