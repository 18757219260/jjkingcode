"""Public views of managed-input reads, separate from native model tool results.

This is not data-loss prevention for arbitrary scripts or assistant replies. It
prevents automatic tool cards/history from copying private input contents.
"""
from __future__ import annotations

import copy
from pathlib import Path

PRIVATE_READ_RESULT = "私有输入工具已返回；原文仅供所属会话模型使用，不附加到公开记录。"
_READERS = frozenset({"Read", "Grep", "Glob"})


def _path_input(inputs):
    if not isinstance(inputs, dict):
        return None
    return next((inputs[key] for key in ("file_path", "path", "root") if isinstance(inputs.get(key), str)), None)


def _managed_path(value):
    return isinstance(value, str) and bool({"skill_inputs", "inputs"}.intersection(value.replace("\\", "/").split("/")))


def public_tool_inputs(name: str, inputs: dict, config: dict) -> dict:
    value = _path_input(inputs)
    if name not in _READERS:
        return copy.deepcopy(inputs)
    private = _managed_path(value)
    try:
        cwd = Path(config.get("_worktree_cwd") or ".")
        candidate = (cwd / value).resolve() if value else cwd.resolve()
        if value is not None or name in {"Grep", "Glob"}:
            for item in config.get("_input_files", []):
                assigned = item.get("path")
                if isinstance(assigned, str):
                    path = (cwd / assigned).resolve()
                    if path == candidate or name != "Read" and path.is_relative_to(candidate):
                        private = True
            for root in config.get("_readonly_roots", []):
                path = Path(root)
                if path.name == "skill_inputs" and candidate.is_relative_to(path.resolve()):
                    private = True
    except (OSError, RuntimeError, ValueError, TypeError):
        pass
    if private:
        return {"file_path": Path(value).name if value else "私有输入范围", "source": "private_input"}
    return copy.deepcopy(inputs)


def private_tool_call(call) -> bool:
    return isinstance(call, dict) and call.get("name") in _READERS and isinstance(call.get("inputs"), dict) and (
        call["inputs"].get("source") == "private_input" or _managed_path(_path_input(call["inputs"])))


def public_tool_calls(calls):
    result = copy.deepcopy(calls)
    if not isinstance(result, list):
        return result
    for call in result:
        if not private_tool_call(call):
            continue
        path = _path_input(call["inputs"])
        call["inputs"] = {"file_path": Path(path).name if path else "私有输入范围", "source": "private_input"}
        if "result" in call:
            call["result"] = PRIVATE_READ_RESULT if call.get("status") != "denied" else "私有输入工具操作已拒绝。"
    return result
