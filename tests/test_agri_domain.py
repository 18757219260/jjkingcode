from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType

import pytest

from cheetahclaws.agri import AgriError, AgriService
from cheetahclaws.agri.extractor import AgriExtractor
from cheetahclaws.agri.models import DateValue, convert_measurement, validate_record


@pytest.mark.parametrize("mode", [
    "chunks_and_final", "final_only", "chunks_only", "thinking_and_final", "thinking_and_chunks",
])
def test_extractor_uses_provider_response_without_duplicate_or_thinking_text(monkeypatch, mode):
    from cheetahclaws import providers

    data = {"record": {"basic_info": {"crop_type": "rice"}}, "events": []}
    text = json.dumps(data)
    midpoint = len(text) // 2
    events = [providers.TextChunk(text[:midpoint]), providers.TextChunk(text[midpoint:])]
    if mode == "final_only":
        events = []
    if mode in {"thinking_and_final", "thinking_and_chunks"}:
        events.insert(0, providers.ThinkingChunk("先核对农户明确提供的事实。"))
    if mode not in {"chunks_only", "thinking_and_chunks"}:
        events.append(providers.AssistantTurn(text=text, tool_calls=[], in_tokens=0, out_tokens=0))

    def fake_stream(model, system, messages, tools, config):
        assert model == "zhipu/glm-4.7-flash"
        assert tools == []
        return iter(events)

    monkeypatch.setattr(providers, "stream", fake_stream)
    assert AgriExtractor().extract("测试田种水稻", model="zhipu/glm-4.7-flash") == data


def test_extractor_rejects_tool_calls_after_valid_text_chunks(monkeypatch):
    from cheetahclaws import providers

    text = json.dumps({"record": {}, "events": []})
    events = [providers.TextChunk(text), providers.AssistantTurn(text=text, tool_calls=[object()], in_tokens=0, out_tokens=0)]
    monkeypatch.setattr(providers, "stream", lambda *args: iter(events))
    with pytest.raises(ValueError, match="不允许执行工具调用"):
        AgriExtractor().extract("测试田灌水", model="zhipu/glm-4.7-flash")


def test_date_precision_and_no_implicit_year():
    month = DateValue.from_input("2024年10月", source="farmer")
    assert month.precision == "month"
    assert month.value is None
    assert month.raw == "2024年10月"
    with pytest.raises(ValueError, match="明确年份"):
        DateValue.from_input("10月12日", source="farmer")
    assert DateValue.from_input("未知", source="farmer").state == "unknown"


def test_measurements_only_convert_with_known_area_and_explicit_basis():
    assert convert_measurement("20斤", dimension="mass", basis="per_mu").value == 10
    assert convert_measurement("100斤", dimension="mass", basis="total", area_mu=2).value == 25
    assert convert_measurement("20立方米", dimension="water", basis="total", area_mu=2).value == 15
    assert convert_measurement("30斤", dimension="mass", basis="total", area_mu=None).value is None
    with pytest.raises(ValueError, match="产品量"):
        convert_measurement("20斤", dimension="nutrient", basis="per_mu")
    assert convert_measurement("3方", dimension="water", basis="unknown").value is None


def test_explicit_per_mu_measurements_override_unknown_basis_and_reject_total_conflicts():
    assert convert_measurement("20斤/亩", dimension="mass", basis="unknown").value == 10
    assert convert_measurement("20方/亩", dimension="water", basis="unknown").value == 30
    with pytest.raises(ValueError, match="基准冲突"):
        convert_measurement("20斤/亩", dimension="mass", basis="total", area_mu=2)
    with pytest.raises(ValueError, match="基准冲突"):
        convert_measurement("20方/亩", dimension="water", basis="total", area_mu=2)


def test_measurement_basis_and_explicit_per_mu_values_are_consistent():
    mass = convert_measurement("2斤/亩", dimension="mass", basis="unknown")
    water = convert_measurement("1方/亩", dimension="water", basis="unknown")

    assert (mass.value, mass.unit, mass.basis, mass.raw) == (1, "kg", "per_mu", "2斤/亩")
    assert (water.value, water.unit, water.basis, water.raw) == (1.5, "mm", "per_mu", "1方/亩")
    assert convert_measurement("2斤每亩", dimension="mass", basis="unknown").value == 1
    assert convert_measurement("1方每亩", dimension="water", basis="unknown").value == 1.5
    assert convert_measurement("20方", dimension="water", basis="total", area_mu=2).value == 15
    unallocated = convert_measurement("20方", dimension="water", basis="total")
    assert unallocated.value is None
    assert (unallocated.basis, unallocated.raw) == ("total", "20方")
    assert convert_measurement("2斤", dimension="mass", basis="per_mu").value == 1


    record = validate_record({
        "basic_info": {"crop_type": "rice", "area_mu": 2},
        "sowing_info": {"sowing_date": "2025-03-01", "seed_rate_kg_per_mu": "20斤/亩"},
        "contact": {"name": "张三", "phone": "13800000000"},
        "fertilizer_nutrients": [{"period": "base", "n": 15, "p2o5": 15, "k2o": 15,
                                  "product_name": "复合肥", "product_amount_raw": "40斤/亩"}],
        "sowing_technology": ["精量匀播"],
        "drip_tape": "播种时铺设",
    })
    assert record["sowing_info"]["seed_rate_kg_per_mu"] == 10
    assert record["contact"]["name"] == "张三"
    assert record["fertilizer_nutrients"][0]["n"] == 15
    assert record["drip_tape"] == "播种时铺设"


def test_record_does_not_mix_total_or_product_quantity_into_per_mu_values():
    with pytest.raises(ValueError, match="总量还是亩用量"):
        validate_record({"basic_info": {"crop_type": "rice"},
                         "sowing_info": {"seed_rate_kg_per_mu": "30斤"}})
    with pytest.raises(ValueError, match="体积总量"):
        validate_record({"basic_info": {"crop_type": "rice"},
                         "irrigation_records": [{"amount_mm": "20方"}]})


def test_record_preserves_standard_sales_price_unit_and_extensions():
    record = validate_record({
        "basic_info": {"crop_type": "rice"},
        "fertilizer_nutrients": [{"period": "底肥", "n": 15, "p2o5": 15, "k2o": 15,
                                  "product_name": "复合肥", "product_amount_raw": "40斤/亩"}],
        "sales_price": {"raw": "2.4元/斤", "value": 2.4, "unit": "元/斤"},
        "sowing_technology": ["导航播种", "精量匀播", "种肥同播"],
        "drip_tape": "苗后铺设",
    })
    assert record["sales_price"]["unit"] == "元/斤"
    assert record["sales_revenue_derived"] is False
    assert record["fertilizer_nutrients"][0]["period"] == "底肥"


def test_unknown_wheat_subtype_is_not_guessed():
    with pytest.raises(ValueError, match="小麦亚类"):
        validate_record({"basic_info": {"crop_type": "wheat"}})


def test_explicit_date_conflict_cannot_be_repaired_by_legacy_winter_wheat_logic():
    with pytest.raises(ValueError, match="晚于收获"):
        validate_record({
            "basic_info": {"crop_type": "winter_wheat"},
            "sowing_info": {"sowing_date": "2025-10-01"},
            "harvest_info": {"harvest_date": "2025-06-01"},
        })


def test_agri_error_exposes_http_contract_fields():
    error = AgriError("invalid_record", 422, "记录校验失败", {"field": "sowing_date"})
    assert (error.code, error.status, error.message, error.details) == (
        "invalid_record", 422, "记录校验失败", {"field": "sowing_date"})


def test_service_confirms_idempotently_and_queries_across_sessions(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("user-1", "session-a", text="麦子播种了",
                                 context={"plot_name": "田块甲", "season_label": "2025"})
    assert draft.version == 1
    service.update_draft("user-1", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice", "area_mu": 2},
                   "sowing_info": {"sowing_date": "2025-03-01"}},
        "sources": [{"kind": "text", "raw": "水稻3月1日播种", "field": "sowing_info.sowing_date"}],
    })
    saved = service.confirm_draft("user-1", draft.id, expected_version=2)
    repeated = service.confirm_draft("user-1", draft.id, expected_version=2)
    assert repeated.id == saved.id
    assert len(service.list_records("user-1")["records"]) == 1
    assert service.get_record("user-1", saved.id)["record"]["basic_info"]["crop_type"] == "rice"
    assert service.export_record("user-1", saved.id)["id"] == saved.id


def test_service_requires_soft_warning_confirmation_and_version_match(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("user-1", "session-a", context={"plot_name": "田块甲",
                                                                   "season_label": "2025"})
    current = service.update_draft("user-1", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"},
                   "harvest_info": {"yield_kg_per_mu": 1500}}
    })
    with pytest.raises(AgriError, match="软警告"):
        service.confirm_draft("user-1", draft.id, expected_version=current.version)
    with pytest.raises(AgriError, match="版本冲突"):
        service.confirm_draft("user-1", draft.id, expected_version=1, confirm_warnings=True)
    saved = service.confirm_draft("user-1", draft.id, expected_version=current.version,
                                  confirm_warnings=True)
    assert saved.id


def test_service_blocks_cross_user_access_and_stale_update(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("owner", "session")
    with pytest.raises(AgriError, match="不存在"):
        service.get_draft("other", draft.id)
    service.update_draft("owner", draft.id, 1, {"record": {"basic_info": {"crop_type": "rice"}}})
    with pytest.raises(AgriError, match="版本冲突"):
        service.update_draft("owner", draft.id, 1, {"record": {}})


def test_append_does_not_overwrite_and_reports_possible_duplicate(tmp_path):
    service = AgriService(base_dir=tmp_path)
    first = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    service.update_draft("u", first.id, 1, {"record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "irrigation", "date": "2025-06-01", "operation_type": "灌水",
                    "raw": "灌水10毫米", "amount_mm": 10}]})
    service.confirm_draft("u", first.id, expected_version=2)
    second = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    current = service.update_draft("u", second.id, 1, {"record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "irrigation", "date": "2025-06-01", "operation_type": "灌水",
                    "raw": "灌水10毫米", "amount_mm": 10}]})
    assert current.possible_duplicates
    with pytest.raises(AgriError, match="疑似重复"):
        service.confirm_draft("u", second.id, expected_version=current.version)
    confirmed = service.confirm_draft("u", second.id, expected_version=current.version,
                                      confirm_possible_duplicates=True)
    record = service.get_record("u", confirmed.id)
    assert sum(len(item["events"]) for item in service.list_records("u")["records"]) == 2


def test_concurrent_confirm_is_idempotent(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    service.update_draft("u", draft.id, 1, {"record": {"basic_info": {"crop_type": "rice"}}})
    def save():
        return service.confirm_draft("u", draft.id, expected_version=2).id
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: save(), range(2)))
    assert results[0] == results[1]
    assert len(service.list_records("u")["records"]) == 1


def test_concurrent_season_change_returns_conflict(tmp_path):
    service = AgriService(base_dir=tmp_path)
    first = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    second = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    for draft in (first, second):
        service.update_draft("u", draft.id, 1, {"record": {"basic_info": {"crop_type": "rice"}}})
    service.confirm_draft("u", first.id, revision=2)
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", second.id, revision=2)
    assert caught.value.code == "season_conflict"
    assert caught.value.status == 409


def test_structured_json_needs_no_llm_but_text_uses_empty_tool_list(monkeypatch):
    extractor = AgriExtractor()
    data = {"record": {"basic_info": {"crop_type": "rice"}}}
    result = extractor.extract(json.dumps(data, ensure_ascii=False), model=None)
    assert result["record"]["basic_info"]["crop_type"] == "rice"

    from cheetahclaws import providers

    calls = []

    def fake_stream(model, system, messages, tool_schemas, config):
        calls.append((model, tool_schemas))
        yield providers.AssistantTurn(text=json.dumps(data, ensure_ascii=False),
                                      tool_calls=[], in_tokens=0, out_tokens=0)

    monkeypatch.setattr(providers, "stream", fake_stream)
    parsed = extractor.extract("今天水稻播种", model="stub", config={})
    assert parsed["record"]["basic_info"]["crop_type"] == "rice"
    assert calls == [("stub", [])]


def test_attachment_storage_is_private_atomic_and_rejects_unsafe_names(tmp_path):
    service = AgriService(base_dir=tmp_path)
    attachment = service.save_attachment("u", "../bad.txt", "田间记录".encode(), media_type="text/plain")
    aid = attachment["attachment"]["id"]
    assert aid
    assert service.read_attachment("u", aid) == "田间记录".encode()
    with pytest.raises(AgriError, match="不存在"):
        service.read_attachment("other", aid)
    with pytest.raises(AgriError, match="类型"):
        service.save_attachment("u", "x.exe", b"bad", media_type="application/octet-stream")
    assert not (tmp_path / "bad.txt").exists()


def test_audio_attachment_storage_accepts_browser_mime_without_guessing(tmp_path):
    service = AgriService(base_dir=tmp_path)

    wav = service.save_attachment("u", "record.wav", b"wav", media_type="audio/wav")
    webm = service.save_attachment("u", "record.webm", b"webm",
                                   media_type="audio/webm;codecs=opus")

    assert wav["attachment"]["content_type"] == "audio/wav"
    assert webm["attachment"]["content_type"] == "audio/webm"
    assert service.read_attachment("u", wav["attachment"]["id"]) == b"wav"
    assert service.read_attachment("u", webm["attachment"]["id"]) == b"webm"


def test_image_and_video_attachments_are_private_and_available_without_ocr(tmp_path):
    service = AgriService(base_dir=tmp_path)
    cases = (
        ("leaf.png", "image/png", b"png-image"),
        ("leaf.jpeg", "image/jpeg", b"jpeg-image"),
        ("field.mp4", "video/mp4", b"mp4-video"),
    )

    for filename, media_type, data in cases:
        saved = service.save_attachment("u", filename, data, media_type=media_type)
        attachment = saved["attachment"]
        fetched = service.get_attachment("u", attachment["id"])
        assert fetched["attachment"]["content_type"] == media_type
        assert fetched["attachment"]["status"] == "uploaded_pending"
        assert fetched["data"] == data
        assert service.read_attachment("u", attachment["id"]) == data
        capabilities = {item["id"]: item for item in service.capabilities()["capabilities"]}
        assert capabilities["image_ocr"]["status"] == "not_ready"


def test_active_content_attachments_remain_rejected(tmp_path):
    service = AgriService(base_dir=tmp_path)
    for filename, media_type in (("image.svg", "image/svg+xml"),
                                 ("page.html", "text/html"),
                                 ("script.js", "application/javascript")):
        with pytest.raises(AgriError) as rejected:
            service.save_attachment("u", filename, b"active-content", media_type=media_type)
        assert rejected.value.status == 415


    service = AgriService(base_dir=tmp_path)
    with pytest.raises(AgriError) as executable:
        service.save_attachment("u", "payload.exe", b"bad", media_type="application/octet-stream")
    assert executable.value.status == 415
    with pytest.raises(AgriError) as mismatch:
        service.save_attachment("u", "record.wav", b"bad", media_type="application/octet-stream")
    assert mismatch.value.status == 415


def test_raw_value_and_unknown_fields_are_not_lost(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", text="一块地收了大概两千斤",
                                 context={"plot_name": "田块甲", "crop_type": "rice",
                                          "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "field_meta": {"harvest_info.yield_kg_per_mu": {"state": "unknown", "raw": "大概两千斤"}},
        "sources": [{"kind": "text", "raw": "一块地收了大概两千斤"}],
    })
    saved = service.confirm_draft("u", draft.id, expected_version=current.version, acknowledge_unknown=True)
    data = service.get_record("u", saved.id)
    assert data["field_meta"]["harvest_info.yield_kg_per_mu"]["raw"] == "大概两千斤"
    assert data["raw_inputs"] == ["一块地收了大概两千斤"]


@pytest.mark.parametrize("raw_before,raw_after", [("", ""), ("给东田追肥尿素", "给东田追肥尿素2斤/亩")])
def test_parse_supplement_fills_event_amount_keeps_id_and_can_confirm(tmp_path, raw_before, raw_after):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", text="2026年10月12日追肥尿素，用量待核对", context={
        "plot_name": "东田", "season_label": "2026", "crop_type": "rice", "area_mu": 12})

    def extract(text, **kwargs):
        event = {"category": "fertilization", "period": "topdress", "fertilizer_type": "尿素",
                 "date": "2026-10-12", "raw": raw_before}
        if "2斤/亩" in text:
            event.update({"amount_raw": "2斤/亩", "amount_basis": "per_mu", "raw": raw_after})
        return {"record": {}, "events": [event], "fields": {}}

    service.extractor.extract = extract
    initial = service.parse_draft("u", draft.id, draft.version)
    assert any(item["field"] == "events[0].amount_raw" for item in initial["questions"])
    event_id = initial["data"]["events"][0]["id"]
    reply = service.reply_draft("u", draft.id, initial.version, "本次施用尿素2斤/亩。")
    answered = service.parse_draft("u", draft.id, reply.version)
    assert len(answered["data"]["events"]) == 1
    event = answered["data"]["events"][0]
    assert event["id"] == event_id
    assert event["amount_raw"] == "2斤/亩"
    assert event["amount_basis"] == "per_mu"
    assert event["amount_kg_per_mu"] == 1
    assert not any(item["field"].startswith("events[") for item in answered["questions"])
    assert any(source["raw"] == "本次施用尿素2斤/亩。" for source in answered["sources"])
    reparsed = service.parse_draft("u", draft.id, answered.version)
    assert len(reparsed["data"]["events"]) == 1
    assert reparsed["data"]["events"][0]["id"] == event_id
    saved = service.confirm_draft("u", draft.id, reparsed.version,
                                 acknowledge_warnings=True, acknowledge_unknown=True)
    record = service.get_record("u", saved.id)
    assert record["events"][0]["id"] == event_id
    assert record["record"]["fertilization_records"][0]["amount_kg_per_mu"] == 1
    assert "2026年10月12日追肥尿素，用量待核对" in record["raw_inputs"]
    assert "本次施用尿素2斤/亩。" in record["raw_inputs"]


@pytest.mark.parametrize("field,old_value,new_value", [
    ("fertilizer_type", "尿素", "复合肥"),
    ("period", "base", "topdress"),
    ("amount_raw", "2斤/亩", "4斤/亩"),
    ("amount_basis", "per_mu", "total"),
])
def test_event_merge_does_not_drop_or_overwrite_conflicting_known_values(field, old_value, new_value):
    current = {"id": "manual-event", "category": "fertilization", "date": "2026-10-12",
               "raw": "同日施肥", field: old_value}
    extracted = {"category": "fertilization", "date": "2026-10-12", "raw": "同日施肥", field: new_value}
    merged = AgriService._merge_extracted_events([current], [extracted])
    assert len(merged) == 2
    assert merged[0]["id"] == "manual-event"
    assert merged[0][field] == old_value
    assert merged[1][field] == new_value
    assert current[field] == old_value


def test_event_merge_keeps_different_dates_and_same_day_separate_operations():
    current = {"id": "first", "category": "fertilization", "date": "2026-10-12",
               "period": "topdress", "fertilizer_type": "尿素", "amount_raw": "2斤/亩",
               "amount_basis": "per_mu", "raw": "上午施肥2斤/亩"}
    later = {**current, "id": "model-id", "raw": "下午又施肥2斤/亩"}
    other_day = {**current, "id": "model-id", "date": "2026-10-13"}
    merged = AgriService._merge_extracted_events([current], [later, other_day])
    assert len(merged) == 3
    assert merged[0]["id"] == "first"
    assert all("id" not in event for event in merged[1:])


def test_event_merge_does_not_assign_ambiguous_supplement_to_an_arbitrary_event():
    first = {"id": "morning", "category": "fertilization", "date": "2026-10-12",
             "period": "topdress", "fertilizer_type": "尿素", "raw": "上午施肥"}
    second = {**first, "id": "evening", "raw": "下午施肥"}
    supplement = {"category": "fertilization", "date": "2026-10-12", "period": "topdress",
                  "fertilizer_type": "尿素", "amount_raw": "2斤/亩", "amount_basis": "per_mu"}
    merged = AgriService._merge_extracted_events([first, second], [supplement])
    assert merged[0]["id"] == "morning" and "amount_raw" not in merged[0]
    assert merged[1]["id"] == "evening" and "amount_raw" not in merged[1]
    assert any(event.get("amount_raw") == "2斤/亩" for event in merged)


def test_event_merge_matches_canonical_fertilizer_alias_without_losing_material():
    current = {"id": "first", "category": "fertilization", "date": "2026-10-12",
               "period": "topdress", "fertilizer_type": "尿素"}
    incoming = {"category": "fertilization", "date": "2026-10-12", "period": "topdress",
                "product_name": "尿素", "product_amount_raw": "2斤/亩", "amount_basis": "per_mu"}
    merged = AgriService._merge_extracted_events([current], [incoming])
    assert len(merged) == 1
    assert merged[0]["id"] == "first"
    assert merged[0]["fertilizer_type"] == "尿素"
    assert merged[0]["amount_raw"] == "2斤/亩"


def test_parse_draft_preserves_typed_record_and_adds_extracted_values_without_losing_events(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", text="补充农事描述",
                                 context={"plot_name": "田块甲", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice", "area_mu": 2},
                   "sowing_technology": ["精量匀播"]},
        "events": [{"category": "irrigation", "date": "2025-06-02",
                    "operation_type": "灌水", "amount_mm": 10, "raw": "灌水10毫米"}],
        "field_meta": {"basic_info.area_mu": {
            "state": "known", "raw": "2", "source": "manual"}},
    })
    typed_event_id = current["data"]["events"][0]["id"]
    service.extractor.extract = lambda *args, **kwargs: {
        "record": {"basic_info": {"crop_type": "rice", "area_mu": 5},
                   "sowing_technology": ["导航播种"]},
        "events": [
            {"category": "irrigation", "date": "2025-06-02", "operation_type": "灌水",
             "amount_mm": 10, "raw": "灌水10毫米"},
            {"category": "observation", "date": "2025-06-03",
             "growth_stage_or_leaf_age": "抽穗期", "observation_notes": "长势正常",
             "raw": "抽穗期长势正常"},
        ],
        "fields": {"basic_info.area_mu": {
            "state": "known", "raw": "5", "source": "transcript"}},
    }

    parsed = service.parse_draft("u", draft.id, current.version)

    assert parsed["data"]["record"]["basic_info"]["area_mu"] == 2
    assert parsed["data"]["record"]["sowing_technology"] == ["精量匀播", "导航播种"]
    assert len(parsed["data"]["events"]) == 2
    assert parsed["data"]["events"][0]["id"] == typed_event_id
    assert len({event["id"] for event in parsed["data"]["events"]}) == 2
    assert parsed["field_meta"]["basic_info.area_mu"] == {
        "state": "known", "raw": "2", "source": "manual"}
    assert any(question["field"] == "record.basic_info.area_mu"
               for question in parsed["questions"])
    assert any(warning["field"] == "record.basic_info.area_mu"
               for warning in parsed["warnings"])


def test_parse_draft_merges_supported_fields_and_keeps_server_sources_authoritative(tmp_path, monkeypatch):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", text="农户原始输入")
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "fields": {"basic_info.area_mu": {"state": "unknown", "raw": "面积未说明"}},
    })
    service.extractor.extract = lambda *args, **kwargs: {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [],
        "fields": {"sowing_info.sowing_date": {
            "state": "unknown", "raw": "三月", "precision": "month"}},
        "sources": [{"kind": "manual", "raw": "伪造的已确认来源"}],
    }

    parsed = service.parse_draft("u", draft.id, current.version)

    assert parsed["field_meta"]["basic_info.area_mu"]["raw"] == "面积未说明"
    assert parsed["field_meta"]["sowing_info.sowing_date"] == {
        "state": "unknown", "raw": "三月", "precision": "month"}
    assert [source["raw"] for source in parsed["sources"]] == ["农户原始输入"]


def test_confirm_rejects_invalid_events_and_saves_valid_events_for_query(tmp_path):
    service = AgriService(base_dir=tmp_path)
    invalid = service.create_draft("u", "s")
    current = service.update_draft("u", invalid.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "unknown", "date": "2025-06-01", "amount_mm": 2}],
    })
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", invalid.id, expected_version=current.version)
    assert caught.value.status == 422
    assert service.list_records("u")["records"] == []

    valid = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    current = service.update_draft("u", valid.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "irrigation", "date": "2025-06-02",
                    "operation_type": "灌水", "raw": "灌水10毫米", "amount_mm": 10}],
    })
    saved = service.confirm_draft("u", valid.id, expected_version=current.version)
    queried = service.get_record("u", saved.id)
    assert queried["events"][0]["category"] == "irrigation"
    assert queried["record"]["irrigation_records"][0]["amount_mm"] == 10


def test_confirm_rejects_incomplete_event_date_without_unknown_field_meta(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s")
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "fertilization", "date": "三月", "fertilizer_type": "尿素",
                    "amount_raw": "10斤/亩", "amount_basis": "per_mu", "raw": "三月施肥"}],
    })

    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version)

    assert caught.value.status == 422
    assert service.list_records("u")["records"] == []


def test_confirm_preserves_incomplete_event_date_only_as_unknown_raw(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "fertilization", "date": "三月", "raw": "三月施肥"}],
        "fields": {
            "events[0].period": {"state": "unknown", "raw": "未明确"},
            "events[0].date": {"state": "unknown", "raw": "三月"},
            "events[0].fertilizer_type": {"state": "unknown", "raw": "记不清肥料"},
            "events[0].amount_raw": {"state": "unknown", "raw": "记不清用量"},
        },
    })

    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    queried = service.get_record("u", saved.id)

    assert queried["events"][0]["date"] == "三月"
    assert queried["field_meta"]["events[0].date"]["raw"] == "三月"
    assert queried["record"]["fertilization_records"][0]["date"] is None


def test_confirm_rejects_invalid_calendar_event_date(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s")
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "irrigation", "date": "2025-02-30", "operation_type": "灌水",
                    "amount_mm": 2}],
    })

    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version)

    assert caught.value.status == 422
    assert service.list_records("u")["records"] == []


def test_update_rejects_non_finite_event_quantity_before_persistence(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s")

    with pytest.raises(AgriError) as caught:
        service.update_draft("u", draft.id, 1, {
            "record": {"basic_info": {"crop_type": "rice"}},
            "events": [{"category": "irrigation", "date": "2025-06-01",
                        "amount_mm": float("nan")}],
        })

    assert caught.value.status == 422
    assert service.list_records("u")["records"] == []


def test_confirm_requires_unknown_metadata_for_missing_event_date(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s")
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "irrigation", "operation_type": "灌水", "amount_mm": 2, "raw": "灌水"}],
    })
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version)
    assert caught.value.status == 422


def test_confirm_accepts_missing_event_date_as_explicit_unknown(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "irrigation", "operation_type": "灌水", "amount_mm": 2, "raw": "灌水"}],
        "fields": {"events[0].date": {"state": "unknown", "raw": "未记录"}},
    })
    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    assert service.get_record("u", saved.id)["events"][0].get("date") is None


def test_event_extra_fields_are_rejected(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s")
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [{"category": "irrigation", "date": "2025-06-01", "unexpected": "data"}],
    })
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version)
    assert caught.value.status == 422


def test_observation_event_appends_without_overwriting_phenology(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"},
                   "scouting_and_phenology": {"heading_date": "2025-06-01"}},
        "events": [{"category": "observation", "date": "2025-06-02",
                    "growth_stage_or_leaf_age": "齐穗", "observation_notes": "长势良好"}],
    })
    saved = service.confirm_draft("u", draft.id, expected_version=current.version)
    record = service.get_record("u", saved.id)["record"]
    assert record["scouting_and_phenology"]["heading_date"] == "2025-06-01"
    assert record["scouting_and_phenology"]["scouting_records"][0]["observation_notes"] == "长势良好"


def test_duplicate_detection_is_scoped_to_plot_and_season(tmp_path):
    service = AgriService(base_dir=tmp_path)
    event = {"category": "irrigation", "date": "2025-06-02", "operation_type": "灌水", "amount_mm": 10}
    first = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    current = service.update_draft("u", first.id, 1,
                                   {"record": {"basic_info": {"crop_type": "rice"}}, "events": [event]})
    service.confirm_draft("u", first.id, expected_version=current.version)

    same_context = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2025"})
    same = service.update_draft("u", same_context.id, 1,
                                {"record": {"basic_info": {"crop_type": "rice"}}, "events": [event]})
    assert same.possible_duplicates

    other_plot = service.create_draft("u", "s", context={"plot_name": "田块乙", "season_label": "2025"})
    other = service.update_draft("u", other_plot.id, 1,
                                 {"record": {"basic_info": {"crop_type": "rice"}}, "events": [event]})
    assert other.possible_duplicates == []

    other_season = service.create_draft("u", "s", context={"plot_name": "田块甲", "season_label": "2026"})
    season = service.update_draft("u", other_season.id, 1,
                                  {"record": {"basic_info": {"crop_type": "rice"}}, "events": [event]})
    assert season.possible_duplicates == []


def test_initial_questions_cover_profile_but_append_does_not_force_it(tmp_path):
    service = AgriService(base_dir=tmp_path)
    initial = service.create_draft("u", "s", mode="initial")
    asked = {item["field"] for item in initial["questions"]}
    assert {"basic_info.crop_type", "context.plot_name", "basic_info.area_mu",
            "basic_info.variety_name", "sowing_info.sowing_date"} <= asked

    append = service.create_draft("u", "s", mode="append")
    append_fields = {item["field"] for item in append["questions"]}
    assert not {"basic_info.area_mu", "basic_info.variety_name", "sowing_info.sowing_date"} & append_fields


def test_parse_rejects_over_limit_but_keeps_source(tmp_path, monkeypatch):
    service = AgriService(base_dir=tmp_path)
    raw = "x" * (32 * 1024 + 1)
    draft = service.create_draft("u", "s", text=raw)
    calls = []
    service.extractor.extract = lambda *args, **kwargs: calls.append(args)

    with pytest.raises(AgriError) as caught:
        service.parse_draft("u", draft.id, draft.version)

    assert caught.value.status == 422
    assert not calls
    assert service.get_draft("u", draft.id)["sources"][0]["raw"] == raw


def test_create_draft_limits_attachment_references_without_deleting_files(tmp_path):
    service = AgriService(base_dir=tmp_path)
    attachments = [service.save_attachment("u", f"{index}.txt", b"record", media_type="text/plain")
                   for index in range(6)]
    ids = [item["attachment"]["id"] for item in attachments]

    with pytest.raises(AgriError) as caught:
        service.create_draft("u", "s", attachment_ids=ids)

    assert caught.value.status == 422
    assert all(service.read_attachment("u", aid) == b"record" for aid in ids)


def test_create_draft_deduplicates_attachment_text_without_dropping_sources(tmp_path):
    service = AgriService(base_dir=tmp_path)
    text = "2025年6月1日，水稻田灌水10毫米。"
    attachments = [
        service.save_attachment("u", filename, text.encode(), media_type="text/plain", session_id="s")
        for filename in ("first.txt", "second.txt")
    ]
    attachment_ids = [item["attachment"]["id"] for item in attachments]

    draft = service.create_draft("u", "s", text=text, attachment_ids=attachment_ids,
                                 context={"plot_name": "田块甲", "season_label": "2025"})

    assert [source["kind"] for source in draft["sources"]] == ["text", "attachment", "attachment"]
    assert [source["raw"] for source in draft["sources"]] == [text, "first.txt", "second.txt"]

    model_inputs = []
    service.extractor.extract = lambda raw, **kwargs: (
        model_inputs.append(raw) or {"record": {"basic_info": {"crop_type": "rice"}}, "events": []})
    service.parse_draft("u", draft.id, draft.version)
    assert model_inputs == [text]


def test_initial_questions_are_limited_to_five_and_reveal_next_batch_after_answers(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", mode="initial")

    assert len(draft["questions"]) == 5
    assert "context.season_label" not in {item["field"] for item in draft["questions"]}

    current = service.update_draft("u", draft.id, draft.version, {
        "record": {"basic_info": {"crop_type": "rice", "area_mu": 2, "variety_name": "南粳46"},
                   "sowing_info": {"sowing_date": "2025-04-20"}},
        "fields": {"context.plot_name": {"state": "unknown", "raw": "不记得", "source": "manual"}},
    })

    assert [item["field"] for item in current["questions"]] == ["context.season_label"]


def test_event_questions_page_at_five_and_confirmation_checks_hidden_questions(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, draft.version, {"events": [
        {"category": "observation", "date": "2025-06-01", "raw": "观察一"},
        {"category": "observation", "date": "2025-06-02", "raw": "观察二"},
        {"category": "observation", "date": "2025-06-03", "raw": "观察三"},
    ]})

    assert len(current["questions"]) == 5
    assert "events[2].observation_notes" not in {item["field"] for item in current["questions"]}
    current = service.update_draft("u", draft.id, current.version, {"fields": {
        "events[0].growth_stage_or_leaf_age": {"state": "unknown", "raw": "不记得", "source": "manual"},
        "events[0].observation_notes": {"state": "unknown", "raw": "未记录", "source": "manual"},
        "events[1].growth_stage_or_leaf_age": {"state": "unknown", "raw": "不记得", "source": "manual"},
        "events[1].observation_notes": {"state": "unknown", "raw": "未记录", "source": "manual"},
        "events[2].growth_stage_or_leaf_age": {"state": "unknown", "raw": "不记得", "source": "manual"},
    }})

    assert [item["field"] for item in current["questions"]] == ["events[2].observation_notes"]
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version,
                              acknowledge_unknown=True)
    assert caught.value.code == "questions_unanswered"


def test_initial_confirmation_blocks_unanswered_questions_and_allows_explicit_unknowns(tmp_path):
    service = AgriService(base_dir=tmp_path)
    initial = service.create_draft("u", "s", mode="initial")
    current = service.update_draft("u", initial.id, 1,
                                   {"record": {"basic_info": {"crop_type": "rice"}}})
    questions = {item["field"] for item in service.get_draft("u", initial.id)["questions"]}
    assert {"context.plot_name", "context.season_label", "basic_info.area_mu", "basic_info.variety_name",
            "sowing_info.sowing_date"} <= questions
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", initial.id, expected_version=current.version)
    assert caught.value.status == 422
    assert caught.value.code == "questions_unanswered"

    current = service.update_draft("u", initial.id, current.version, {
        "fields": {
            "context.plot_name": {"state": "unrecorded", "raw": "不记得地块名称"},
            "context.season_label": {"state": "unknown", "raw": "不记得作季"},
            "basic_info.area_mu": {"state": "unknown", "raw": "不清楚面积"},
            "basic_info.variety_name": {"state": "unknown", "raw": "不记得品种"},
            "sowing_info.sowing_date": {"state": "unknown", "raw": "不记得播种日期",
                                          "precision": "unknown"},
        }
    })
    saved = service.confirm_draft("u", initial.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    assert saved.id


def test_initial_season_is_required_or_explicitly_unknown(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", mode="initial",
                                 context={"plot_name": "田块甲", "area_mu": 2, "crop_type": "rice"})
    assert "context.season_label" in {item["field"] for item in draft["questions"]}
    current = service.update_draft("u", draft.id, draft.version, {
        "record": {"basic_info": {"variety_name": "南粳46"},
                   "sowing_info": {"sowing_date": "2025-04-20"}}
    })
    with pytest.raises(AgriError) as unanswered:
        service.confirm_draft("u", draft.id, expected_version=current.version)
    assert unanswered.value.code == "questions_unanswered"

    current = service.update_draft("u", draft.id, current.version, {
        "fields": {"context.season_label": {"state": "unknown", "raw": "记不清作季"}}
    })
    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    record = service.get_record("u", saved.id)
    assert record["context"]["season_label"] == "未指定作季"
    assert record["field_meta"]["context.season_label"]["source"] == "unknown"


    service = AgriService(base_dir=tmp_path)
    empty = service.create_draft("u", "s")
    current = service.update_draft("u", empty.id, 1, {
        "fields": {"basic_info.area_mu": {"state": "unknown", "raw": "面积未知"}}
    })
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", empty.id, expected_version=current.version,
                              acknowledge_unknown=True)
    assert caught.value.status == 422
    assert caught.value.code == "empty_confirmation"

    contact_only = service.create_draft("u", "s")
    contact = service.update_draft("u", contact_only.id, 1,
                                   {"record": {"contact": {"name": "农户"}}})
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", contact_only.id, expected_version=contact.version)
    assert caught.value.status == 422


def test_unknown_wheat_subtype_can_be_saved_with_real_event_without_guessing(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "wheat"}},
        "events": [{"category": "irrigation", "date": "2025-06-02",
                    "operation_type": "灌水", "amount_mm": 10, "raw": "灌水10毫米"}],
        "fields": {"basic_info.crop_type": {
            "state": "unknown", "raw": "小麦", "source": "manual"}},
    })

    assert "basic_info.crop_type" in {item["field"] for item in current["questions"]}
    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    stored = service.get_record("u", saved.id)

    assert stored["record"]["basic_info"]["crop_type"] is None
    assert stored["field_meta"]["basic_info.crop_type"] == {
        "state": "unknown", "raw": "小麦", "source": "manual"}
    assert stored["record"]["irrigation_records"][0]["amount_mm"] == 10
    assert stored["context"].get("crop_type") is None


def test_wheat_subtype_still_requires_explicit_unknown_or_specific_crop(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s")
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "wheat"}},
    })

    assert "basic_info.crop_type" in {item["field"] for item in current["questions"]}
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version,
                              acknowledge_unknown=True)
    assert caught.value.status == 422

    specific = service.create_draft("u", "s", context={
        "plot_name": "田块乙", "area_mu": 2, "season_label": "2025"})
    selected = service.update_draft("u", specific.id, 1, {
        "record": {"basic_info": {"crop_type": "winter_wheat"}},
    })
    saved = service.confirm_draft("u", specific.id, expected_version=selected.version)
    assert service.get_record("u", saved.id)["record"]["basic_info"]["crop_type"] == "winter_wheat"


def test_question_is_cleared_when_farmer_answers_unknown_field(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", mode="initial",
                                 context={"plot_name": "东一田", "area_mu": 2.5,
                                          "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"variety_name": "南粳46"},
                   "sowing_info": {"sowing_date": "2025-04-20"}}
    })

    saved = service.confirm_draft("u", draft.id, expected_version=current.version)
    stored = service.get_record("u", saved.id)
    context = service.context("u")
    plot = next(item for item in context["plots"] if item["id"] == draft["plot_id"])
    season = next(item for item in context["seasons"] if item["id"] == draft["season_id"])

    assert stored["record"]["basic_info"]["management_zone"] == plot["name"] == "东一田"
    assert stored["record"]["basic_info"]["area_mu"] == plot["area_mu"] == 2.5
    assert stored["record"]["basic_info"]["crop_type"] == season["crop_type"] == "rice"
    assert stored["field_meta"]["basic_info.management_zone"]["source"] == "context"
    assert stored["field_meta"]["basic_info.area_mu"]["source"] == "context"
    assert stored["field_meta"]["basic_info.crop_type"]["source"] == "context"


def test_context_values_cannot_overwrite_conflicting_farmer_profile(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "东一田", "area_mu": 2,
                                                       "crop_type": "rice"})
    with pytest.raises(AgriError) as caught:
        service.update_draft("u", draft.id, 1, {
            "record": {"basic_info": {"area_mu": 3, "crop_type": "rice",
                                        "management_zone": "东一田"}}
        })
    assert caught.value.status == 409
    assert caught.value.code == "context_conflict"


def test_ui_record_prefixed_incomplete_sowing_date_is_preserved_as_unknown(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"},
                   "sowing_info": {"sowing_date": "10月"},
                   "scouting_and_phenology": {"scouting_records": [{
                       "date": "9月", "growth_stage_or_leaf_age": "抽穗",
                       "observation_notes": "长势正常"}]}},
        "fields": {
            "record.sowing_info.sowing_date": {
                "state": "unknown", "raw": "10月", "precision": "month", "source": "manual"},
            "record.scouting_and_phenology.scouting_records[0].date": {
                "state": "unknown", "raw": "9月", "precision": "month", "source": "manual"},
        },
    })

    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    stored = service.get_record("u", saved.id)

    assert stored["record"]["sowing_info"]["sowing_date"] is None
    assert stored["record"]["scouting_and_phenology"]["scouting_records"][0]["date"] is None
    assert stored["field_meta"]["record.sowing_info.sowing_date"] == {
        "state": "unknown", "raw": "10月", "precision": "month", "source": "manual"}
    assert stored["field_meta"]["record.scouting_and_phenology.scouting_records[0].date"] == {
        "state": "unknown", "raw": "9月", "precision": "month", "source": "manual"}


def test_crop_year_and_incomplete_sowing_date_precision_are_preserved(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", mode="initial",
                                 context={"plot_name": "东一田", "area_mu": 2,
                                          "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_year": 2025, "variety_name": "南粳46"},
                   "sowing_info": {"sowing_date": None}},
        "fields": {"sowing_info.sowing_date": {
            "state": "unknown", "raw": "10月12日", "precision": "month"}},
    })

    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    record = service.get_record("u", saved.id)
    assert record["record"]["basic_info"]["crop_year"] == 2025
    assert record["record"]["sowing_info"]["sowing_date"] is None
    assert record["field_meta"]["sowing_info.sowing_date"]["raw"] == "10月12日"
    assert record["field_meta"]["sowing_info.sowing_date"]["precision"] == "month"


def test_ui_event_payloads_normalize_and_confirm_to_once_and_extension_records(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "田块甲", "area_mu": 2,
                                                       "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "events": [
            {"category": "fertilization", "date": "2025-06-01", "period": "topdress",
             "product_name": "复合肥", "npk_ratio": "15-15-15", "n": 15, "p2o5": 15, "k2o": 15,
             "amount_raw": "20斤/亩", "amount_basis": "per_mu", "method": "撒施",
             "raw": "每亩施20斤复合肥"},
            {"category": "irrigation", "date": "2025-06-02", "operation_type": "灌水",
             "amount_raw": "20立方米", "amount_basis": "total", "method": "漫灌",
             "raw": "总灌水20方"},
            {"category": "plant_protection", "date": "2025-06-03", "target": "稻飞虱",
             "pesticide_name": "药剂甲", "amount_raw": "30毫升/亩", "amount_basis": "per_mu",
             "method": "喷施", "raw": "每亩喷30毫升"},
        ]
    })
    assert "fertilizer_nutrients" not in current["data"]

    saved = service.confirm_draft("u", draft.id, expected_version=current.version)
    stored = service.get_record("u", saved.id)
    record = stored["record"]

    fertilization = record["fertilization_records"][0]
    assert fertilization["fertilizer_type"] == "复合肥"
    assert fertilization["amount_kg_per_mu"] == 10
    assert fertilization["application_method"] == "撒施"
    nutrient = record["fertilizer_nutrients"][0]
    assert nutrient["npk_ratio"] == "15-15-15"
    assert (nutrient["n"], nutrient["p2o5"], nutrient["k2o"]) == (15, 15, 15)
    assert nutrient["product_amount_raw"] == "20斤/亩"
    assert nutrient["amount_basis"] == "per_mu"
    assert nutrient["product_amount_kg_per_mu"] == 10
    assert stored["events"][0]["amount_raw"] == "20斤/亩"
    assert stored["events"][0]["amount_basis"] == "per_mu"
    assert record["irrigation_records"][0]["amount_mm"] == 15
    assert stored["events"][1]["amount_basis"] == "total"
    assert record["plant_protection_records"][0]["dosage"] == "30毫升/亩"
    assert stored["events"][2]["category"] == "protection"


def test_canonical_ui_event_fields_confirm_to_once_records_and_npk_extensions(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {"events": [
        {"category": "fertilization", "date": "2025-06-01", "period": "topdress",
         "fertilizer_type": "复合肥", "n": 15, "p2o5": 15, "k2o": 15,
         "amount_raw": "20斤/亩", "amount_basis": "per_mu", "application_method": "撒施"},
        {"category": "irrigation", "date": "2025-06-02", "operation_type": "灌水",
         "amount_raw": "20立方米", "amount_basis": "total"},
        {"category": "protection", "date": "2025-06-03", "target": "稻飞虱",
         "pesticide_name": "药剂甲", "dosage": "30毫升/亩", "application_method": "喷施",
         "amount_raw": "30毫升/亩", "amount_basis": "per_mu"},
    ]})

    saved = service.confirm_draft("u", draft.id, expected_version=current.version)
    record = service.get_record("u", saved.id)["record"]

    assert record["fertilization_records"][0]["fertilizer_type"] == "复合肥"
    assert record["fertilization_records"][0]["amount_kg_per_mu"] == 10
    nutrient = record["fertilizer_nutrients"][0]
    assert (nutrient["n"], nutrient["p2o5"], nutrient["k2o"]) == (15, 15, 15)
    assert nutrient["product_name"] == "复合肥"
    assert nutrient["product_amount_kg_per_mu"] == 10
    assert record["irrigation_records"][0]["operation_type"] == "灌水"
    assert record["irrigation_records"][0]["amount_mm"] == 15
    protection = record["plant_protection_records"][0]
    assert (protection["target"], protection["pesticide_name"], protection["dosage"],
            protection["application_method"]) == ("稻飞虱", "药剂甲", "30毫升/亩", "喷施")


def test_unknown_fertilization_period_is_preserved_and_acknowledged_without_defaulting_to_base(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {"events": [{
        "category": "fertilization", "date": "2025-06-01", "period": "unknown",
        "fertilizer_type": "复合肥", "amount_raw": "20斤/亩", "amount_basis": "per_mu",
        "n": 15, "p2o5": 15, "k2o": 15, "raw": "施复合肥"}]})

    assert current["data"]["events"][0]["period"] == "unknown"
    assert current["field_meta"]["events[0].period"]["state"] == "unknown"
    assert "events[0].period" in {item["field"] for item in current["questions"]}
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version)
    assert caught.value.code == "unknowns_unacknowledged"

    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    record = service.get_record("u", saved.id)["record"]
    assert record["fertilization_records"][0]["period"] is None
    assert record["fertilizer_nutrients"][0]["period"] == "unknown"


@pytest.mark.parametrize("period_input", [None, ""])
def test_missing_or_blank_fertilization_period_requires_follow_up(tmp_path, period_input):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    event = {"category": "fertilization", "date": "2025-06-01",
             "fertilizer_type": "复合肥", "amount_raw": "20斤/亩",
             "amount_basis": "per_mu", "raw": "施复合肥"}
    if period_input is not None:
        event["period"] = period_input
    current = service.update_draft("u", draft.id, 1, {"events": [event]})

    assert "events[0].period" in {item["field"] for item in current["questions"]}
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version,
                              acknowledge_unknown=True)
    assert caught.value.code == "questions_unanswered"


@pytest.mark.parametrize("state", ["unknown", "unrecorded", "not_implemented"])
def test_explicit_unknown_fertilization_period_can_be_acknowledged(tmp_path, state):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "events": [{"category": "fertilization", "date": "2025-06-01",
                    "fertilizer_type": "复合肥", "amount_raw": "20斤/亩",
                    "amount_basis": "per_mu", "raw": "施复合肥"}],
        "fields": {"events[0].period": {"state": state, "raw": "未明确时期", "source": "manual"}},
    })
    assert "events[0].period" not in {item["field"] for item in current["questions"]}

    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    stored = service.get_record("u", saved.id)
    assert stored["field_meta"]["events[0].period"]["state"] == state
    assert stored["record"]["fertilization_records"][0]["period"] is None
    assert stored["record"]["fertilizer_nutrients"][0]["period"] == "unknown"


@pytest.mark.parametrize("period", ["base", "topdress"])
def test_known_fertilization_periods_confirm_normally(tmp_path, period):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "events": [{"category": "fertilization", "date": "2025-06-01", "period": period,
                    "fertilizer_type": "复合肥", "amount_raw": "20斤/亩",
                    "amount_basis": "per_mu", "raw": "施复合肥"}],
    })
    assert "events[0].period" not in {item["field"] for item in current["questions"]}

    saved = service.confirm_draft("u", draft.id, expected_version=current.version)
    stored = service.get_record("u", saved.id)
    assert stored["record"]["fertilization_records"][0]["period"] == period
    assert stored["record"]["fertilizer_nutrients"][0]["period"] == period


def test_missing_event_details_ask_only_for_present_events_and_block_confirmation(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [
            {"category": "fertilization", "date": "2025-06-01", "amount_raw": "20斤",
             "amount_basis": "unknown", "raw": "施肥"},
            {"category": "irrigation", "date": "2025-06-02", "raw": "灌水"},
            {"category": "protection", "date": "2025-06-03", "raw": "打药"},
            {"category": "observation", "date": "2025-06-04", "raw": "观察"},
        ],
    })

    questions = {item["field"]: item["message"] for item in current["questions"]}
    assert {
        "events[0].period", "events[0].fertilizer_type", "events[0].amount_basis",
        "events[1].operation_type", "events[1].amount_raw",
    } <= questions.keys()
    assert len(questions) == 5
    assert "events[2].target" not in questions
    assert "没施肥" in questions["events[0].fertilizer_type"]
    assert "未实施" in questions["events[0].fertilizer_type"]
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version,
                              acknowledge_unknown=True)
    assert caught.value.code == "questions_unanswered"


def test_explicit_unknown_event_details_can_be_acknowledged_and_no_event_means_no_fertilizer(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [
            {"category": "fertilization", "date": "2025-06-01", "amount_raw": "20斤",
             "amount_basis": "unknown", "raw": "施肥"},
            {"category": "irrigation", "date": "2025-06-02", "raw": "灌水"},
            {"category": "protection", "date": "2025-06-03", "raw": "打药"},
        ],
    })
    current = service.update_draft("u", draft.id, current.version, {"fields": {
        "events[0].period": {"state": "unknown", "raw": "未明确时期", "source": "manual"},
        "events[0].fertilizer_type": {"state": "unknown", "raw": "记不清肥料", "source": "manual"},
        "events[0].amount_basis": {"state": "unknown", "raw": "不清楚亩用量还是总量", "source": "manual"},
        "events[0].amount_kg_per_mu": {"state": "unknown", "raw": "无法换算", "source": "manual"},
        "events[1].operation_type": {"state": "unknown", "raw": "记不清灌溉方式", "source": "manual"},
        "events[1].amount_raw": {"state": "unrecorded", "raw": "未记录水量", "source": "manual"},
        "events[2].target": {"state": "unknown", "raw": "不清楚防治对象", "source": "manual"},
        "events[2].pesticide_name": {"state": "unknown", "raw": "不清楚药剂", "source": "manual"},
        "events[2].dosage": {"state": "not_implemented", "raw": "当时未实施施药", "source": "manual"},
    }})

    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    stored = service.get_record("u", saved.id)
    assert stored["field_meta"]["events[2].dosage"]["state"] == "not_implemented"
    assert stored["events"][0]["category"] == "fertilization"

    no_fertilizer = service.create_draft("u", "s", context={
        "plot_name": "田块乙", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    empty_events = service.update_draft("u", no_fertilizer.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}}, "events": []})
    assert not any(item["field"].startswith("events[") for item in empty_events["questions"])


def test_answering_event_followups_clears_questions_and_unknown_states(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={
        "plot_name": "田块甲", "area_mu": 2, "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "events": [
            {"category": "fertilization", "date": "三月", "raw": "施肥"},
            {"category": "irrigation", "date": "2025-06-02", "raw": "灌水"},
            {"category": "protection", "date": "2025-06-03", "raw": "打药"},
        ],
        "fields": {
            "events[0].date": {"state": "unknown", "raw": "三月"},
            "events[0].fertilizer_type": {"state": "unknown", "raw": "待确认"},
            "events[0].amount_raw": {"state": "unknown", "raw": "待确认"},
            "events[1].operation_type": {"state": "unknown", "raw": "待确认"},
            "events[1].amount_raw": {"state": "unknown", "raw": "待确认"},
            "events[2].target": {"state": "unknown", "raw": "待确认"},
            "events[2].pesticide_name": {"state": "unknown", "raw": "待确认"},
            "events[2].dosage": {"state": "unknown", "raw": "待确认"},
        },
    })
    answered = service.update_draft("u", draft.id, current.version, {
        "events": [
            {"category": "fertilization", "date": "2025-06-01", "period": "topdress",
             "fertilizer_type": "尿素", "amount_raw": "20斤/亩", "amount_basis": "unknown", "raw": "施20斤尿素"},
            {"category": "irrigation", "date": "2025-06-02", "operation_type": "灌水",
             "amount_raw": "10毫米", "amount_basis": "per_mu", "raw": "灌水10毫米"},
            {"category": "protection", "date": "2025-06-03", "target": "稻飞虱",
             "pesticide_name": "药剂甲", "dosage": "30毫升/亩", "raw": "防治稻飞虱"},
        ],
    })

    assert not any(item["field"].startswith("events[") for item in answered["questions"])
    assert all(answered["field_meta"][field]["state"] == "known" for field in (
        "events[0].date", "events[0].period", "events[0].fertilizer_type", "events[0].amount_raw",
        "events[1].operation_type", "events[1].amount_raw", "events[2].target",
        "events[1].amount_raw", "events[2].target", "events[2].pesticide_name",
        "events[2].dosage"))


def test_total_ui_event_amount_without_area_stays_unknown_until_acknowledged(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "田块甲", "crop_type": "rice",
                                                       "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "events": [{"category": "irrigation", "date": "2025-06-02", "operation_type": "灌水",
                    "amount_raw": "20立方米", "amount_basis": "total", "method": "漫灌",
                    "raw": "总灌水20方"}]
    })
    assert "events[0].amount_mm" in {item["field"] for item in current["questions"]}
    with pytest.raises(AgriError) as caught:
        service.confirm_draft("u", draft.id, expected_version=current.version)
    assert caught.value.code == "unknowns_unacknowledged"

    saved = service.confirm_draft("u", draft.id, expected_version=current.version,
                                  acknowledge_unknown=True)
    stored = service.get_record("u", saved.id)
    assert stored["events"][0]["amount_mm"] is None
    assert stored["events"][0]["amount_raw"] == "20立方米"
    assert stored["events"][0]["amount_basis"] == "total"
    assert stored["field_meta"]["events[0].amount_mm"]["raw"] == "20立方米"
    assert stored["field_meta"]["events[0].amount_mm"]["basis"] == "total"
    assert stored["record"]["irrigation_records"][0]["amount_mm"] is None


def test_ui_explicit_per_mu_units_override_unknown_and_conflict_with_total_basis(tmp_path):
    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "田块甲", "area_mu": 2,
                                                       "crop_type": "rice", "season_label": "2025"})
    current = service.update_draft("u", draft.id, 1, {
        "events": [
            {"category": "fertilization", "date": "2025-06-01", "period": "topdress",
             "product_name": "尿素", "amount_raw": "20斤/亩", "amount_basis": "unknown", "raw": "20斤/亩尿素"},
            {"category": "irrigation", "date": "2025-06-02", "operation_type": "灌水",
             "amount_raw": "20方/亩", "amount_basis": "unknown", "raw": "20方/亩灌水"},
        ]
    })
    saved = service.confirm_draft("u", draft.id, expected_version=current.version)
    stored = service.get_record("u", saved.id)
    assert stored["events"][0]["amount_kg_per_mu"] == 10
    assert stored["events"][0]["amount_basis"] == "per_mu"
    assert stored["events"][1]["amount_mm"] == 30
    assert stored["events"][1]["amount_basis"] == "per_mu"
    assert stored["field_meta"]["events[0].amount_kg_per_mu"]["basis"] == "per_mu"

    conflict = service.create_draft("u", "s", context={"plot_name": "田块乙", "area_mu": 2,
                                                           "crop_type": "rice", "season_label": "2025"})
    with pytest.raises(AgriError) as caught:
        service.update_draft("u", conflict.id, 1, {
            "events": [{"category": "fertilization", "date": "2025-06-01",
                        "amount_raw": "20斤/亩", "amount_basis": "total", "raw": "冲突量纲"}]
        })
    assert caught.value.status == 422


    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s", context={"plot_name": "田块甲", "area_mu": 2,
                                                       "crop_type": "rice", "season_label": "2025"})
    with pytest.raises(AgriError) as negative:
        service.update_draft("u", draft.id, 1, {"events": [{
            "category": "fertilization", "date": "2025-06-01", "amount_raw": "-2斤/亩",
            "amount_basis": "per_mu", "raw": "负数施肥"}]})
    assert negative.value.status == 422

    with pytest.raises(AgriError) as basis:
        service.update_draft("u", draft.id, 1, {"events": [{
            "category": "irrigation", "date": "2025-06-01", "amount_raw": "2毫米",
            "amount_basis": "estimated", "raw": "灌水"}]})
    assert basis.value.status == 422


    service = AgriService(base_dir=tmp_path)
    draft = service.create_draft("u", "s")
    manual = service.update_draft("u", draft.id, 1, {
        "record": {"basic_info": {"crop_type": "rice"}},
        "fields": {"basic_info.crop_type": {"state": "unknown", "raw": "未明确", "source": "manual"}},
    })
    assert manual["field_meta"]["basic_info.crop_type"]["source"] == "manual"
    with pytest.raises(AgriError) as caught:
        service.update_draft("u", draft.id, manual.version, {
            "record": {"basic_info": {"crop_type": "rice"}},
            "fields": {"basic_info.crop_type": {"state": "known", "source": "farmer_confirmed"}},
        })
    assert caught.value.status == 422
