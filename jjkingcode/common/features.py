"""Opt-in Web command surfaces; legacy configuration names remain readable."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module

# Retired terminal switches may still be present in an existing config.
FEATURE_NAMES = frozenset({"proactive", "theme"})


@dataclass(frozen=True)
class OptionalCommand:
    feature: str
    module: str
    function: str
    description: str
    subcommands: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ("web",)


OPTIONAL_COMMANDS = {
    "proactive": OptionalCommand(
        "proactive", "jjkingcode.optional.proactive", "cmd_proactive",
        "Manage proactive background polling", ("off",),
    ),
}


def normalize_optional_features(value) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("optional_features must be a list of feature names")
    if any(not isinstance(name, str) or name not in FEATURE_NAMES for name in value):
        raise ValueError("Unknown optional feature; choose from: " + ", ".join(sorted(FEATURE_NAMES)))
    return sorted(set(value))


def feature_enabled(config: dict | None, feature: str) -> bool:
    value = (config or {}).get("optional_features", [])
    if isinstance(value, (list, tuple)):
        value = [name for name in value if name not in {"monitor", "input_suggest"}]
    try:
        return feature in normalize_optional_features(value)
    except ValueError:
        return False


def disabled_command_message(name: str, config: dict | None, surface: str) -> str | None:
    spec = OPTIONAL_COMMANDS.get(name)
    if spec is None or surface not in spec.surfaces or feature_enabled(config, spec.feature):
        return None
    return (f"/{name} requires the optional feature '{spec.feature}'. "
            f'Enable it with /config optional_features=["{spec.feature}"] '
            "(include any other features you want to keep enabled).")


def sync_session_features(config: dict) -> None:
    import sys
    if feature_enabled(config, "proactive"):
        import_module("jjkingcode.optional.proactive").start_watcher(config)
    else:
        module = sys.modules.get("jjkingcode.optional.proactive")
        if module is not None:
            module.stop_watcher(config)


def _command_handler(name: str, spec: OptionalCommand, surface: str):
    def handler(args, state, config):
        message = disabled_command_message(name, config, surface)
        if message:
            from jjkingcode.tools.command_output import emit
            emit(message)
            return True
        return getattr(import_module(spec.module), spec.function)(args, state, config)
    handler.__name__ = spec.function
    return handler


def optional_commands(config: dict | None, surface: str = "web") -> dict:
    return {name: _command_handler(name, spec, surface)
            for name, spec in OPTIONAL_COMMANDS.items()
            if surface in spec.surfaces and feature_enabled(config, spec.feature)}


def optional_command_meta(config: dict | None, surface: str = "web") -> dict:
    return {name: (spec.description, list(spec.subcommands))
            for name, spec in OPTIONAL_COMMANDS.items()
            if surface in spec.surfaces and feature_enabled(config, spec.feature)}
