from __future__ import annotations

import csv
import io
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from jjkingcode.core import runtime
from jjkingcode.tools import file
from jjkingcode.tools import interaction
from jjkingcode.tools import _read_with_overflow_check
from jjkingcode.tools import registry as tool_registry


# ── 1. ReadSpreadsheet and Overflow Check ──────────────────────────────────────

def test_read_spreadsheet_mode_summary_and_no_30_char_truncation(tmp_path):
    """Verify ReadSpreadsheet supports statistical summary mode and does not chop at 30 chars."""
    csv_file = tmp_path / "crop_weather.csv"
    long_desc = "在01号田块进行了晚稻抽穗扬花期叶面喷施磷酸二氢钾与吡蚜酮防虫作业，作业耗时3小时"
    long_wkt = "POLYGON((119.123456 31.123456, 119.123456 31.654321, 119.654321 31.654321, 119.123456 31.123456))"

    with open(csv_file, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["day", "tmin", "tmax", "rain", "wkt", "operation_desc"])
        for i in range(1, 151):  # > 100 rows
            rain_val = 0.0 if i % 5 != 0 else 12.5
            tmin = 20.0 + (i % 10)
            tmax = 30.0 + (i % 10)
            writer.writerow([i, tmin, tmax, rain_val, long_wkt, long_desc])

    # 1. Test data mode preserves long strings (>30 chars) and allows max_rows > 100
    res_data = file._read_excel({
        "file_path": str(csv_file),
        "mode": "data",
        "max_rows": 150,
        "max_col_width": 200,
    }, {})

    assert long_desc in res_data, "30-char truncation broke long agricultural operation description!"
    assert long_wkt in res_data, "30-char truncation broke long WKT geometry string!"
    assert "showing 150 rows" in res_data or "150" in res_data

    # 2. Test summary mode computes column stats
    res_summary = file._read_excel({
        "file_path": str(csv_file),
        "mode": "summary",
    }, {})

    assert "Spreadsheet Summary" in res_summary or "Summary" in res_summary
    assert "tmin" in res_summary
    assert "tmax" in res_summary
    assert "rain" in res_summary
    assert "min:" in res_summary or "min" in res_summary
    assert "max:" in res_summary or "max" in res_summary
    assert "mean:" in res_summary or "mean" in res_summary


def test_read_with_overflow_check_data_files_not_routed_to_paper_summary(tmp_path):
    """Verify structured data files (.csv, .json, .geojson) are not redirected to SummarizeLargeFile."""
    csv_file = tmp_path / "daily_weather_10yr.csv"
    # Create large CSV > 8000 chars
    lines = ["date,tmin,tmax,precipitation,solar_rad,rh"]
    for day in range(1, 1000):
        lines.append(f"2020-01-{day % 28 + 1:02d},15.2,28.5,0.0,18.4,75.0")
    csv_file.write_text("\n".join(lines), encoding="utf-8")

    cfg = {"model": "custom/agri-llm", "context_window": 16000, "tool_profile": "full"}
    res = _read_with_overflow_check({"file_path": str(csv_file)}, cfg)

    assert "SummarizeLargeFile" not in res, "Data file must NOT be routed to SummarizeLargeFile paper map-reduce!"
    assert "Spreadsheet Summary" in res or "ReadSpreadsheet" in res or "dedicated" in res or "script" in res


# ── 2. ReadImage Default Language and Vision Context ──────────────────────────

def test_read_image_defaults_to_chi_sim_without_queueing_unknown_model(tmp_path, monkeypatch):
    """Unknown model capability only permits a local OCR fallback."""
    from PIL import Image
    test_img = tmp_path / "field_rice.png"
    # Create small 10x10 dummy image
    img = Image.new("RGB", (10, 10), color="green")
    img.save(test_img)

    called_langs = []
    def mock_image_to_string(pil_img, lang="eng", timeout=None):
        called_langs.append(lang)
        return "水稻叶片呈轻度黄化，未见明显稻飞虱虫卵"

    fake_pytesseract = MagicMock()
    fake_pytesseract.image_to_string = mock_image_to_string
    monkeypatch.setitem(__import__("sys").modules, "pytesseract", fake_pytesseract)

    cfg = {"_session_id": "test_agri_img_sess"}
    res = file._read_image({"file_path": str(test_img)}, cfg)

    assert called_langs == ["chi_sim+eng"], "ReadImage must default to 'chi_sim+eng'"
    assert "水稻叶片" in res

    ctx = runtime.get_session_ctx("test_agri_img_sess")
    assert ctx.pending_image is None
    assert not ctx.pending_images and '_native_image' not in res.meta


# ── 3. Binary / Geospatial File Protection ────────────────────────────────────

def test_fs_read_rejects_geospatial_and_binary_formats(tmp_path):
    """Verify fs._read guards against corrupted/binary data in .tif, .shp, .gpkg, .nc, .xlsx, .pdf etc."""
    for ext in [".tif", ".tiff", ".shp", ".gpkg", ".nc", ".xlsx", ".pdf"]:
        fake_file = tmp_path / f"test_raster{ext}"
        fake_file.write_bytes(b"\x00\x01\x02\x03\x04\x05binary_data")

        res = str(file._read(str(fake_file)))
        assert res.startswith("Error"), f"fs._read should reject corrupted {ext}!"
        assert any(k in res.lower() for k in ("binary", "geospatial", "geotiff", "shapefile", "geopackage", "zip", "pdf", "error"))


# ── 4. SleepTimer Disabled in Web Sessions & Generic Tool Profiles ──────────────

def test_sleeptimer_disabled_in_web_sessions_and_generic_profiles():
    """Verify SleepTimer refuses to start in web turns and registry uses generic profiles."""
    cfg_web = {"_in_web_turn": True, "_session_id": "web_user_1"}
    res_web = interaction._sleeptimer(10, cfg_web)
    assert res_web.startswith("Error:"), "SleepTimer should be blocked in web session!"

    assert tool_registry._PROFILE_NAMES == frozenset({"full"})
    assert tool_registry.get_tool_profiles() == ["full"]
    assert len(tool_registry.get_active_tool_names()) >= 30
