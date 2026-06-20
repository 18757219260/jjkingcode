# tests/test_schema.py
import pytest
from datetime import date
from pydantic import ValidationError
from schema import (
    FarmerSurveyRecord, CropRecord, FertilizationRecord,
    IrrigationRecord, LLMResponse,
    clean_and_parse_date, clean_and_parse_float,
)


class TestSelfHealingParsers:
    def test_date_iso(self):
        assert clean_and_parse_date("2025-03-15") == date(2025, 3, 15)
    def test_date_chinese(self):
        assert clean_and_parse_date("6月20号") == date(2026, 6, 20)
    def test_date_month_only(self):
        assert clean_and_parse_date("10月") == date(2026, 10, 15)
    def test_date_none_returns_none(self):
        assert clean_and_parse_date(None) is None
    def test_date_invalid_raises(self):
        with pytest.raises(ValueError): clean_and_parse_date("abc")
    def test_float_normal(self):
        assert clean_and_parse_float("20") == 20.0
    def test_float_none(self):
        assert clean_and_parse_float(None) is None
    def test_float_rejects_unit(self):
        with pytest.raises(ValueError): clean_and_parse_float("2袋")


class TestFertilizationRecord:
    def test_normal(self):
        f = FertilizationRecord(fertilizer_name="尿素", amount_jin_per_mu=20.0)
        assert f.amount_jin_per_mu == 20.0
    def test_overdose_raises(self):
        with pytest.raises(ValidationError):
            FertilizationRecord(fertilizer_name="尿素", amount_jin_per_mu=500.0)
    def test_nonstd_raises(self):
        with pytest.raises(ValidationError):
            FertilizationRecord(amount_jin_per_mu="2袋")
    def test_date_self_heal(self):
        f = FertilizationRecord(date="6月20号")
        assert f.date == date(2026, 6, 20)


class TestCropRecord:
    def test_timeline_conflict(self):
        with pytest.raises(ValidationError):
            CropRecord(crop_type="wheat", planting_date=date(2025,6,1), harvest_date=date(2025,5,1))
    def test_yield_range(self):
        with pytest.raises(ValidationError):
            CropRecord(crop_type="wheat", yield_jin_per_mu=2000.0)
    def test_stage_date_mismatch(self):
        with pytest.raises(ValidationError):
            CropRecord(crop_type="wheat", filling_stage=date(2025,3,15))


class TestLLMResponse:
    def test_erased_field(self):
        r = LLMResponse(erased=["wheat.area_mu"])
        assert r.erased == ["wheat.area_mu"]
