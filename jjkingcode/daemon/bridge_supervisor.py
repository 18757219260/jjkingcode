"""bridge_supervisor — Bridge supervisor stub and notification router.

Provides registration and delivery hooks for bridge channels (e.g. Telegram, QQ, Web)
per RFC 0002 §F-5 / §F-6.
"""
from __future__ import annotations

import logging
from typing import Callable, Dict, List, Optional

_logger = logging.getLogger("jjkingcode.daemon.bridge_supervisor")

# Registered bridge sender callbacks: bridge_id -> callable(text) -> bool
_bridges: Dict[str, Callable[[str], bool]] = {}


def register_bridge(name: str, handler: Callable[[str], bool]) -> None:
    """Register a bridge handler for directed notifications."""
    _bridges[name] = handler


def unregister_bridge(name: str) -> None:
    """Unregister an active bridge."""
    _bridges.pop(name, None)


def list_all() -> List[dict]:
    """Return status of all registered bridges."""
    return [{"name": name, "active": True} for name in sorted(_bridges)]


def notify(target: str, text: str) -> bool:
    """Deliver a notification to target bridge ('*' for broadcast, or specific ID).

    Returns True if at least one bridge successfully accepted delivery, False otherwise.
    """
    if not _bridges:
        return False

    if target == "*":
        delivered_any = False
        for name, handler in list(_bridges.items()):
            try:
                if handler(text):
                    delivered_any = True
            except Exception as e:
                _logger.warning("bridge %s failed notification: %s", name, e)
        return delivered_any

    handler = _bridges.get(target)
    if handler is None:
        return False

    try:
        return bool(handler(text))
    except Exception as e:
        _logger.warning("bridge %s failed notification: %s", target, e)
        return False


def reset() -> None:
    """Clear all registered bridges (for tests and teardown)."""
    _bridges.clear()
