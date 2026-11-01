"""JjKingCode: the native Agent runtime and Web workbench."""
from __future__ import annotations

import importlib
import importlib.abc
import sys
from pathlib import Path


def _read_version() -> str:
    try:
        project = Path(__file__).resolve().parent.parent / "pyproject.toml"
        for line in project.read_text(encoding="utf-8").splitlines():
            if line.startswith("version"):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except (OSError, ValueError):
        pass
    try:
        from importlib.metadata import version
        return version("agri-sturctred-note")
    except Exception:
        return "0.0.0"


VERSION = __version__ = _read_version()

# Map legacy root-level module names to new modular paths
_MODULE_MAP = {
    "agent": "jjkingcode.core.agent",
    "agent_runner": "jjkingcode.core.agent_runner",
    "runtime": "jjkingcode.core.runtime",
    "subagent": "jjkingcode.core.subagent",
    "circuit_breaker": "jjkingcode.core.circuit_breaker",
    "compaction": "jjkingcode.core.compaction",
    "quota": "jjkingcode.core.quota",
    "providers": "jjkingcode.core.providers",
    "config": "jjkingcode.common.config",
    "context": "jjkingcode.common.context",
    "session_store": "jjkingcode.common.session_store",
    "jobs": "jjkingcode.common.jobs",
    "bootstrap": "jjkingcode.common.bootstrap",
    "health": "jjkingcode.common.health",
    "media": "jjkingcode.common.media",
    "frontmatter": "jjkingcode.common.frontmatter",
    "features": "jjkingcode.common.features",
    "logging_utils": "jjkingcode.common.logging_utils",
    "auxiliary": "jjkingcode.common.auxiliary",
    "plan": "jjkingcode.common.plan",
    "skills": "jjkingcode.common.skills",
    "tool_registry": "jjkingcode.tools.registry",
    "permissions": "jjkingcode.tools.permissions",
    "error_classifier": "jjkingcode.tools.error_classifier",
    "command_output": "jjkingcode.tools.command_output",
    "tmux_tools": "jjkingcode.tools.tmux",
}

_FULL_REDIRECTS = {f"jjkingcode.{k}": v for k, v in _MODULE_MAP.items()}


class _LegacyRedirectFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        target_name = _FULL_REDIRECTS.get(fullname)
        if target_name:
            target_mod = importlib.import_module(target_name)
            sys.modules[fullname] = target_mod
            return getattr(target_mod, "__spec__", None)
        return None


if not any(isinstance(finder, _LegacyRedirectFinder) for finder in sys.meta_path):
    sys.meta_path.insert(0, _LegacyRedirectFinder())


def __getattr__(name: str):
    target = _MODULE_MAP.get(name)
    if target:
        mod = importlib.import_module(target)
        return mod
    raise AttributeError(f"module 'jjkingcode' has no attribute '{name}'")
