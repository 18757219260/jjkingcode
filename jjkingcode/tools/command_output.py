"""Bounded, request-local output for commands; never replace process streams."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import logging

_MAX_OUTPUT = 64 * 1024
_TRUNCATED_MARKER = "\n[命令输出已截断]\n"
_output: ContextVar[list | None] = ContextVar("command_output", default=None)


def emit(*values, sep: str = " ", end: str = "\n") -> None:
    state = _output.get()
    if state is None:
        text = sep.join(str(value) for value in values) + end
        logging.getLogger("jjkingcode.commands").info("%s", text.rstrip())
        return
    parts, used = state
    if not parts:
        used = 0
    remaining = _MAX_OUTPUT - used
    if remaining <= 0:
        return
    text = sep.join(str(value) for value in values) + end
    chunk = text[:remaining]
    parts.append(chunk)
    used += len(chunk)
    if len(text) > remaining:
        parts.append(_TRUNCATED_MARKER)
        used += len(_TRUNCATED_MARKER)
    state[1] = used


@contextmanager
def collect_output():
    parts: list[str] = []
    token = _output.set([parts, 0])
    try:
        yield parts
    finally:
        _output.reset(token)
