"""Bind an exact field quote to an owned attachment, without inventing timestamps."""
from __future__ import annotations

from .storage import LABELS, _digest, _sources
from .validation import events_from_record, field_value, is_measurement, iter_fields, path_parts


LOCATORS = ("page", "sheet", "cell_range", "start_seconds", "end_seconds")


_PAUSES = frozenset(" ，,、。；;：:！？!?\n\t\r　“”‘’")
_NUMERIC = frozenset("0123456789零〇一二三四五六七八九十百千万两点.负-－")


def _compact(text):
    # 保留小数点、负号和数字间停顿，不能把“二、三斤”改成“二三斤”。
    chars, positions = [], []
    for i, char in enumerate(text):
        if char in _PAUSES:
            continue
        if chars and chars[-1] in _NUMERIC and char in _NUMERIC and i > positions[-1] + 1:
            chars.append(" ")
            positions.append(i - 1)
        chars.append(char)
        positions.append(i)
    return "".join(chars), positions


def _quote_match(index, needle):
    text, positions = index
    start = text.find(needle)
    while start >= 0:
        end = start + len(needle)
        if not ((start and needle[0] in _NUMERIC and text[start - 1] in _NUMERIC)
                or (end < len(text) and needle[-1] in _NUMERIC and text[end] in _NUMERIC)):
            return positions[start], positions[end - 1] + 1
        start = text.find(needle, start + 1)
    return None


def bind_evidence(preview, verified, versions):
    full = []
    indexes = {id(source): _compact(source["raw"]) for source in verified}
    segments_by_attachment: dict[str, list[dict]] = {}
    for source in verified:
        if any(source.get(key) is not None for key in LOCATORS):
            segments_by_attachment.setdefault(source["attachment_id"], []).append(source)
        else:
            full.append(source)
    event_index = {ev["event_id"]: ev for ev in events_from_record(preview["record"])}
    holder = {**preview["record"], "events": event_index}
    field_meta = preview["field_meta"]
    paths = dict.fromkeys(field_meta)
    hidden = {"metadata", "event_id", "source_ids", "plot_id", "season_id", "parent_season_id", "related_event_id"}
    for _, path, parent, key in iter_fields(preview["record"], skip=hidden):
        if not is_measurement(parent) and (isinstance(parent[key], str) or is_measurement(parent[key])):
            paths[path] = None
    links = []
    for path in paths:
        meta = field_meta.get(path, {})
        if len(links) >= 120:
            break
        if meta.get("source") in {"tool_reference", "context"}:
            continue
        if path.startswith("context."):
            continue
        value = field_value(holder, path)
        quote = meta.get("raw") or (meta.get("issue") or {}).get("raw") or (
            value.get("raw") if isinstance(value, dict) else value)
        if not isinstance(quote, str) or not 2 <= len(quote := quote.strip()) <= 240:
            continue
        needle, _ = _compact(quote)
        if len(needle) < 2:
            continue
        candidates = [(source, span) for source in full if (span := _quote_match(indexes[id(source)], needle))]
        if len(candidates) != 1:
            continue
        parent, span = candidates[0]
        spans = [source for source in segments_by_attachment.get(parent["attachment_id"], ())
                 if _quote_match(indexes[id(source)], needle)]
        source = spans[0] if len(spans) == 1 and indexes[id(parent)][0].count(needle) == 1 else parent
        links.append({**source, "raw": parent["raw"][slice(*span)], "field": path,
                      "attachment_version": versions[source["attachment_id"]]})
    links = _sources(links)
    preview["sources"] = _sources([*preview["sources"], *links])
    preview["record"]["metadata"]["sources"] = preview["sources"]
    preview["field_evidence"] = [{**source, "label": LABELS.get(path_parts(source["field"])[-1][1], source["field"])} for source in links]
    preview["attachment_versions"] = versions
    preview["digest"] = _digest(preview)
    return preview
