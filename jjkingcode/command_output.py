"""Bounded, request-local output for commands; never replace process streams."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import logging

_MAX_OUTPUT = 64 * 1024
_output: ContextVar[list[str] | None] = ContextVar("command_output", default=None)


def emit(*values, sep: str = " ", end: str = "\n") -> None:
    text = sep.join(str(value) for value in values) + end
    parts = _output.get()
    if parts is None:
        logging.getLogger("jjkingcode.commands").info("%s", text.rstrip())
    else:
        remaining = _MAX_OUTPUT - sum(map(len, parts))
        if remaining > 0:
            parts.append(text[:remaining])
            if len(text) > remaining:
                parts.append("\n[命令输出已截断]\n")


@contextmanager
def collect_output():
    parts: list[str] = []
    token = _output.set(parts)
    try:
        yield parts
    finally:
        _output.reset(token)
