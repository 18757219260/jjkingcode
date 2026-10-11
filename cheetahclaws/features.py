"""Opt-in command surfaces shared by the CLI and web chat."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module


FEATURE_NAMES = frozenset({"proactive", "theme", "input_suggest"})


@dataclass(frozen=True)
class OptionalCommand:
    feature: str
    module: str
    function: str
    description: str
    subcommands: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ("cli", "web")


OPTIONAL_COMMANDS = {
    "proactive": OptionalCommand(
        "proactive", "cheetahclaws.optional.proactive", "cmd_proactive",
        "Manage proactive background polling", ("off",),
    ),
    "theme": OptionalCommand(
        "theme", "cheetahclaws.commands.theme_cmd", "cmd_theme",
        "List or set the console theme", surfaces=("cli",),
    ),
}


def normalize_optional_features(value) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("optional_features must be a list of feature names")
    if any(not isinstance(name, str) or name not in FEATURE_NAMES for name in value):
        choices = ", ".join(sorted(FEATURE_NAMES))
        raise ValueError(f"Unknown optional feature; choose from: {choices}")
    return sorted(set(value))


def feature_enabled(config: dict | None, feature: str) -> bool:
    value = (config or {}).get("optional_features", [])
    if isinstance(value, (list, tuple)):
        value = [name for name in value if name != "monitor"]
    try:
        names = normalize_optional_features(value)
    except ValueError:
        return False
    return feature in names


def disabled_command_message(name: str, config: dict | None, surface: str) -> str | None:
    spec = OPTIONAL_COMMANDS.get(name)
    if spec is None or surface not in spec.surfaces or feature_enabled(config, spec.feature):
        return None
    return (
        f"/{name} requires the optional feature '{spec.feature}'. "
        f'Enable it with /config optional_features=["{spec.feature}"] '
        "(include any other features you want to keep enabled)."
    )


def sync_session_features(config: dict) -> None:
    import sys
    if feature_enabled(config, "proactive"):
        module = import_module("cheetahclaws.optional.proactive")
        module.start_watcher(config)
    else:
        module = sys.modules.get("cheetahclaws.optional.proactive")
        if module is not None:
            module.stop_watcher(config)
    if config.get("_command_surface", "cli") == "cli" and not feature_enabled(config, "input_suggest"):
        input_module = sys.modules.get("cheetahclaws.ui.input")
        if input_module is not None:
            input_module.clear_pending_suggestion()


def _command_handler(name: str, spec: OptionalCommand, surface: str):
    def handler(args, state, config):
        message = disabled_command_message(name, config, surface)
        if message:
            from cheetahclaws.ui.render import info
            info(message)
            return True
        module = import_module(spec.module)
        return getattr(module, spec.function)(args, state, config)
    handler.__name__ = spec.function
    return handler


def optional_commands(config: dict | None, surface: str = "cli") -> dict:
    return {
        name: _command_handler(name, spec, surface)
        for name, spec in OPTIONAL_COMMANDS.items()
        if surface in spec.surfaces and feature_enabled(config, spec.feature)
    }


def optional_command_meta(config: dict | None, surface: str = "cli") -> dict:
    return {
        name: (spec.description, list(spec.subcommands))
        for name, spec in OPTIONAL_COMMANDS.items()
        if surface in spec.surfaces and feature_enabled(config, spec.feature)
    }
