"""
bootstrap.py — Explicit startup sequence for JjKingCode Web workbench.

Call ``bootstrap(config)`` once after loading config before serving requests.
All steps are idempotent: calling bootstrap() more than once is harmless.

Startup sequence:
  1. Configure structured logging (earliest possible so all steps emit events)
  2. Ensure the tool registry is populated (imports tools package)
"""
from __future__ import annotations

from jjkingcode.common import logging_utils as _log

_bootstrapped: bool = False


def bootstrap(config: dict) -> None:
    """Run the JjKingCode startup sequence.  Idempotent."""
    global _bootstrapped
    if _bootstrapped:
        return

    # ── 1. Structured logging ──────────────────────────────────────────────
    _log.configure_from_config(config)
    _log.info("bootstrap_start",
              model=config.get("model", ""),
              version=_get_version(),
              shell_policy=config.get("shell_policy", "allow"),
              allowed_root=config.get("allowed_root") or "(unrestricted)")

    # ── 2. Tool registry ───────────────────────────────────────────────────
    from jjkingcode import tools as _tools  # noqa: F401
    _log.debug("bootstrap_tools_ready")

    _bootstrapped = True
    _log.info("bootstrap_done")


def _get_version() -> str:
    from jjkingcode import VERSION
    return VERSION
