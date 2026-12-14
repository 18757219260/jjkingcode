"""Unified YAML frontmatter parser and serializer for markdown documents.

Eliminates duplicate frontmatter parsing across memory, multi-agent, skills, and plugins.
Supports standard YAML when PyYAML is available, with a resilient fallback parser
that handles key-value pairs, inline lists `[a, b]`, bullet lists, and basic types.
"""
from __future__ import annotations

import json
import re
from typing import Any

_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?:(.*?)\r?\n)?---[ \t]*(?:\r?\n|\Z)",
    re.DOTALL,
)


def _parse_scalar_or_list(val: str) -> Any:
    val = val.strip()
    if not val:
        return ""
    # Strip wrapping quotes if present
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        val_unquoted = val[1:-1]
    else:
        val_unquoted = val

    # Inline list: [item1, item2]
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        items = [item.strip().strip("'\"") for item in inner.split(",") if item.strip()]
        return items

    # Boolean & None
    lower = val.lower()
    if lower in ("true", "yes", "on"):
        return True
    if lower in ("false", "no", "off"):
        return False
    if lower in ("none", "null", "~"):
        return None

    # Number
    if re.fullmatch(r"[-+]?\d+", val):
        try:
            return int(val)
        except ValueError:
            pass
    if re.fullmatch(r"[-+]?\d+\.\d+", val):
        try:
            return float(val)
        except ValueError:
            pass

    return val_unquoted


def _fallback_parse_yaml(text: str) -> dict[str, Any]:
    """Resilient fallback parser when PyYAML is absent."""
    result: dict[str, Any] = {}
    current_key: str | None = None
    current_list: list[Any] | None = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # Bullet list item under current_key
        if stripped.startswith("- ") and current_key is not None:
            if current_list is None:
                current_list = []
                result[current_key] = current_list
            item_val = _parse_scalar_or_list(stripped[2:])
            current_list.append(item_val)
            continue

        if ":" in line:
            key, _, val = line.partition(":")
            clean_key = key.strip()
            clean_val = val.strip()
            if not clean_val:
                # Potential start of a multi-line list
                current_key = clean_key
                current_list = None
                result[clean_key] = []
            else:
                current_key = None
                current_list = None
                result[clean_key] = _parse_scalar_or_list(clean_val)
        else:
            current_key = None
            current_list = None

    return result


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse a markdown document with frontmatter between `---` fences.

    Returns:
        (metadata_dict, body_markdown)
    """
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text

    fm_text = (match.group(1) or "").strip()
    body = text[match.end():].strip()

    try:
        import yaml
        data = yaml.safe_load(fm_text)
        if isinstance(data, dict):
            return data, body
        if data is None:
            return {}, body
    except Exception:
        pass

    return _fallback_parse_yaml(fm_text), body


def format_frontmatter(meta: dict[str, Any], body: str = "") -> str:
    """Render metadata dict and body into markdown with standard YAML frontmatter."""
    lines = ["---"]
    for k, v in meta.items():
        if v is None or v == "":
            continue
        if isinstance(v, list):
            items_str = ", ".join(
                json.dumps(x, ensure_ascii=False)
                if isinstance(x, str) and any(ch in x for ch in (",", " ", ":", "#", "'", '"', "\n", "\r", "\\"))
                else str(x)
                for x in v
            )
            lines.append(f"{k}: [{items_str}]")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, (int, float)):
            lines.append(f"{k}: {v}")
        else:
            s = str(v)
            if any(ch in s for ch in (":", "\n", "\r", "#", "'", '"', "\\")) or s.strip() != s or s == "---":
                lines.append(f"{k}: {json.dumps(s, ensure_ascii=False)}")
            else:
                lines.append(f"{k}: {s}")
    lines.append("---")
    if body:
        lines.append(body)
    return "\n".join(lines)
