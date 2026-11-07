"""字段路径与事件身份：输入位置只用于绑定，持久状态使用事件标识。"""
from __future__ import annotations

import copy
import json
import re
from typing import Any


_KEY = r"[A-Za-z_]\w*"
_BRACKET = r'\[(?:[A-Za-z0-9_-]+|"(?:[^"\\]|\\.)*")\]'
_PATH = re.compile(rf"{_KEY}(?:{_BRACKET})?(?:\.{_KEY}(?:{_BRACKET})?)*")
_PART = re.compile(rf'(?P<key>{_KEY})|\[(?:(?P<bare>[A-Za-z0-9_-]+)|(?P<quoted>"(?:[^"\\]|\\.)*"))\]')


def path_parts(path: str) -> tuple[tuple[str, Any], ...]:
    if not isinstance(path, str) or not _PATH.fullmatch(path):
        raise ValueError("字段状态路径无效")
    parts = []
    for match in _PART.finditer(path):
        if match["key"] is not None:
            parts.append(("field", match["key"]))
        elif match["quoted"] is not None:
            identifier = json.loads(match["quoted"])
            if not identifier.strip():
                raise ValueError("事件标识不能为空")
            parts.append(("event", identifier))
        elif match["bare"].isdigit():
            parts.append(("index", int(match["bare"])))
        else:
            parts.append(("event", match["bare"]))
    if parts and parts[0] == ("field", "record"):
        parts.pop(0)
    if not parts:
        raise ValueError("字段状态路径不能为空")
    return tuple(parts)


def field_path(parts: tuple[tuple[str, Any], ...]) -> str:
    result = ""
    for kind, value in parts:
        if kind == "field":
            result += ("." if result else "") + value
        elif kind == "index":
            result += f"[{value}]"
        else:
            result += "[" + json.dumps(value, ensure_ascii=False) + "]"
    return result


def event_path(identifier: str, field: str | None = None) -> str:
    prefix = "events[" + json.dumps(identifier, ensure_ascii=False) + "]"
    return prefix + "." + field if field else prefix


def parent_paths(path: str):
    parts = path_parts(path)
    minimum = 2 if parts[0] == ("field", "events") else 1
    for length in range(len(parts), minimum - 1, -1):
        yield field_path(parts[:length])


def field_value(value: Any, path: str, default=None):
    current = value
    for kind, part in path_parts(path):
        if isinstance(current, dict):
            if part not in current:
                return default
            current = current[part]
        elif isinstance(current, list) and kind == "index":
            current = current[part] if part < len(current) else default
        elif isinstance(current, list) and kind == "event":
            current = next((item for item in current if isinstance(item, dict) and item.get("event_id") == part), default)
        else:
            return None
    return current


def iter_fields(value: Any, location=(), path="", *, skip=frozenset({"metadata"})):
    """依次给出业务位置、稳定路径、父容器和键；允许调用者移除当前字段。"""
    if isinstance(value, dict):
        items = list(value.items())
        if value.get("event_id"):
            path = event_path(value["event_id"])
    elif isinstance(value, list):
        items = enumerate(value)
    else:
        return
    for key, child in items:
        if key in skip:
            continue
        position = (*location, key)
        child_path = f"{path}[{key}]" if isinstance(key, int) else f"{path}.{key}".strip(".")
        yield position, child_path, value, key
        yield from iter_fields(child, position, child_path, skip=skip)


def indexed_path(location) -> str:
    return field_path(tuple(("index" if isinstance(part, int) else "field", part) for part in location))


def bind_field_paths(field_meta: dict, references: dict, roots: set) -> dict:
    result = {}
    for path, info in field_meta.items():
        parts = path_parts(path)
        if parts[0] == ("field", "events") and (len(parts) < 2 or parts[1][0] not in {"index", "event"}):
            raise ValueError("事件字段状态必须绑定事件标识")
        position = next((i for i, (kind, _) in enumerate(parts) if kind in {"index", "event"}), None)
        if position is not None and parts[:position] in roots:
            prefix = parts[:position + 1]
            if parts[0] != ("field", "events") or parts[position][0] == "index":
                if prefix not in references:
                    raise ValueError("字段状态引用的输入事件不存在")
                identifier = references[prefix]
                if not isinstance(identifier, str) or not identifier.strip():
                    raise ValueError("事件标识不能为空")
                parts = (("field", "events"), ("event", identifier), *parts[position + 1:])
        canonical = field_path(parts)
        if canonical in result and result[canonical] != info:
            raise ValueError("同一字段的状态存在冲突")
        result[canonical] = copy.deepcopy(info)
    return result


def bind_event_fields(field_meta: dict, events: list[dict]) -> dict:
    root = (("field", "events"),)
    references = {(*root, ("index", index)): event.get("event_id") for index, event in enumerate(events)}
    return bind_field_paths(field_meta, references, {root})
