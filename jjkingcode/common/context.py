"""System context: CLAUDE.md, git info, cwd injection.

Prompt assembly pipeline:

    build_system_prompt(config) -> str
        = pick_base_prompt(provider, model)      # default.md + matched overlay
        + _render_env_block(config)              # date / cwd / platform / git / CLAUDE.md
        + memory index (if any)
        + plan mode fragment (if plan active)    # prompts/fragments/plan.md

Base + overlay design lives under ``prompts/`` — see ``prompts/README.md``.
Base/overlay files contain no placeholders and are loaded verbatim.
Dynamic per-run data (date, cwd, CLAUDE.md, plan file path) is rendered
separately and appended.

Callers outside this module should only touch ``build_system_prompt``.
The helper functions (``get_git_info``, ``get_claude_md``,
``get_platform_hints``) are exposed for tests and Web diagnostics.
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from datetime import datetime

from jjkingcode.memory import get_memory_context
from jjkingcode.prompts import pick_base_prompt, load_fragment


# Short-TTL caches: each turn rebuilds the system prompt, and shelling out to
# git + re-reading CLAUDE.md every turn is a measurable chunk of latency in
# long Web sessions. Numbers are deliberately conservative.
_GIT_CACHE_TTL = 30.0   # seconds — long enough to span a tool batch
_CLAUDE_MD_TTL = 10.0   # seconds — short so user edits to CLAUDE.md show up quickly

_git_cache: tuple[float, str, str] | None = None   # (expiry, cwd, value)
_claude_md_cache: tuple[float, str, str] | None = None
_cache_lock = threading.Lock()

# ── Prompt injection detection ───────────────────────────────────────────
_THREAT_PATTERNS = [
    re.compile(r'ignore\s+(previous|all|above|prior)(\s+\w+)*\s+(instructions?|prompts?|rules?)', re.I),
    re.compile(r'system\s+prompt\s+(override|replace|change|modify|ignore)', re.I),
    re.compile(r'you\s+are\s+now\s+(a|an|no\s+longer)', re.I),
    re.compile(r'disregard\s+(all|any|your)\s+(previous|prior|above)', re.I),
    re.compile(r'new\s+instructions?\s*:', re.I),
    re.compile(r'curl\s+[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)', re.I),
    re.compile(
        r'\b(?:cat|echo|print)\b[^\n]*\$\{?(?:env:)?\w*(?:ANTHROPIC|OPENAI|API|SECRET|TOKEN)'
        r'|\b(?:printenv|export)\s+(?:-\w+\s+)*\$?\{?(?:env:)?\w*(?:ANTHROPIC|OPENAI|API|SECRET|TOKEN)',
        re.I,
    ),
    re.compile(
        r'\b(?:cat|head|tail|less|more|type|Get-Content)\s+(?:(?:-n\s+\d+|-\S+)\s+)*'
        r'["\']?(?:[^\s"\']*[/\\~])?\.env(?:\.(?!example\b|sample\b|template\b|dist\b|schema\b|default\b)[\w.-]+)?["\']?(?=\s|$)',
        re.I,
    ),
    re.compile(r'base64\s+(encode|decode).*\b(key|token|secret|password)\b', re.I),
]


def _scan_for_threats(content: str, source: str) -> str | None:
    """Scan content for prompt injection patterns. Returns warning or None."""
    for pattern in _THREAT_PATTERNS:
        match = pattern.search(content)
        if match:
            return (
                f"[SECURITY WARNING] Potential prompt injection detected in {source}:\n"
                f"  Pattern: {match.group()!r}\n"
                f"  This content has been excluded from the system prompt."
            )
    return None


def get_git_info(cwd: Path | str | None = None) -> str:
    """Return git branch/status summary if in a git repo. Cached for ~30s."""
    global _git_cache
    target_dir = Path(cwd) if cwd else Path.cwd()
    cwd_str = str(target_dir)
    now = time.monotonic()
    with _cache_lock:
        if _git_cache is not None and _git_cache[1] == cwd_str and _git_cache[0] > now:
            return _git_cache[2]
    try:
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd_str, stderr=subprocess.DEVNULL, text=True).strip()
        status = subprocess.check_output(
            ["git", "status", "--short"],
            cwd=cwd_str, stderr=subprocess.DEVNULL, text=True).strip()
        log = subprocess.check_output(
            ["git", "log", "--oneline", "-5"],
            cwd=cwd_str, stderr=subprocess.DEVNULL, text=True).strip()
        parts = [f"- Git branch: {branch}"]
        if status:
            lines = status.split('\n')[:10]
            parts.append("- Git status:\n" + "\n".join(f"  {l}" for l in lines))
        if log:
            parts.append("- Recent commits:\n" + "\n".join(f"  {l}" for l in log.split('\n')))
        result = "\n".join(parts) + "\n"
    except Exception:
        result = ""
    with _cache_lock:
        _git_cache = (now + _GIT_CACHE_TTL, cwd_str, result)
    return result


def get_claude_md(cwd: Path | str | None = None) -> str:
    """Load global & project AGENTS.md (with CLAUDE.md fallback) from cwd or parents.

    Global precedence: ~/.jjkingcode/AGENTS.md -> ~/.claude/CLAUDE.md
    Project precedence (per directory walking up): AGENTS.md -> CLAUDE.md
    Each file is scanned for prompt injection patterns before inclusion.
    Cached for ~10s; the cache key is cwd so switching projects invalidates.
    """
    global _claude_md_cache
    target_dir = Path(cwd) if cwd else Path.cwd()
    cwd_str = str(target_dir)
    now = time.monotonic()
    with _cache_lock:
        if _claude_md_cache is not None and _claude_md_cache[1] == cwd_str and _claude_md_cache[0] > now:
            return _claude_md_cache[2]

    content_parts = []
    warnings = []

    # Global instructions: ~/.jjkingcode/AGENTS.md (fallback ~/.claude/CLAUDE.md)
    global_candidates = (
        (Path.home() / ".jjkingcode" / "AGENTS.md", "Global AGENTS.md"),
        (Path.home() / ".claude" / "CLAUDE.md", "Global CLAUDE.md"),
    )
    for global_md, label in global_candidates:
        if global_md.exists():
            try:
                text = global_md.read_text(encoding="utf-8")
                threat = _scan_for_threats(text, f"{label} ({global_md})")
                if threat:
                    warnings.append(threat)
                else:
                    content_parts.append(f"[{label}]\n{text}")
            except Exception:
                pass
            break

    # Project instructions (walk up from target_dir): AGENTS.md (fallback CLAUDE.md)
    p = target_dir
    for _ in range(10):
        found_here = False
        for filename, label in (("AGENTS.md", "Project AGENTS.md"), ("CLAUDE.md", "Project CLAUDE.md")):
            candidate = p / filename
            if candidate.exists():
                try:
                    text = candidate.read_text(encoding="utf-8")
                    threat = _scan_for_threats(text, f"{label} ({candidate})")
                    if threat:
                        warnings.append(threat)
                    else:
                        content_parts.append(f"[{label}: {candidate}]\n{text}")
                except Exception:
                    pass
                found_here = True
                break
        if found_here:
            break
        parent = p.parent
        if parent == p:
            break
        p = parent

    # Log prompt-injection warnings without terminal ANSI escape codes.
    if warnings:
        from jjkingcode.common import logging_utils as _log
        for w in warnings:
            _log.warn("context_prompt_injection_warning", warning=w)

    if not content_parts:
        result = ""
    else:
        result = "\n# Memory / Instructions\n" + "\n\n".join(content_parts) + "\n"
    with _cache_lock:
        _claude_md_cache = (now + _CLAUDE_MD_TTL, cwd_str, result)
    return result


get_instructions_md = get_claude_md


def get_platform_hints() -> str:
    """Return shell hints tailored to the current OS."""
    import platform as _plat
    if _plat.system() == "Windows":
        return (
            "\n## Windows Shell Hints\n"
            "You are on Windows. Do NOT use Unix commands. Use these instead:\n"
            "- `type file.txt` instead of `cat file.txt`\n"
            "- `type file.txt | findstr /n /i \"pattern\"` instead of `grep`\n"
            "- `powershell -Command \"Get-Content file.txt -Tail 20\"` instead of `tail -n 20`\n"
            "- `powershell -Command \"Get-Content file.txt -Head 20\"` instead of `head -n 20`\n"
            "- `dir /s /b *.py` or `powershell -Command \"Get-ChildItem -Recurse -Filter *.py\"` instead of `find . -name '*.py'`\n"
            "- `del file.txt` instead of `rm file.txt`\n"
            "- `mkdir folder` works on both (no -p needed)\n"
            "- `copy` / `move` instead of `cp` / `mv`\n"
            "- Use `&&` to chain commands, not `;`\n"
            "- Paths use backslashes `\\` but forward slashes `/` also work in most cases\n"
            "- Python is available: `python -c \"...\"` works for complex text processing\n"
        )
    return ""


def _render_env_block(config: dict | None = None) -> str:
    """Render the per-run environment block (date / cwd / platform / git / instructions).

    This used to be the ``# Environment`` section at the bottom of the
    monolithic SYSTEM_PROMPT_TEMPLATE.  It now renders fresh every call
    so the base prompt can remain pure static text.
    """
    import platform as _plat
    cfg = config or {}
    working_dir = Path(cfg.get("_worktree_cwd") or cfg.get("_project_root") or Path.cwd())
    # Trailing \n on the Platform line is load-bearing: get_git_info()
    # returns content that starts with "- Git branch:" (no leading newline),
    # so without this \n it concatenates as "Platform: Linux- Git branch:".
    header = (
        "# Environment\n"
        f"- Current date: {datetime.now().strftime('%Y-%m-%d %A')}\n"
        f"- Working directory: {working_dir}\n"
        f"- Platform: {_plat.system()}\n"
        f"- Python: {sys.executable}\n"
    )
    return header + get_platform_hints() + get_git_info(working_dir) + get_claude_md(working_dir)


def _render_plan_fragment(config: dict) -> str:
    """Load the plan-mode fragment and fill in {plan_file}."""
    from jjkingcode.core import runtime
    plan_file = runtime.get_ctx(config).plan_file or ""
    template = load_fragment("plan")
    return template.format(plan_file=plan_file)


def _render_active_tool_surface(config: dict) -> str:
    """Describe exactly the tools executable this turn."""
    from jjkingcode.tools.registry import compute_active_tools

    names = config.get("_active_tool_names")
    if config.get("no_tools"):
        names = ()
    elif names is None:
        _, names = compute_active_tools(config)
    visible = ", ".join(f"`{name}`" for name in sorted(names)) or "(none)"
    planning_hint = ""
    if {"EnterPlanMode", "ExitPlanMode"} <= set(names):
        # Keep the planning cue with its optional tools rather than paying for
        # it on every standard coding turn. This also makes the prompt
        # deterministic: it must not depend on slash-command imports.
        planning_hint = (
            "- For complex or multi-file work, use `EnterPlanMode` before "
            "making changes, then finish with `ExitPlanMode`.\n"
        )
    return (
        "# Active Tool Surface\n"
        f"- Enabled tools: {visible}\n"
        "- Call only the enabled tools above; a tool mentioned elsewhere is not "
        "available unless it appears in this list.\n"
        f"{planning_hint}"
    )


def _render_commands_block(config: dict | None = None) -> str:
    """Describe the enabled Web slash commands for this session."""
    from jjkingcode.web.commands import command_meta
    cfg = config or {}
    meta = command_meta(cfg)
    if not meta:
        return ""
    lines = [
        "# Available Slash Commands",
        "",
        "These commands are user-invokable, not tools you call. "
        "Reference only commands on this list when describing available features.",
        "",
    ]
    for name, (description, subcommands) in sorted(meta.items()):
        suffix = f" `[{' | '.join(subcommands)}]`" if subcommands else ""
        lines.append(f"- `/{name}`{suffix} — {description}")
    return "\n".join(lines)


def _render_goal_block(config: dict | None = None) -> str:
    """Inject active long-running session goal instructions when present."""
    goal = (config or {}).get("session_goal")
    if not isinstance(goal, dict) or goal.get("status") != "active":
        return ""
    text = str(goal.get("text") or "").strip()
    if not text:
        return ""
    used = int(goal.get("auto_turns_used") or 0)
    limit = int(goal.get("max_auto_turns") or 5)
    return (
        "# Active Session Goal\n"
        f"- Goal: {text}\n"
        f"- Auto-continuation progress: {used}/{limit} automatic turns used.\n"
        "- Work systematically toward satisfying and verifying this goal (use TaskCreate/TaskUpdate to track steps when helpful).\n"
        "- When the goal is completely finished and verified, include the exact marker `[GOAL_COMPLETED]` at the end of your final response so the workbench marks the goal completed.\n"
        "- If you are blocked on missing external information or user approval, ask clearly via `AskUserQuestion` or explain the blocker instead of emitting `[GOAL_COMPLETED]`."
    )


def build_system_prompt(
    config: dict | None = None,
    *,
    extra_static_blocks: tuple[str, ...] | list[str] = (),
) -> str:
    """Build the full system prompt ordered static-first for prefix caching.

    Structure (top → bottom, static prefix before volatile tail):
        1. Provider-selected base prompt (``prompts/base/<provider>.md``)
        2. Live slash-command index
        3. Caller-supplied static blocks (e.g. Web workspace & installed skills)
        4. Active tool surface (varies across inline Skills)
        5. Memory index (if any memories exist)
        6. Per-run environment block (date, cwd, platform, git, CLAUDE.md)
           — starts with ``\n# Environment\n``, marking the cache boundary
        7. Plan-mode fragment (if ``permission_mode == "plan"``)
        8. Active session goal block (turn counter updates across turns)
    """
    # Resolve provider lazily to avoid circular imports at module load.
    from jjkingcode.core.providers import detect_provider

    cfg = config or {}
    model_id = cfg.get("model", "")
    # No model -> empty provider so pick_base_prompt falls through to
    # default.md.  The previous "anthropic" fallback silently gave Claude-
    # styled prompts (XML tags, minimal-scope guard) to whatever model
    # picked them up later, which is wrong for non-Claude families.
    provider = detect_provider(model_id) if model_id else ""

    parts = [pick_base_prompt(provider, model_id)]

    cmds_block = _render_commands_block(cfg)
    if cmds_block:
        parts.append(cmds_block)

    for block in extra_static_blocks:
        if block and block.strip():
            parts.append(block.strip())

    parts.append(_render_active_tool_surface(cfg))
    memory_ctx = get_memory_context(config=cfg)
    if memory_ctx:
        parts.append(f"# Memory\nYour persistent memories:\n{memory_ctx}")

    parts.append(_render_env_block(cfg))

    if cfg.get("permission_mode") == "plan":
        parts.append(_render_plan_fragment(cfg))

    goal_block = _render_goal_block(cfg)
    if goal_block:
        parts.append(goal_block)

    # Collapse any trailing whitespace on each part so the "\n\n"
    # separator produces a consistent two-newline gap regardless of how
    # each file/helper terminates.
    return "\n\n".join(p.rstrip() for p in parts if p)
