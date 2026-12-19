"""Pure domain algebra for v2 incremental agronomy drafts, atomic Measurement merges, and 3-way rebase."""
from __future__ import annotations

import copy
import math
from typing import Any

from .schema import measurement as parse_measurement
from .validation import RecordError, is_measurement, meaningful


DRAFT_SCHEMA_VERSION = 2

MEASUREMENT_PROFILE_PATHS = frozenset({
    "sowing_info.seed_quantity",
    "tillage_info.straw_quantity",
})

PROFILE_DICT_SECTIONS = frozenset({
    "basic_info",
    "season_info",
    "tillage_info",
    "sowing_info",
    "water_management",
    "extensions",
})

PROFILE_NESTED_CONTAINERS = frozenset({
    "extensions.soil_info",
    "extensions.sampling_location",
})

PROFILE_SECTIONS = PROFILE_DICT_SECTIONS | {"notes"}

_EVENT_SKIP_KEYS = frozenset({
    "tillage_info.operations",
    "water_management.records",
    "economics_info",
    "fertilization_records",
    "plant_protection_records",
    "scouting_records",
    "phenology_records",
    "harvest_records",
    "metadata",
})

_ABSENT = object()


def _comparison_key(value: Any):
    if isinstance(value, dict):
        return frozenset((k, _comparison_key(v)) for k, v in value.items())
    if isinstance(value, list):
        return tuple(_comparison_key(v) for v in value)
    return value


def _is_measurement_path(path: str, value: Any) -> bool:
    return path in MEASUREMENT_PROFILE_PATHS or is_measurement(value)


def _normalize_measurement_input(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return copy.deepcopy(value)
    parsed = parse_measurement(value)
    if not isinstance(parsed, dict):
        raise RecordError("计量字段格式无效", code="invalid_payload")
    return parsed


def merge_measurement(
    old: dict[str, Any] | None,
    new: Any,
    *,
    intent: str = "correct",
    path: str = "",
) -> dict[str, Any] | None:
    """
    Merge two Measurement value objects atomically.

    Invariants:
    - `bounds` is an atomic [low, high] interval, never list-appended.
    - `value` and `bounds` are strictly mutually exclusive.
    - Changing value/bounds/unit/basis in `correct` mode without a new `raw` clears stale `raw`
      so downstream schema consistency checks do not drop the corrected value.
    - Explicit `new is None` clears the measurement in `correct` mode.
    """
    if new is None:
        return None if intent == "correct" else copy.deepcopy(old)

    incoming = _normalize_measurement_input(new)
    has_new_bounds = incoming.get("bounds") is not None
    has_new_value = incoming.get("value") is not None
    if has_new_bounds and has_new_value:
        raise RecordError("区间需要有序的上下限，不能同时填单值", code="invalid_payload")

    if not isinstance(old, dict) or not old:
        result = copy.deepcopy(incoming)
        if has_new_bounds:
            result.pop("value", None)
        elif has_new_value:
            result.pop("bounds", None)
        return result

    merged = copy.deepcopy(old)
    old_has_bounds = merged.get("bounds") is not None
    old_has_value = merged.get("value") is not None

    if intent == "supplement":
        if has_new_bounds:
            if old_has_value or (old_has_bounds and list(merged["bounds"]) != list(incoming["bounds"])):
                raise RecordError(
                    f"补充内容与原值冲突：{path or 'measurement'}；确为纠错时请使用 correct",
                    code="event_conflict",
                    status=409,
                )
            merged["bounds"] = list(incoming["bounds"])
            merged.pop("value", None)
        elif has_new_value:
            if old_has_bounds or (
                old_has_value and not math.isclose(float(merged["value"]), float(incoming["value"]), rel_tol=1e-9)
            ):
                raise RecordError(
                    f"补充内容与原值冲突：{path or 'measurement'}；确为纠错时请使用 correct",
                    code="event_conflict",
                    status=409,
                )
            merged["value"] = incoming["value"]
            merged.pop("bounds", None)

        for key in ("unit", "basis", "raw"):
            inc_val = incoming.get(key)
            if not meaningful(inc_val):
                continue
            prev_val = merged.get(key)
            if meaningful(prev_val) and prev_val != inc_val:
                raise RecordError(
                    f"补充内容与原值冲突：{path}.{key}；确为纠错时请使用 correct",
                    code="event_conflict",
                    status=409,
                )
            merged[key] = copy.deepcopy(inc_val)
        merged.setdefault("basis", "unknown")
        return merged

    # intent == "correct"
    numeric_changed = False
    if has_new_bounds:
        new_bounds = list(incoming["bounds"])
        if not old_has_bounds or list(merged["bounds"]) != new_bounds:
            numeric_changed = True
        merged["bounds"] = new_bounds
        merged.pop("value", None)
    elif has_new_value:
        if old_has_bounds or not old_has_value or not math.isclose(float(merged["value"]), float(incoming["value"]), rel_tol=1e-9):
            numeric_changed = True
        merged["value"] = incoming["value"]
        merged.pop("bounds", None)

    unit_changed = False
    if "unit" in incoming:
        if incoming["unit"] is None:
            if merged.get("unit") is not None:
                unit_changed = True
            merged.pop("unit", None)
        else:
            if merged.get("unit") != incoming["unit"]:
                unit_changed = True
            merged["unit"] = incoming["unit"]

    basis_changed = False
    inc_basis = incoming.get("basis")
    if inc_basis in ("per_mu", "total"):
        if merged.get("basis") != inc_basis:
            basis_changed = True
        merged["basis"] = inc_basis
    elif merged.get("basis") not in ("per_mu", "total"):
        merged["basis"] = "unknown"

    if "raw" in incoming and incoming["raw"] is not None:
        merged["raw"] = incoming["raw"]
    elif "raw" in incoming and incoming["raw"] is None:
        merged.pop("raw", None)
    elif numeric_changed or unit_changed or basis_changed:
        # Stale raw text from an earlier value/unit/basis would conflict on re-validation.
        merged.pop("raw", None)

    return merged


def collect_explicit_null_paths(raw_profile: dict[str, Any]) -> set[str]:
    """Record leaf profile paths explicitly set to None in raw input before date normalization."""
    nulls: set[str] = set()
    if not isinstance(raw_profile, dict):
        return nulls

    def _walk(node: dict[str, Any], prefix: str) -> None:
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else key
            if path in _EVENT_SKIP_KEYS:
                continue
            if value is None:
                nulls.add(path)
            elif isinstance(value, dict) and (path in PROFILE_DICT_SECTIONS or path in PROFILE_NESTED_CONTAINERS):
                _walk(value, path)

    _walk(raw_profile, "")
    return nulls


def extract_profile_patch(
    validated_profile: dict[str, Any],
    *,
    explicit_null_paths: set[str] | None = None,
) -> dict[str, Any]:
    """
    Extract a sparse profile patch containing ONLY fields supplied in this turn.

    - Keys explicitly set to None in `explicit_null_paths` are preserved as `None` (clear intent).
    - Non-null values from `validated_profile` are preserved.
    - Empty container dicts are omitted so untouched sections are absent from the patch.
    """
    nulls = explicit_null_paths or set()
    patch: dict[str, Any] = {}

    def _extract_dict(node: dict[str, Any], prefix: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else key
            if path in _EVENT_SKIP_KEYS:
                continue
            if value is None:
                if path in nulls:
                    out[key] = None
                continue
            if isinstance(value, dict) and not _is_measurement_path(path, value) and (
                path in PROFILE_DICT_SECTIONS or path in PROFILE_NESTED_CONTAINERS
            ):
                sub = _extract_dict(value, path)
                if sub:
                    out[key] = sub
                elif path in nulls:
                    out[key] = None
            else:
                out[key] = copy.deepcopy(value)
        return out

    for section in PROFILE_SECTIONS:
        if section not in validated_profile and not any(p == section or p.startswith(section + ".") for p in nulls):
            continue
        if section == "notes":
            if "notes" in validated_profile and isinstance(validated_profile["notes"], list):
                patch["notes"] = copy.deepcopy(validated_profile["notes"])
            elif "notes" in nulls:
                patch["notes"] = []
            continue
        sec_val = validated_profile.get(section)
        if sec_val is None:
            if section in nulls:
                patch[section] = None
            continue
        if isinstance(sec_val, dict):
            extracted = _extract_dict(sec_val, section)
            # Also inject explicit nulls whose keys might have been dropped during tolerant validation
            for npath in nulls:
                if npath.startswith(section + "."):
                    parts = npath.split(".")
                    if len(parts) == 2 and parts[1] not in extracted:
                        extracted[parts[1]] = None
                    elif len(parts) == 3:
                        sub_dict = extracted.setdefault(parts[1], {})
                        if isinstance(sub_dict, dict) and parts[2] not in sub_dict:
                            sub_dict[parts[2]] = None
            if extracted:
                patch[section] = extracted

    return patch


def merge_profile_patch(
    old_patch: dict[str, Any],
    new_patch: dict[str, Any],
    *,
    conflicts: list[dict[str, Any]] | None = None,
    prefix: str = "",
) -> dict[str, Any]:
    """Compose two sparse profile patches (preserving explicit None clears and atomic Measurements)."""
    result = copy.deepcopy(old_patch or {})
    for key, new_val in (new_patch or {}).items():
        path = f"{prefix}.{key}" if prefix else key
        old_present = key in result
        old_val = result.get(key)

        if new_val is None:
            if conflicts is not None and old_present and meaningful(old_val):
                conflicts.append({"field": path, "message": f"{path}：原值 {old_val!r} → 本次清空，请核对。"})
            result[key] = None
            continue

        if path == "notes" and isinstance(new_val, list):
            if isinstance(old_val, list) and old_val:
                old_keys = {_comparison_key(x) for x in old_val}
                new_keys = {_comparison_key(x) for x in new_val}
                if conflicts is not None and not old_keys.issubset(new_keys):
                    conflicts.append({
                        "field": "notes",
                        "message": f"notes：原备注 {len(old_val)} 条 → 本次 {len(new_val)} 条，请核对。",
                    })
            result[key] = copy.deepcopy(new_val)
            continue

        if _is_measurement_path(path, new_val) or (old_present and _is_measurement_path(path, old_val)):
            merged_m = merge_measurement(old_val if isinstance(old_val, dict) else None, new_val, intent="correct", path=path)
            if conflicts is not None and meaningful(old_val) and meaningful(merged_m) and old_val != merged_m:
                conflicts.append({"field": path, "message": f"{path}：原值 {old_val!r} → 本次 {merged_m!r}，请核对。"})
            result[key] = merged_m
            continue

        if isinstance(new_val, dict) and (path in PROFILE_DICT_SECTIONS or path in PROFILE_NESTED_CONTAINERS):
            base_sub = old_val if isinstance(old_val, dict) else {}
            result[key] = merge_profile_patch(base_sub, new_val, conflicts=conflicts, prefix=path)
            continue

        if conflicts is not None and meaningful(old_val) and meaningful(new_val) and old_val != new_val:
            conflicts.append({"field": path, "message": f"{path}：原值 {old_val!r} → 本次 {new_val!r}，请核对。"})
        result[key] = copy.deepcopy(new_val)

    return result


def apply_profile_patch(
    base_profile: dict[str, Any],
    patch: dict[str, Any],
    *,
    conflicts: list[dict[str, Any]] | None = None,
    prefix: str = "",
) -> dict[str, Any]:
    """
    Overlay a sparse `profile_patch` onto the latest DB profile.

    - Keys absent from `patch` keep `base_profile` unchanged.
    - Keys explicitly set to `None` in `patch` are cleared from the resulting profile.
    - Measurement fields use `merge_measurement` (never generic dict/list merge).
    """
    result = copy.deepcopy(base_profile or {})
    for key, new_val in (patch or {}).items():
        path = f"{prefix}.{key}" if prefix else key
        old_val = result.get(key)

        if new_val is None:
            if conflicts is not None and meaningful(old_val):
                conflicts.append({"field": path, "message": f"{path}：原值 {old_val!r} → 本次清空，请核对。"})
            result.pop(key, None)
            continue

        if path == "notes" and isinstance(new_val, list):
            if isinstance(old_val, list) and old_val:
                old_keys = {_comparison_key(x) for x in old_val}
                new_keys = {_comparison_key(x) for x in new_val}
                if conflicts is not None and not old_keys.issubset(new_keys):
                    conflicts.append({
                        "field": "notes",
                        "message": f"notes：原备注 {len(old_val)} 条 → 本次 {len(new_val)} 条，请核对。",
                    })
            result[key] = copy.deepcopy(new_val)
            continue

        if _is_measurement_path(path, new_val) or _is_measurement_path(path, old_val):
            merged_m = merge_measurement(old_val if isinstance(old_val, dict) else None, new_val, intent="correct", path=path)
            if conflicts is not None and meaningful(old_val) and meaningful(merged_m) and old_val != merged_m:
                conflicts.append({"field": path, "message": f"{path}：原值 {old_val!r} → 本次 {merged_m!r}，请核对。"})
            if merged_m is None:
                result.pop(key, None)
            else:
                result[key] = merged_m
            continue

        if isinstance(new_val, dict) and (path in PROFILE_DICT_SECTIONS or path in PROFILE_NESTED_CONTAINERS):
            base_sub = old_val if isinstance(old_val, dict) else {}
            merged_sub = apply_profile_patch(base_sub, new_val, conflicts=conflicts, prefix=path)
            if merged_sub:
                result[key] = merged_sub
            else:
                result.pop(key, None)
            continue

        if conflicts is not None and meaningful(old_val) and meaningful(new_val) and old_val != new_val:
            conflicts.append({"field": path, "message": f"{path}：原值 {old_val!r} → 本次 {new_val!r}，请核对。"})
        result[key] = copy.deepcopy(new_val)

    return result


def iter_profile_patch_leaves(patch: dict[str, Any], prefix: str = ""):
    """Yield `(dot_path, value)` for every concrete leaf (including explicit None) in a sparse `profile_patch`."""
    for key, value in (patch or {}).items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and not _is_measurement_path(path, value) and (
            path in PROFILE_DICT_SECTIONS or path in PROFILE_NESTED_CONTAINERS
        ):
            if not value:
                continue
            yield from iter_profile_patch_leaves(value, path)
        else:
            yield path, value


def get_profile_leaf(profile: dict[str, Any], dot_path: str) -> Any:
    """Read a dot-separated leaf path from a profile dict, returning None if absent."""
    cur: Any = profile
    for part in dot_path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def capture_base_profile_values(base_profile: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Snapshot ONLY the base DB values for leaf paths touched by `patch`."""
    snapshot: dict[str, Any] = {}
    for path, _ in iter_profile_patch_leaves(patch):
        snapshot[path] = copy.deepcopy(get_profile_leaf(base_profile, path))
    return snapshot


def _values_equal(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    return a == b


def detect_rebase_conflicts(
    *,
    draft: dict[str, Any],
    latest_profile: dict[str, Any],
    latest_events_by_id: dict[str, dict[str, Any]],
    latest_season: dict[str, Any],
    latest_eff_area_mu: float | None,
) -> list[dict[str, str]]:
    """
    Detect true 3-way conflicts when a draft's target season advanced from `base_version` to latest DB state.

    Returns an empty list if the draft delta is disjoint from external DB changes and safe to rebase on PATCH.
    """
    conflicts: list[dict[str, str]] = []
    profile_patch = draft.get("profile_patch") or {}
    base_values = draft.get("base_profile_values") or {}

    # 1. Profile field overlap check
    for path, desired in iter_profile_patch_leaves(profile_patch):
        # Identity display fields synced from season row are checked via season constraints below
        if path in {"basic_info.plot_id", "basic_info.plot_name", "basic_info.area_mu", "season_info.season_id", "season_info.season_label"}:
            continue
        base_val = base_values.get(path)
        latest_val = get_profile_leaf(latest_profile, path)
        if not _values_equal(latest_val, base_val) and not _values_equal(latest_val, desired):
            conflicts.append({
                "field": path,
                "message": f"字段 {path} 已被其他操作更新（基线：{base_val!r}，最新：{latest_val!r}，本稿：{desired!r}）",
            })

    # 2. Crop type / subtype compatibility against latest season
    s_patch = profile_patch.get("season_info") if isinstance(profile_patch.get("season_info"), dict) else {}
    for key in ("crop_type", "wheat_type"):
        if key in s_patch and s_patch[key] is not None and latest_season.get(key) and latest_season[key] != s_patch[key]:
            conflicts.append({
                "field": f"season_info.{key}",
                "message": f"作季 {key} 已变更为 {latest_season[key]!r}，与草稿 {s_patch[key]!r} 冲突",
            })

    # 3. Event revision overlap check for supplement/correct events
    area_sensitive = False
    for ev in draft.get("events") or []:
        eid = ev.get("event_id")
        intent = ev.get("intent", "add")
        scope = ev.get("parcel_scope") or "unknown"
        if scope == "whole_season":
            area_sensitive = True
        for qty_key in ("quantity", "water_quantity", "dosage", "amount", "reported_revenue"):
            q = ev.get(qty_key)
            if isinstance(q, dict) and q.get("basis") == "total":
                area_sensitive = True
        if intent in ("supplement", "correct") and eid and ev.get("base_revision_no") is not None:
            latest_ev = latest_events_by_id.get(eid)
            base_rev = ev.get("base_revision_no")
            if latest_ev is None or latest_ev.get("is_voided"):
                conflicts.append({
                    "field": f"events[{eid}]",
                    "message": f"目标农事事件 {eid} 已被删除或作废，无法继续修改",
                })
            elif int(latest_ev.get("revision_no", 1)) != int(base_rev):
                conflicts.append({
                    "field": f"events[{eid}]",
                    "message": f"目标农事事件 {eid} 已被其他操作修改（修订号 {base_rev} → {latest_ev.get('revision_no')}）",
                })

    # 4. Effective area change check if draft contains area-sensitive calculations
    base_area = draft.get("base_effective_area_mu")
    if area_sensitive and not _values_equal(base_area, latest_eff_area_mu):
        conflicts.append({
            "field": "basic_info.area_mu",
            "message": f"作季有效面积已变更（{base_area} → {latest_eff_area_mu} 亩），影响本稿总量或亩均计算，请重新核对",
        })

    return conflicts
