"""Current permission modes and reusable grant keys."""
from __future__ import annotations

from .security import BASH_GRANT_PREFIX


PERMISSION_MODES = ("auto", "accept-edits", "accept-all", "manual", "plan")


def normalize_permission_mode(value: str) -> str:
    if not isinstance(value, str) or value not in PERMISSION_MODES:
        raise ValueError("Unknown permission mode. Choose: " + ", ".join(PERMISSION_MODES))
    return value


def is_current_grant_signature(value: str) -> bool:
    """Only literal-command digests are reusable for Bash."""
    if not isinstance(value, str) or not value.strip():
        return False
    if value == "Bash" or value.startswith("Bash:"):
        digest = value.removeprefix(BASH_GRANT_PREFIX)
        return value.startswith(BASH_GRANT_PREFIX) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)
    return True


def saved_signatures(config: dict) -> set[str]:
    """Return usable grants without rewriting existing configuration on read."""
    raw = config.get("always_allow") or ()
    if isinstance(raw, str):
        raw = (raw,)
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return set()
    return {value for value in raw if is_current_grant_signature(value)}


def auto_approve_on(config: dict) -> bool:
    """A session-wide override takes precedence over the saved default."""
    if "_auto_approve_session" in config:
        return bool(config["_auto_approve_session"])
    return bool(config.get("auto_approve"))
