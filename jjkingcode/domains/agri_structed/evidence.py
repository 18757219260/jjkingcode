"""Bind exact field quotes from this draft's delta only to owned attachments, without touching historical events."""
from __future__ import annotations

from typing import Any

from .storage import LABELS, _digest, _sources
from .validation import field_value, is_measurement, iter_fields, path_parts


LOCATORS = ("page", "sheet", "cell_range", "start_seconds", "end_seconds")
MAX_SCAN_FIELDS = 300
MAX_EVIDENCE_LINKS = 120

_PAUSES = frozenset(" ，,、。；;：:！？!?\n\t\r　“”‘’")
_NUMERIC = frozenset("0123456789零〇一二三四五六七八九十百千万两点.负-－")
_HIDDEN_KEYS = frozenset({
    "metadata", "event_id", "source_ids", "plot_id", "season_id",
    "parent_season_id", "related_event_id", "intent", "target_event_id",
    "base_revision_no", "parcel_uids", "parcel_scope", "operation_group",
})


def _compact(text: str) -> tuple[str, list[int]]:
    # 保留小数点、负号和数字间停顿，不能把“二、三斤”改成“二三斤”。
    chars: list[str] = []
    positions: list[int] = []
    for i, char in enumerate(text):
        if char in _PAUSES:
            continue
        if chars and chars[-1] in _NUMERIC and char in _NUMERIC and i > positions[-1] + 1:
            chars.append(" ")
            positions.append(i - 1)
        chars.append(char)
        positions.append(i)
    return "".join(chars), positions


def _quote_match(index: tuple[str, list[int]], needle: str) -> tuple[int, int] | None:
    text, positions = index
    start = text.find(needle)
    while start >= 0:
        end = start + len(needle)
        if not (
            (start and needle[0] in _NUMERIC and text[start - 1] in _NUMERIC)
            or (end < len(text) and needle[-1] in _NUMERIC and text[end] in _NUMERIC)
        ):
            return positions[start], positions[end - 1] + 1
        start = text.find(needle, start + 1)
    return None


def bind_evidence(preview: dict[str, Any], verified: list[dict[str, Any]], versions: dict[str, str]) -> dict[str, Any]:
    """
    Bind quotes strictly to fields present in this draft's delta (`profile_patch` + `events`),
    never scanning committed historical season records.
    """
    full: list[dict[str, Any]] = []
    indexes = {id(source): _compact(source["raw"]) for source in verified}
    segments_by_attachment: dict[str, list[dict[str, Any]]] = {}
    for source in verified:
        if any(source.get(key) is not None for key in LOCATORS):
            segments_by_attachment.setdefault(source["attachment_id"], []).append(source)
        else:
            full.append(source)

    profile_patch = preview.get("profile_patch") or {}
    delta_events = preview.get("events") or []
    event_index = {ev["event_id"]: ev for ev in delta_events if ev.get("event_id")}
    holder = {**profile_patch, "events": event_index}
    field_meta = preview.get("field_meta") or {}

    paths: dict[str, None] = {}
    for meta_path in field_meta:
        parts = path_parts(meta_path)
        if parts[0] == ("field", "events"):
            if len(parts) >= 2 and parts[1][0] == "event" and parts[1][1] in event_index:
                paths[meta_path] = None
        else:
            paths[meta_path] = None

    for _, path, parent, key in iter_fields(profile_patch, skip=_HIDDEN_KEYS):
        val = parent[key]
        if val is not None and not is_measurement(parent) and (isinstance(val, str) or is_measurement(val)):
            paths[path] = None

    for ev in delta_events:
        for _, path, parent, key in iter_fields(ev, skip=_HIDDEN_KEYS):
            val = parent[key]
            if val is not None and not is_measurement(parent) and (isinstance(val, str) or is_measurement(val)):
                paths[path] = None

    match_cache: dict[str, tuple[dict[str, Any], str] | None] = {}

    def _resolve_needle(needle: str) -> tuple[dict[str, Any], str] | None:
        if needle in match_cache:
            return match_cache[needle]
        candidates = [(source, span) for source in full if (span := _quote_match(indexes[id(source)], needle))]
        if len(candidates) != 1:
            match_cache[needle] = None
            return None
        parent_src, span = candidates[0]
        spans = [
            source for source in segments_by_attachment.get(parent_src["attachment_id"], ())
            if _quote_match(indexes[id(source)], needle)
        ]
        chosen = spans[0] if len(spans) == 1 and indexes[id(parent_src)][0].count(needle) == 1 else parent_src
        result = (chosen, parent_src["raw"][slice(*span)])
        match_cache[needle] = result
        return result

    links: list[dict[str, Any]] = []
    scanned = 0
    for path in paths:
        if len(links) >= MAX_EVIDENCE_LINKS or scanned >= MAX_SCAN_FIELDS:
            break
        scanned += 1
        meta = field_meta.get(path, {})
        if meta.get("source") in {"tool_reference", "context", "manual_draft"}:
            continue
        if path.startswith("context."):
            continue
        value = field_value(holder, path)
        quote = (
            meta.get("raw")
            or (meta.get("issue") or {}).get("raw")
            or (value.get("raw") if isinstance(value, dict) else value)
        )
        if not isinstance(quote, str) or not 2 <= len(quote := quote.strip()) <= 240:
            continue
        needle, _ = _compact(quote)
        if len(needle) < 2:
            continue
        matched = _resolve_needle(needle)
        if matched is None:
            continue
        source, exact_raw = matched
        links.append({
            **source,
            "raw": exact_raw,
            "field": path,
            "attachment_version": versions[source["attachment_id"]],
        })

    links = _sources(links)
    # Keep non-field sources + newly computed field links for this draft
    base_sources = [s for s in (preview.get("sources") or []) if not s.get("field")]
    preview["sources"] = _sources([*base_sources, *links])
    preview["field_evidence"] = [
        {**source, "label": LABELS.get(path_parts(source["field"])[-1][1], source["field"])}
        for source in links
    ]
    preview["attachment_versions"] = versions
    preview["digest"] = _digest(preview)
    return preview


def prune_field_evidence(
    field_evidence: list[dict[str, Any]] | None,
    *,
    valid_event_ids: set[str],
    edited_paths: set[str],
) -> list[dict[str, Any]]:
    """Drop stale field evidence entries when an event is removed or a field is manually overwritten in PATCH."""
    kept: list[dict[str, Any]] = []
    for item in field_evidence or []:
        fpath = item.get("field")
        if not isinstance(fpath, str) or not fpath:
            continue
        if fpath in edited_paths:
            continue
        try:
            parts = path_parts(fpath)
        except ValueError:
            continue
        if parts[0] == ("field", "events"):
            if len(parts) < 2 or parts[1][0] != "event" or parts[1][1] not in valid_event_ids:
                continue
        kept.append(item)
    return kept
