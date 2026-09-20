import pickle
from pathlib import Path

import numpy as np
import pandas as pd

from surrogate_model.pcse_adapter import PCSEAdapter, weather_records_to_frame


ROOT = Path(__file__).resolve().parents[3]
CONFIG = Path(__file__).resolve().parents[1] / "configs" / "pcse.yaml"
CROP_PARAMS = Path(__file__).resolve().parents[1] / "configs" / "wofost_params"
WEATHER_CACHE = (
    ROOT
    / "pcse_datawhale"
    / "phase1"
    / "outputs"
    / "datasets"
    / "weather_80_scenarios.pkl"
)


def test_pcse_adapter_runs_dvs_managed_season_and_records_actual_dates():
    with WEATHER_CACHE.open("rb") as handle:
        records = pickle.load(handle)["records"]["hist_2000"]
    weather = weather_records_to_frame(records)
    plan = pd.Series(
        {
            "plan_id": "integration",
            "transplant_offset": 0,
            "n0": 40.0,
            "n1": 40.0,
            "n2": 40.0,
            "w0": 2.0,
            "w1": 2.0,
            "w2": 2.0,
        }
    )
    adapter = PCSEAdapter.from_files(CONFIG, CROP_PARAMS)
    result = adapter.simulate(
        year=2000,
        weather=weather,
        transplant_date=pd.Timestamp("2000-06-05").date(),
        plan=plan,
    )

    assert result.success, result.error
    assert result.yield_kg_ha is not None
    assert np.isfinite(result.yield_kg_ha)
    assert result.yield_kg_ha > 0.0
    assert [event.event_name for event in result.management_events] == [
        "n0",
        "w0",
        "n1",
        "n2",
        "w1",
        "w2",
    ]
    events = {event.event_name: event for event in result.management_events}
    assert events["n0"].trigger_type == "timed"
    assert events["n0"].applied_date.isoformat() == "2000-06-05"
    assert events["n1"].actual_dvs >= 0.40
    assert events["n2"].actual_dvs >= 0.75
    assert events["w2"].actual_dvs >= 1.00


def test_pcse_adapter_rejects_out_of_range_management_before_simulation():
    adapter = PCSEAdapter.from_files(CONFIG, CROP_PARAMS)
    plan = pd.Series(
        {
            "plan_id": "invalid",
            "transplant_offset": 0,
            "n0": 40.0,
            "n1": 40.0,
            "n2": 121.0,
            "w0": 2.0,
            "w1": 2.0,
            "w2": 2.0,
        }
    )
    result = adapter.simulate(
        year=2000,
        weather=pd.DataFrame(),
        transplant_date=pd.Timestamp("2000-06-05").date(),
        plan=plan,
    )
    assert not result.success
    assert "n2 must be within" in result.error
