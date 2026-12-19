"""Plan mode lifecycle management shared across Web routes, commands, and LLM tools."""
from __future__ import annotations

from pathlib import Path
from typing import Tuple

from jjkingcode.core import runtime


def get_plan_path(config: dict) -> Path:
    """Resolve plan markdown file path respecting worktree cwd and session id."""
    session_id = (config or {}).get("_session_id", "default")
    root = Path((config or {}).get("_worktree_cwd") or Path.cwd())
    return root / ".jjkingcode" / "plans" / f"{session_id}.md"


def enter_plan_mode(config: dict, task_description: str = "") -> Path:
    """Enter plan mode: initialize plan file and set permission mode to plan."""
    plan_path = get_plan_path(config)
    plan_path.parent.mkdir(parents=True, exist_ok=True)

    desc = (task_description or "").strip()
    if not plan_path.exists() or plan_path.stat().st_size == 0:
        header = f"# Plan: {desc}\n\n" if desc else "# Plan\n\n"
        plan_path.write_text(header, encoding="utf-8")

    sctx = runtime.get_ctx(config)
    if (config or {}).get("permission_mode") != "plan":
        sctx.prev_permission_mode = (config or {}).get("permission_mode", "auto")
    config["permission_mode"] = "plan"
    sctx.plan_file = str(plan_path)
    return plan_path


def exit_plan_mode(config: dict) -> Tuple[str, str]:
    """Exit plan mode: restore previous permission mode and return (prev_mode, plan_content)."""
    sctx = runtime.get_ctx(config)
    plan_file = sctx.plan_file or ""
    plan_content = ""
    if plan_file:
        try:
            p = Path(plan_file)
            if p.exists():
                plan_content = p.read_text(encoding="utf-8").strip()
        except Exception:
            plan_content = ""

    prev = sctx.prev_permission_mode or "auto"
    config["permission_mode"] = prev
    sctx.prev_permission_mode = None
    sctx.plan_file = None
    return prev, plan_content
