"""Command definitions shared by dispatch, help, completion and prompts."""
from __future__ import annotations

from importlib import import_module

from cheetahclaws.features import optional_commands, optional_command_meta, disabled_command_message


_CORE: dict[str, tuple[str, str, str, tuple[str, ...]]] = {}
_CLI_ONLY = frozenset({"quiet", "terminal-setup", "workspace", "summarize", "rewind", "setup", "web", "budget", "circuit", "auto"})
_EXTERNAL_META: dict[str, tuple[str, list[str]]] = {}
_EXTERNAL_COMMANDS: dict = {}


def _group(module: str, entries: list[tuple]) -> None:
    for name, function, description, *rest in entries:
        _CORE[name] = (f"cheetahclaws.{module}", function, description, rest[0] if rest else ())


_group("commands.core", [
    ("help", "cmd_help", "Show help"),
    ("clear", "cmd_clear", "Clear conversation history"),
    ("context", "cmd_context", "Show context-window usage"),
    ("cost", "cmd_cost", "Show cost estimate"),
    ("budget", "cmd_budget", "View or set token/cost budgets", ("session", "daily", "clear")),
    ("compact", "cmd_compact", "Compact conversation history"),
    ("init", "cmd_init", "Initialize a CLAUDE.md template"),
    ("export", "cmd_export", "Export conversation to file"),
    ("copy", "cmd_copy", "Copy the last response"),
    ("status", "cmd_status", "Show session status"),
    ("doctor", "cmd_doctor", "Diagnose installation health"),
    ("circuit", "cmd_circuit", "Show or reset circuit breakers", ("status", "reset")),
    ("image", "cmd_image", "Send a clipboard image"),
    ("img", "cmd_image", "Send a clipboard image (alias)"),
    ("web", "cmd_web", "Start the web UI", ("status", "--host")),
])
_group("commands.session", [
    ("save", "cmd_save", "Save session to file"),
    ("load", "cmd_load", "Load a saved session"),
    ("resume", "cmd_resume", "Resume a past session", ("last",)),
    ("history", "cmd_history", "Show conversation history"),
    ("search", "cmd_search", "Search past sessions"),
    ("exit", "cmd_exit", "Exit CheetahClaws"),
    ("quit", "cmd_exit", "Exit (alias)"),
])
_group("commands.config_cmd", [
    ("model", "cmd_model", "Show or set model"),
    ("config", "cmd_config", "Show or set config key=value"),
    ("verbose", "cmd_verbose", "Toggle verbose output"),
    ("quiet", "cmd_quiet", "Toggle compact tool display"),
    ("thinking", "cmd_thinking", "Toggle extended thinking"),
    ("permissions", "cmd_permissions", "Manage permissions", ("auto", "accept-edits", "accept-all", "manual", "plan", "clear", "allow", "forget")),
    ("auto", "cmd_auto", "Manage autonomous execution", ("on", "off", "status")),
    ("cwd", "cmd_cwd", "Show or change working directory"),
    ("terminal-setup", "cmd_terminal_setup", "Configure editor terminal titles"),
])
_group("commands.workspace_cmd", [("workspace", "cmd_workspace", "Manage workspaces", ("list", "switch", "default", "create", "delete"))])
_group("commands.advanced", [
    ("skills", "cmd_skills", "List available skills"),
    ("memory", "cmd_memory", "Search or list memories", ("consolidate",)),
    ("agents", "cmd_agents", "Show background agents"),
    ("mcp", "cmd_mcp", "Manage MCP servers", ("reload", "add", "remove", "list")),
    ("plugin", "cmd_plugin", "Manage plugins", ("install", "uninstall", "enable", "disable", "disable-all", "update", "recommend", "info")),
    ("tasks", "cmd_tasks", "Manage tasks", ("create", "delete", "get", "clear", "start", "done", "cancel")),
    ("task", "cmd_tasks", "Manage tasks (alias)", ("create", "delete", "get", "clear", "start", "done", "cancel")),
    ("summarize", "cmd_summarize", "Summarize a large file"),
])
_group("commands.checkpoint_plan", [
    ("checkpoint", "cmd_checkpoint", "List or restore checkpoints", ("clear",)),
    ("rewind", "cmd_rewind", "Rewind to a checkpoint", ("clear",)),
    ("plan", "cmd_plan", "Enter or exit plan mode", ("done", "status")),
])
_group("commands.agent_cmd", [("agent", "cmd_agent", "Manage autonomous agent loops", ("start", "stop", "list", "status", "templates"))])
_group("voice.cmd", [("voice", "cmd_voice", "Record and transcribe voice", ("lang", "status", "device"))])


_HELPER_SYMBOLS = {
    "save_latest": ("cheetahclaws.commands.session", "save_latest"),
    "autosave_session": ("cheetahclaws.commands.session", "autosave_session"),
    "run_setup_wizard": ("cheetahclaws.commands.core", "run_setup_wizard"),
    "_interactive_ollama_picker": ("cheetahclaws.commands.config_cmd", "_interactive_ollama_picker"),
    "_apply_workspace": ("cheetahclaws.commands.workspace_cmd", "_apply_workspace"),
    "_print_background_notifications": ("cheetahclaws.commands.advanced", "_print_background_notifications"),
}


def resolve_command_symbol(name: str):
    for module, function, _, _ in _CORE.values():
        if function == name:
            return getattr(import_module(module), function)
    if name in _HELPER_SYMBOLS:
        module, function = _HELPER_SYMBOLS[name]
        return getattr(import_module(module), function)
    raise AttributeError(name)


def _handler(module: str, function: str):
    def invoke(args, state, config):
        return getattr(import_module(module), function)(args, state, config)
    invoke.__name__ = function
    return invoke


def core_commands(surface: str = "cli") -> dict:
    handlers = {
        name: _handler(module, function)
        for name, (module, function, _, _) in _CORE.items()
        if surface == "cli" or name not in _CLI_ONLY
    }
    if surface == "cli":
        def setup(args, state, config):
            from cheetahclaws.commands.core import run_setup_wizard
            run_setup_wizard(config)
            return True
        handlers["setup"] = setup
    return handlers


def commands(config: dict | None, surface: str = "cli") -> dict:
    available = core_commands(surface)
    if surface == "cli":
        available.update(_EXTERNAL_COMMANDS)
    available.update(optional_commands(config, surface))
    return {name: handler for name, handler in available.items()
            if disabled_command_message(name, config, surface) is None}


def register_external_meta(name: str, description: str, subcommands: list[str], handler=None) -> None:
    _EXTERNAL_META[name] = (description, subcommands)
    if handler is not None:
        _EXTERNAL_COMMANDS[name] = handler


def command_meta(config: dict | None = None, surface: str = "cli") -> dict:
    meta = {
        name: (description, list(subcommands))
        for name, (_, _, description, subcommands) in _CORE.items()
        if surface == "cli" or name not in _CLI_ONLY
    }
    if surface == "cli":
        meta["setup"] = ("Run interactive setup", [])
        meta.update(_EXTERNAL_META)
    meta.update(optional_command_meta(config, surface))
    return {name: entry for name, entry in meta.items()
            if disabled_command_message(name, config, surface) is None}
