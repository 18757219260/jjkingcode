"""Bind an exact field quote to an owned attachment, without inventing timestamps."""
from __future__ import annotations

from .storage import LABELS, _digest, _sources
from .validation import events_from_record, field_value, is_measurement, iter_fields, path_parts


LOCATORS = ("page", "sheet", "cell_range", "start_seconds", "end_seconds")


def _matches(source, quote):
    return isinstance(source.get("raw"), str) and quote in source["raw"]


def bind_evidence(preview, verified, versions):
    full = [source for source in verified if not any(source.get(key) is not None for key in LOCATORS)]
    segments = [source for source in verified if source not in full]
    holder = {**preview["record"], "events": events_from_record(preview["record"])}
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
        candidates = [source for source in full if _matches(source, quote)]
        if len(candidates) != 1:
            continue
        parent = candidates[0]
        spans = [source for source in segments if source["attachment_id"] == parent["attachment_id"] and _matches(source, quote)]
        # ASR segment offsets refer to the recognizer output, not arbitrary edits
        # made to the transcript. A unique quote must occur in both to use it.
        if len(spans) == 1:
            source = spans[0]
        else:
            source = parent
        links.append({**source, "raw": quote, "field": path, "attachment_version": versions[source["attachment_id"]]})
    links = _sources(links)
    preview["sources"] = _sources([*preview["sources"], *links])
    preview["record"]["metadata"]["sources"] = preview["sources"]
    preview["field_evidence"] = [{**source, "label": LABELS.get(path_parts(source["field"])[-1][1], source["field"])} for source in links]
    preview["attachment_versions"] = versions
    preview["digest"] = _digest(preview)
    return preview
