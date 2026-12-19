"""Plugin loader: discover and load tools/skills/mcp from installed plugins."""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from jjkingcode import project_trust

from .store import list_plugins
from .types import PluginEntry, PluginManifest, PluginScope

_stage_lock = threading.Lock()
_stage_home = None
_staged: dict[project_trust.Approval, Path] = {}
_tool_sync_lock = threading.RLock()
_registered_plugin_tools: list = []


def _stage(snapshot: project_trust.PluginSnapshot) -> Path:
    """Load the same bytes that were verified, not a second read from the checkout."""
    global _stage_home
    with _stage_lock:
        if snapshot.approval in _staged:
            return _staged[snapshot.approval]
        stale = [app for app in _staged if app.key == snapshot.approval.key and app != snapshot.approval]
        for old_app in stale:
            old_dir = _staged.pop(old_app)
            old_str = str(old_dir)
            if old_str in sys.path:
                sys.path.remove(old_str)
            shutil.rmtree(old_dir, ignore_errors=True)
        if _stage_home is None:
            _stage_home = tempfile.TemporaryDirectory(prefix='jjk-project-plugins-')
        root = Path(tempfile.mkdtemp(prefix='plugin-', dir=_stage_home.name)).resolve(strict=True)
        for directory in snapshot.directories:
            (root / directory).mkdir(parents=True, exist_ok=True)
        for relative, data, executable in snapshot.files:
            target = root / relative
            target.write_bytes(data)
            target.chmod(0o600 | executable)
        _staged[snapshot.approval] = root
        return root


def _plugins_disabled() -> bool:
    return os.environ.get("JJKINGCODE_DISABLE_PLUGINS", "0") == "1"


def _plugin_allowlist() -> set[str] | None:
    raw = os.environ.get("JJKINGCODE_PLUGIN_ALLOWLIST", "").strip()
    if not raw:
        return None
    return {name.strip() for name in raw.split(",") if name.strip()}


def load_all_plugins(scope: PluginScope | None = None, *, project_root: Path | str | None = None) -> list[PluginEntry]:
    """Return enabled plugins (optionally filtered by scope).

    Gated by two env vars (defense in depth — plugins run arbitrary Python):
      * JJKINGCODE_DISABLE_PLUGINS=1 — load nothing.
      * JJKINGCODE_PLUGIN_ALLOWLIST=a,b,c — load only the named plugins.
    """
    if _plugins_disabled():
        return []
    allow = _plugin_allowlist()
    plugins = []
    resolved_root: Path | None = None
    for entry in list_plugins(scope, project_root=project_root):
        if not entry.enabled or (allow is not None and entry.name not in allow):
            continue
        if entry.scope == PluginScope.PROJECT:
            try:
                if resolved_root is None:
                    resolved_root = project_trust.workspace_root(Path(project_root) if project_root is not None else None)
                snapshot = project_trust.plugin_snapshot(resolved_root, entry.name, require_approval=True)
                if snapshot is None:
                    continue
                directory = _stage(snapshot)
                manifest = PluginManifest.from_plugin_dir(directory)
                entry = replace(entry, install_dir=directory, manifest=manifest, approval=snapshot.approval)
            except (OSError, TypeError, ValueError):
                continue
        plugins.append(entry)
    installed = {p.name for p in plugins if p.scope != PluginScope.EXTERNAL}
    return [p for p in plugins if p.scope != PluginScope.EXTERNAL or p.name not in installed]


def load_plugin_tools(scope: PluginScope | None = None, *, project_root: Path | str | None = None) -> list[dict]:
    """
    Import tool modules from all enabled plugins and collect their tool schemas.
    Supports both TOOL_SCHEMAS (raw dicts) and TOOL_DEFS (ToolDef instances).
    Returns combined list of tool schema dicts.
    """
    schemas: list[dict] = []
    for entry in load_all_plugins(scope, project_root=project_root):
        if not entry.manifest or not entry.manifest.tools:
            continue
        for module_name in entry.manifest.tools:
            mod = _import_plugin_module(entry, module_name)
            if not mod:
                continue
            if hasattr(mod, "TOOL_SCHEMAS"):
                schemas.extend(mod.TOOL_SCHEMAS)
            elif hasattr(mod, "TOOL_DEFS"):
                for tdef in mod.TOOL_DEFS:
                    if hasattr(tdef, "schema"):
                        schemas.append(tdef.schema)
                    elif hasattr(tdef, "to_schema"):
                        schemas.append(tdef.to_schema())
                    elif isinstance(tdef, dict):
                        schemas.append(tdef)
    return schemas


def register_plugin_tools(scope: PluginScope | None = None, *, project_root: Path | str | None = None) -> int:
    """
    Import tool modules from enabled plugins and register them into tool_registry.
    Returns number of tools registered.
    """
    from jjkingcode.tools.registry import register_tool
    count = 0
    with _tool_sync_lock:
        for entry in load_all_plugins(scope, project_root=project_root):
            if not entry.manifest or not entry.manifest.tools:
                continue
            for module_name in entry.manifest.tools:
                mod = _import_plugin_module(entry, module_name)
                if mod is None:
                    continue
                # Register each ToolDef exported by the module
                if hasattr(mod, "TOOL_DEFS"):
                    for tdef in mod.TOOL_DEFS:
                        if entry.approval:
                            tdef = replace(tdef, func=_guard_tool(tdef.func, entry.approval), cacheable=False)
                        register_tool(tdef)
                        _registered_plugin_tools.append(tdef)
                        count += 1
    return count


def sync_plugin_tools(scope: PluginScope | None = None, *, project_root: Path | str | None = None) -> int:
    """Unregister previously registered plugin tools and re-register currently enabled ones."""
    from jjkingcode.tools.registry import unregister_tool
    with _tool_sync_lock:
        for old in _registered_plugin_tools:
            try:
                unregister_tool(old.name, expected=old)
            except Exception:
                pass
        _registered_plugin_tools.clear()
        return register_plugin_tools(scope, project_root=project_root)


def _guard_tool(handler, approval):
    def invoke(*args, **kwargs):
        if not approval.current():
            from jjkingcode.tools.registry import ToolOutcome
            return ToolOutcome('Project plugin changed or is not approved. Review and approve its current fingerprint before execution.',
                               'denied', 'project_trust_required')
        return handler(*args, **kwargs)
    return invoke


def load_plugin_skills(scope: PluginScope | None = None, *, project_root: Path | str | None = None) -> list[Path]:
    """Return paths to skill markdown files from enabled plugins."""
    paths: list[Path] = []
    for entry in load_all_plugins(scope, project_root=project_root):
        if not entry.manifest:
            continue
        if entry.manifest.skills:
            for skill_rel in entry.manifest.skills:
                skill_path = entry.install_dir / skill_rel
                if entry.approval:
                    try:
                        skill_path = project_trust.confined_path(entry.install_dir, skill_path)
                    except (OSError, TypeError, ValueError):
                        continue
                if skill_path.is_file():
                    paths.append(skill_path)
                elif skill_path.is_dir():
                    paths.extend(sorted(skill_path.glob("*.md")))
        skills_dir = entry.install_dir / "skills"
        if skills_dir.is_dir():
            for p in sorted(skills_dir.glob("*.md")):
                if p not in paths:
                    paths.append(p)
    return paths


def load_plugin_commands(scope: PluginScope | None = None, *, project_root: Path | str | None = None) -> dict[str, dict]:
    """
    Import command modules from enabled plugins and collect their COMMAND_DEFS.

    Returns a merged dict:
        { "command_name": {"func": callable, "help": (desc, [aliases]), "aliases": [...]} }

    Plugin authors expose commands by adding a COMMAND_DEFS dict to their module.
    Example module (video/cmd.py):
        COMMAND_DEFS = {
            "video": {
                "func":    cmd_video,
                "help":    ("AI video factory", ["status"]),
                "aliases": [],
            }
        }
    """
    result: dict[str, dict] = {}
    for entry in load_all_plugins(scope, project_root=project_root):
        if not entry.manifest or not entry.manifest.commands:
            continue
        for module_name in entry.manifest.commands:
            mod = _import_plugin_module(entry, module_name)
            if mod and hasattr(mod, "COMMAND_DEFS"):
                for cmd_name, cmd_def in mod.COMMAND_DEFS.items():
                    if entry.approval:
                        if not isinstance(cmd_def, dict) or not callable(cmd_def.get('func')):
                            continue
                        cmd_def = {**cmd_def, 'func': _guard_tool(cmd_def['func'], entry.approval)}
                    result[cmd_name] = cmd_def
    return result


def load_plugin_mcp_configs(scope: PluginScope | None = None, *, approvals: dict | None = None, project_root: Path | str | None = None) -> dict:
    """Return mcp server configs contributed by enabled plugins."""
    configs: dict = {}
    for entry in load_all_plugins(scope, project_root=project_root):
        if not entry.manifest or not entry.manifest.mcp_servers:
            continue
        if not isinstance(entry.manifest.mcp_servers, dict):
            continue
        for server_name, server_cfg in entry.manifest.mcp_servers.items():
            # Prefix server name with plugin name to avoid collisions.
            qualified = f"{entry.name}__{server_name}"
            if entry.approval and not project_trust.valid_mcp_record(server_cfg):
                continue
            if approvals is not None and entry.approval:
                approvals[qualified] = entry.approval
            configs[qualified] = server_cfg
    return configs


_warned_once: set[str] = set()


def _warn_external_once(entry: PluginEntry) -> None:
    """One-line stderr notice the first time an EXTERNAL-scope plugin is loaded.

    EXTERNAL plugins come from $JJKINGCODE_PLUGIN_PATH and may live anywhere;
    surface this in the log so a stolen env var doesn't load code silently.
    """
    if entry.scope is not PluginScope.EXTERNAL:
        return
    key = f"{entry.name}@{entry.install_dir}"
    if key in _warned_once:
        return
    _warned_once.add(key)
    print(
        f"[plugin] Loading EXTERNAL plugin '{entry.name}' from "
        f"{entry.install_dir} — this executes arbitrary Python with your "
        f"privileges. Set JJKINGCODE_DISABLE_PLUGINS=1 or "
        f"JJKINGCODE_PLUGIN_ALLOWLIST=<names> to restrict.",
        file=sys.stderr, flush=True,
    )


def _import_plugin_module(entry: PluginEntry, module_name: str):
    """Dynamically import a module from a plugin directory."""
    _warn_external_once(entry)

    # Resolve and confine the module path inside the plugin's install_dir so
    # a malicious manifest cannot reach for `../../etc/passwd_loader.py` or
    # similar.
    install_dir = entry.install_dir.resolve()
    if entry.scope == PluginScope.PROJECT:
        if not entry.approval or _staged.get(entry.approval) != install_dir or not entry.approval.current():
            return None
    plugin_dir_str = str(install_dir)
    if plugin_dir_str not in sys.path:
        sys.path.append(plugin_dir_str)

    # Build a unique module name to avoid collisions
    unique_name = (f"_plugin_{entry.approval.key}_{entry.approval.fingerprint}_{module_name}" if entry.approval
                   else f"_plugin_{entry.name}_{module_name}")
    if unique_name in sys.modules:
        return sys.modules[unique_name]

    # Try as a file
    candidates = [
        install_dir / f"{module_name}.py",
        install_dir / module_name / "__init__.py",
    ]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            resolved.relative_to(install_dir)
        except (ValueError, OSError):
            continue
        if resolved.exists():
            spec = importlib.util.spec_from_file_location(unique_name, resolved)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[unique_name] = mod
                try:
                    spec.loader.exec_module(mod)
                    return mod
                except Exception as e:
                    print(f"[plugin] Failed to load {module_name} from {entry.name}: {e}")
                    del sys.modules[unique_name]
    return None
