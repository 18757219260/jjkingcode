"""领域接口回归：完整结构、轻量录入和有来源的事实校验。"""
from __future__ import annotations

import copy

import pytest

from agri_structed.events import events_from_record, normalize_events
from agri_structed.field_state import event_path
from agri_structed.parsing import date_value, measurement, standard_measurement
from agri_structed.schema import AgriRecord
from agri_structed.storage import SQLiteStore
from agri_structed.validation import RecordError, calculated_view, validate_record


CONTEXT = {"plot_name": "田块甲", "season_label": "2025", "area_mu": 2}


def preview(store, *, record=None, events=None, meta=None, context=None, **extra):
    return store.preview("u", "s", {"record": {"season_info": {"crop_type": "rice"}} if record is None else record,
        **({"events": events} if events is not None else {}), "field_meta": meta or {}, **extra},
        context=CONTEXT if context is None else context)


def commit(store, snapshot, **flags):
    return store.commit("u", "s", snapshot, confirmed=True, **flags)


def test_date_precision_without_implicit_current_year():
    assert date_value("2024年10月") == (None, "2024年10月", "month")
    assert date_value("10月12日") == (None, "10月12日", "partial")
    assert date_value("昨天")[0] is None
    assert date_value("昨天", reference_date="2025-06-02")[0] == "2025-06-01"
    assert date_value("2024-02-29")[0] == "2024-02-29"
    with pytest.raises(ValueError):
        date_value("2025-02-29")


@pytest.mark.parametrize("raw,basis,area,expected,unit", [
    ("20斤", "per_mu", None, 10, "kg"), ("100斤", "total", 2, 25, "kg"),
    ("20立方米", "total", 2, 15, "mm"), ("30斤", "total", None, 15, "kg"),
    ("3方", "unknown", None, 3, "m³"), ("2斤/亩", "unknown", None, 1, "kg"),
    ("1方每亩", "unknown", None, 1.5, "mm"), ("2厘米", "per_mu", None, 20, "mm"),
])
def test_measurements_keep_total_when_area_unknown(raw, basis, area, expected, unit):
    value = measurement({"raw": raw, "basis": basis})
    result = standard_measurement(value, area_mu=area)
    assert result["value"] == expected and result["unit"] == unit
    assert value["raw"] == raw


@pytest.mark.parametrize("value", [True, {"value": float("inf")}, {"raw": "-2斤/亩"},
    {"raw": "20斤/亩", "basis": "total"}, {"raw": "2斤", "basis": "estimated"},
    {"raw": "20斤", "value": 30, "unit": "kg"}])
def test_invalid_measurements_are_rejected(value):
    with pytest.raises(ValueError):
        measurement(value)


def test_record_accepts_unknown_wheat_subtype_and_extensions_without_switch():
    record = validate_record({"season_info": {"crop_type": "wheat"},
        "extensions": {"soil_info": {"ph": 6.5, "data_source": "soil_test"}},
        "economics_info": {"cost_records": [{"category": "种子", "amount": "80元/亩"}]}})
    assert record["season_info"]["wheat_type"] is None
    assert record["extensions"]["soil_info"]["ph"] == 6.5
    assert record["economics_info"]["cost_records"][0]["amount"]["basis"] == "per_mu"


@pytest.mark.parametrize("record", [
    {"season_info": {"crop_type": "rice", "wheat_type": "winter"}},
    {"season_info": {"crop_type": "cotton"}},
    {"sowing_info": {"field_sowing_date": "2025-10-01"}, "harvest_records": [{"date": "2025-06-01"}]},
    {"sowing_info": {"field_sowing_date": "2025-02-30"}},
    {"economics_info": {"sales_records": [{"reported_revenue": "2.4元/斤"}]}},
])
def test_record_rejects_unit_confusion_and_impossible_facts(record):
    with pytest.raises(RecordError):
        validate_record(record)


def test_record_error_has_http_contract_fields():
    error = RecordError("记录校验失败", code="invalid_record", status=422, details={"field": "date"})
    assert (error.code, error.status, error.message, error.details) == ("invalid_record", 422, "记录校验失败", {"field": "date"})


def test_storage_does_not_call_model_and_keeps_owner_isolation(tmp_path, monkeypatch):
    from jjkingcode.core import providers
    monkeypatch.setattr(providers, "stream", lambda *args, **kwargs: pytest.fail("persistence must be offline"))
    store = SQLiteStore(tmp_path)
    row = commit(store, preview(store, events=[{"category": "irrigation", "operation": "灌水", "water_quantity": "10毫米/亩"}]))
    assert store.list_records("other") == []
    with pytest.raises(RecordError):
        store.get_record("other", row["id"])
    assert row["record"]["water_management"]["records"][0]["water_quantity"]["value"] == 10


def test_context_identity_and_area_are_not_silently_overwritten(tmp_path):
    store = SQLiteStore(tmp_path)
    row = commit(store, preview(store))
    with pytest.raises(RecordError) as error:
        preview(store, record={"basic_info": {"area_mu": 3}})
    assert error.value.code == "context_conflict"
    with pytest.raises(RecordError):
        store.preview("other", "s", {}, plot_id=row["plot_id"], season_id=row["season_id"])


def test_raw_input_unknowns_and_attachment_locator_are_preserved(tmp_path):
    store = SQLiteStore(tmp_path)
    raw = "一块地收了大概两千斤"
    meta = {"harvest_records[0].quantity": {"state": "unknown", "raw": "大概两千斤", "source": "manual"}}
    snapshot = preview(store, record={"season_info": {"crop_type": "rice"}, "harvest_records": [{"quantity": {"raw": "大概两千斤"}}]},
        meta=meta, raw_inputs=[raw, raw], sources=[{"kind": "attachment", "raw": raw, "attachment_id": "a", "page": 2}])
    saved = commit(store, snapshot)
    assert saved["raw_inputs"] == [raw]
    identifier = saved["record"]["harvest_records"][0]["event_id"]
    assert saved["field_meta"][event_path(identifier, "quantity")]["raw"] == "大概两千斤"
    assert any(source.get("page") == 2 and source.get("attachment_id") == "a" for source in saved["sources"])


@pytest.mark.parametrize("category,row", [("fertilization", {}), ("irrigation", {"operation": "灌水"}),
    ("protection", {}), ("observation", {"observation": "长势正常"})])
def test_partial_operations_can_save_without_forced_followups(tmp_path, category, row):
    store = SQLiteStore(tmp_path)
    snapshot = preview(store, events=[{"category": category, "notes": "用户报告已操作，详情待补充", **row}])
    assert snapshot["status"] == "preview" and len(snapshot["questions"]) <= 2
    assert commit(store, snapshot)["record"]["metadata"]["completeness"] == "incomplete"


def test_record_arrays_and_explicit_events_are_both_preserved(tmp_path):
    store = SQLiteStore(tmp_path)
    snapshot = preview(store, record={"season_info": {"crop_type": "rice"},
        "phenology_records": [{"stage": "齐穗", "date": "2025-08-01"}]},
        events=[{"category": "observation", "date": "2025-08-02", "observation": "长势良好"}])
    saved = commit(store, snapshot)
    assert saved["record"]["phenology_records"][0]["stage"] == "齐穗"
    assert saved["record"]["scouting_records"][0]["observation"] == "长势良好"


def test_initial_record_does_not_require_full_profile_and_explicit_unknown_is_not_reasked(tmp_path):
    store = SQLiteStore(tmp_path)
    snapshot = preview(store, events=[{"category": "fertilization", "notes": "施肥"}],
        meta={"events[0].fertilizer_name": {"state": "unknown", "raw": "不记得", "source": "manual"}})
    assert not any(row["field"].endswith("fertilizer_name") for row in snapshot["questions"])
    assert not any(row["field"].endswith("sowing_date") for row in snapshot["questions"])
    assert commit(store, snapshot)
    with pytest.raises(RecordError, match="没有可保存"):
        preview(SQLiteStore(tmp_path / "empty"), record={}, context={})


def test_unknown_period_is_not_defaulted_to_topdress(tmp_path):
    store = SQLiteStore(tmp_path)
    snapshot = preview(store, events=[{"category": "fertilization", "fertilizer_name": "复合肥", "quantity": "40斤/亩"}])
    assert snapshot["record"]["fertilization_records"][0]["period"] is None
    assert commit(store, snapshot)


def test_unknown_area_preserves_total_water_without_fabricating_mm_per_mu(tmp_path):
    store = SQLiteStore(tmp_path)
    snapshot = preview(store, context={"plot_name": "田块甲", "season_label": "2025"},
        events=[{"category": "irrigation", "operation": "灌水", "water_quantity": {"raw": "20立方米", "basis": "total"}}])
    item = snapshot["calculated"]["measurements"]["water_management.records[0].water_quantity"]
    assert item == {"value": 20, "unit": "m³", "basis": "total"}
    assert commit(store, snapshot)["record"]["water_management"]["records"][0]["water_quantity"]["basis"] == "total"


def test_normalization_and_calculation_do_not_mutate_input():
    raw = {"basic_info": {"area_mu": 2}, "fertilization_records": [{"quantity": "40斤/亩", "npk_ratio": "15-15-15"}]}
    before = copy.deepcopy(raw)
    result = validate_record(raw)
    calculated_view(result)
    assert raw == before
