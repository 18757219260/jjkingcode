"""辅助资料契约回归；模拟响应只用于离线断言，不作为联网成功证据。"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import subprocess
import sys
import time

import pytest

from agri_structed.storage import SQLiteStore
from agri_structed.tools import geo_soil, variety, weather
from agri_structed.validation import RecordError


CONTEXT = {"plot_name": "公开验收地块", "crop_type": "rice", "season_label": "2024测试季"}


def soil_response():
    return {"properties": {"layers": [
        {"name": name, "depths": [{"label": "0-5cm", "values": {"mean": value}}]}
        for name, value in (("clay", 220), ("sand", 147), ("soc", 234), ("phh2o", 75), ("bdod", 123))
    ]}}


def test_soil_reference_is_a_legal_preview_payload_and_survives_confirmation(tmp_path, monkeypatch):
    def http_get(url, params, timeout=20):
        if url == geo_soil.SG_URL:
            return soil_response()
        assert url == geo_soil.OM_URL
        return {"current": {"time": "2024-06-03T12:00", "soil_moisture_0_to_7cm": 0.324}}

    monkeypatch.setattr(geo_soil, "http_get", http_get)
    result = geo_soil.get_soil_snapshot(120.50, 33.30, use_cache=False)
    assert result["found"] and result["soil_found"] and result["moisture_found"]
    assert result["cache"] is False
    data = result["data"]
    soil = data["record"]["extensions"]["soil_info"]
    assert soil["ph"] == 7.5
    assert soil["bulk_density_g_per_cm3"] == 1.23
    assert soil["organic_matter_g_per_kg"] == 40.3
    assert "SoilGrids" in soil["data_source"] and "参考" in soil["data_source"]
    assert "soil_test_available" not in soil
    assert "available_n_mg_per_kg" not in soil
    assert "soil_moisture_pct" not in soil
    assert all(info["source"] == "tool_reference" for info in data["field_meta"].values())
    assert data["sources"][0]["kind"] == "structured"
    assert "0-7" in data["sources"][0]["raw"]
    assert "2024-06-03T12:00" in data["sources"][0]["raw"]

    store = SQLiteStore(tmp_path / "agri")
    preview = store.preview("owner", "session", data, context=CONTEXT)
    assert not store.db_path.exists()
    with pytest.raises(RecordError, match="明确确认"):
        store.commit("owner", "session", preview)
    assert not store.db_path.exists()
    saved = store.commit("owner", "session", preview, confirmed=True)
    record = store.get_record("owner", saved["id"])
    assert record["record"]["extensions"]["soil_info"]["ph"] == 7.5
    assert record["field_meta"]["extensions.soil_info.ph"]["source"] == "tool_reference"
    assert any(source.get("processor") == "geo_soil" for source in record["sources"])


def weather_response(dates):
    return {"latitude": 33.25, "longitude": 120.50, "timezone": "Asia/Shanghai",
            "daily_units": {"temperature_2m_max": "°C", "temperature_2m_min": "°C", "precipitation_sum": "mm"},
            "daily": {"time": dates, "temperature_2m_max": [28.0] * len(dates),
                      "temperature_2m_min": [19.0] * len(dates), "precipitation_sum": [2.5] * len(dates)}}


def test_weather_day_returns_traceable_preview_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(weather, "http_get_json", lambda url, params: weather_response(["2024-06-01"]))
    result = weather.do_day(120.50, 33.30, dt.date(2024, 6, 1))
    assert result["found"] and result["tmax"] == 28.0 and result["precip"] == 2.5
    assert result["kind"] == "historical_reference"
    data = result["data"]
    reference = data["record"]["extensions"]["weather_ref"]
    assert reference.startswith(weather.ARCHIVE_URL) and "start_date=2024-06-01" in reference
    source = json.loads(data["sources"][0]["raw"])
    assert source["reference"]["kind"] == "historical_grid_reference"
    assert source["reference"]["grid_coordinates"] == {"lon": 120.50, "lat": 33.25}
    store = SQLiteStore(tmp_path / "agri")
    snapshot = store.preview("owner", "session", data, context=CONTEXT)
    saved = store.commit("owner", "session", snapshot, confirmed=True)
    assert saved["record"]["extensions"]["weather_ref"] == reference
    assert saved["field_meta"]["extensions.weather_ref"]["source"] == "tool_reference"


def test_weather_archive_has_real_file_reference_and_complete_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr(weather, "http_get_json", lambda url, params: weather_response(["2024-06-01", "2024-06-02", "2024-06-03"]))
    ref = tmp_path / "artifacts" / "weather.json"
    first = weather.do_update(ref, 120.50, 33.30, dt.date(2024, 6, 1), dt.date(2024, 6, 3), False)
    assert first["found"] and first["appended"] == 3 and first["network_fetched"] is True
    assert first["data"]["record"]["extensions"]["weather_ref"] == str(ref.resolve())
    assert first["archive_sha256"] == hashlib.sha256(ref.read_bytes()).hexdigest()
    archive = weather.load_ref(ref)
    assert [row["date"] for row in archive["daily"]] == ["2024-06-01", "2024-06-02", "2024-06-03"]
    assert all(row["kind"] == "historical_reference" for row in archive["daily"])
    assert archive["reference"]["kind"] == "historical_grid_reference"
    finalized = weather.do_update(ref, 120.50, 33.30, None, dt.date(2024, 6, 3), True)
    assert finalized["status"] == "complete" and finalized["network_fetched"] is False
    store = SQLiteStore(tmp_path / "agri")
    snapshot = store.preview("owner", "session", finalized["data"], context=CONTEXT)
    saved = store.commit("owner", "session", snapshot, confirmed=True)
    assert saved["record"]["extensions"]["weather_ref"] == str(ref.resolve())


def test_moisture_still_works_when_soilgrids_has_no_coverage(monkeypatch):
    def http_get(url, params, timeout=20):
        if url == geo_soil.SG_URL:
            return {"properties": {"layers": []}}
        return {"current": {"time": "2024-06-03T12:00", "soil_moisture_0_to_7cm": 0.324}}
    monkeypatch.setattr(geo_soil, "http_get", http_get)
    result = geo_soil.get_soil_snapshot(118.78, 32.05, use_cache=False)
    assert result["found"] and not result["soil_found"] and result["moisture_found"] and result["partial"]
    assert result["soil_moisture_pct"] == 32.4
    assert "soil_info" not in result["data"]["record"]["extensions"]
    assert result["warnings"]
    assert "0-7cm" in result["data"]["sources"][0]["raw"]


@pytest.mark.parametrize("args", [[], ["--lon", "999", "--lat", "33"], ["--name", "无法解析地名"]])
def test_soil_cli_failure_has_json_and_nonzero_exit(args, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["geo_soil.py", *args])
    monkeypatch.setattr(geo_soil, "geocode", lambda name: None)
    with pytest.raises(SystemExit) as error:
        geo_soil.main()
    assert error.value.code == 1
    assert json.loads(capsys.readouterr().out)["found"] is False


@pytest.mark.parametrize("entry", ["broken", {"ts": None, "data": {}},
    {"ts": time.time(), "data": {"soil_ph": float("nan")}}])
def test_invalid_soil_cache_is_discarded_and_refetched(tmp_path, monkeypatch, entry):
    path = tmp_path / "cache.json"
    path.write_text(json.dumps({"soil:v2:120.5,33.3": entry}), encoding="utf-8")
    monkeypatch.setattr(geo_soil, "CACHE_PATH", str(path))
    monkeypatch.setattr(geo_soil, "http_get", lambda url, params, timeout=20: soil_response())
    result = geo_soil.get_soil_snapshot(120.50, 33.30, include_moisture=False)
    assert result["found"] and result["soil_found"] and result["cache"] is False
    assert result["data"]["record"]["extensions"]["soil_info"]["ph"] == 7.5


@pytest.mark.parametrize("case", ["empty", "missing_day", "duplicate", "null", "nan", "boolean", "negative_rain", "inverted_temperature", "wrong_units"])
def test_bad_weather_response_cannot_create_archive(tmp_path, monkeypatch, case):
    dates = ["2024-06-01", "2024-06-02", "2024-06-03"]
    response = weather_response(dates)
    if case == "empty":
        response = weather_response([])
    elif case == "missing_day":
        response = weather_response(["2024-06-01", "2024-06-03"])
    elif case == "duplicate":
        response["daily"]["time"][1] = "2024-06-01"
    elif case in ("null", "nan", "boolean"):
        response["daily"]["temperature_2m_max"][0] = {"null": None, "nan": float("nan"), "boolean": True}[case]
    elif case == "negative_rain":
        response["daily"]["precipitation_sum"][0] = -1
    elif case == "inverted_temperature":
        response["daily"]["temperature_2m_min"][0] = 40
    else:
        response["daily_units"]["precipitation_sum"] = "inch"
    monkeypatch.setattr(weather, "http_get_json", lambda url, params: response)
    ref = tmp_path / "weather.json"
    with pytest.raises(ValueError):
        weather.do_update(ref, 120.50, 33.30, dt.date(2024, 6, 1), dt.date(2024, 6, 3), False)
    assert not ref.exists()


def test_bad_archive_or_new_coordinates_do_not_overwrite_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(weather, "http_get_json", lambda url, params: weather_response(["2024-06-01", "2024-06-02", "2024-06-03"]))
    ref = tmp_path / "weather.json"
    weather.do_update(ref, 120.50, 33.30, dt.date(2024, 6, 1), dt.date(2024, 6, 3), False)
    original = ref.read_bytes()
    with pytest.raises(ValueError, match="坐标"):
        weather.do_update(ref, 121, 33, None, dt.date(2024, 6, 4), False)
    assert ref.read_bytes() == original
    broken = json.loads(original)
    broken["daily"].pop(1)
    ref.write_text(json.dumps(broken), encoding="utf-8")
    original = ref.read_bytes()
    with pytest.raises(ValueError, match="保留原文件"):
        weather.do_update(ref, 120.50, 33.30, None, dt.date(2024, 6, 4), False)
    assert ref.read_bytes() == original


def test_future_weather_day_has_no_success_payload(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("未来日期不应发起历史资料请求")
    monkeypatch.setattr(weather, "http_get_json", unexpected)
    result = weather.do_day(120.50, 33.30, dt.date.today() + dt.timedelta(days=1))
    assert result["found"] is False and "data" not in result


@pytest.mark.parametrize("bad", ["ph_range", "properties_shape"])
def test_invalid_soil_service_response_cannot_become_standard_data(monkeypatch, bad):
    response = soil_response()
    if bad == "ph_range":
        response["properties"]["layers"][3]["depths"][0]["values"]["mean"] = 141
    else:
        response["properties"] = ["not an object"]
    monkeypatch.setattr(geo_soil, "http_get", lambda url, params, timeout=20: response)
    result = geo_soil.get_soil_snapshot(120.50, 33.30, use_cache=False, include_moisture=False)
    assert result["found"] is False and result["soil_found"] is False
    assert "data" not in result and result["warnings"]


def test_soil_cache_concurrent_multiprocess_writes_preserve_all_keys(tmp_path, monkeypatch):
    cache_path = tmp_path / "cache.json"
    script = (
        "import sys; "
        "from agri_structed.tools import geo_soil; "
        "geo_soil.CACHE_PATH = sys.argv[1]; "
        "geo_soil.manage_cache(sys.argv[2], {'soil_ph': 6.5, 'soil_texture': '壤土'})"
    )
    keys = [f"soil:v2:120.{idx},33.{idx}" for idx in range(6)]
    procs = [
        subprocess.Popen([sys.executable, "-c", script, str(cache_path), key])
        for key in keys
    ]
    for proc in procs:
        assert proc.wait(timeout=15) == 0

    assert (tmp_path / "cache.json.lock").exists()
    stored = json.loads(cache_path.read_text(encoding="utf-8"))
    assert set(keys) <= set(stored)
    monkeypatch.setattr(geo_soil, "CACHE_PATH", str(cache_path))
    for key in keys:
        assert geo_soil.manage_cache(key) == {"soil_ph": 6.5, "soil_texture": "壤土"}


def test_soil_cli_clear_cache_removes_cache_cleanly(tmp_path, monkeypatch, capsys):
    cache_path = tmp_path / "cache.json"
    monkeypatch.setattr(geo_soil, "CACHE_PATH", str(cache_path))
    geo_soil.manage_cache("soil:v2:120.5,33.3", {"soil_ph": 7.0})
    assert cache_path.exists()
    monkeypatch.setattr(sys, "argv", ["geo_soil.py", "--clear-cache"])
    geo_soil.main()
    assert json.loads(capsys.readouterr().out) == {"cleared": True}
    assert not cache_path.exists()


def test_variety_lookup_exact_ambiguous_and_missing():
    exact = variety.lookup("南粳46")
    assert exact["found"] is True and exact["name"] == "南粳46"
    assert exact["crop"] == "rice" and exact["yield_jin_per_mu_min"] <= exact["yield_jin_per_mu_max"]

    ambiguous = variety.lookup("南粳")
    assert ambiguous["found"] is False and ambiguous["ambiguous"] is True
    assert "南粳46" in ambiguous["candidates"]

    missing = variety.lookup("不存在品种XYZ")
    assert missing == {"found": False, "query": "不存在品种XYZ"}
