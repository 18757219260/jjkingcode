from dataclasses import dataclass
from datetime import date

import pandas as pd

from surrogate_model.adapters import SimulationResult, WeatherScenario
from surrogate_model.dataset import build_dataset


@dataclass
class FakeAdapter:
    def simulate(self, *, year, weather, transplant_date, plan):
        if plan["plan_id"] == "failed":
            return SimulationResult.failed("synthetic failure")
        return SimulationResult.succeeded(
            yield_kg_ha=5000.0 + plan["n0"],
            management_events=(),
        )


def scenario(year: int, variant: str) -> WeatherScenario:
    days = pd.date_range(f"{year}-04-20", f"{year}-10-20", freq="D")
    weather = pd.DataFrame(
        {
            "DAY": days.date,
            "TEMP": 25.0,
            "TMAX": 34.0,
            "RAIN": 0.2,
            "IRRAD": 18_000_000.0,
        }
    )
    return WeatherScenario(
        scenario_id=f"{year}_{variant}",
        source_year=year,
        variant=variant,
        weather=weather,
    )


def test_dataset_builder_crosses_plans_and_scenarios_and_separates_failures():
    plans = pd.DataFrame(
        [
            {
                "plan_id": "ok",
                "transplant_offset": 0,
                "n0": 40.0,
                "n1": 40.0,
                "n2": 40.0,
                "w0": 2.0,
                "w1": 2.0,
                "w2": 2.0,
            },
            {
                "plan_id": "failed",
                "transplant_offset": 1,
                "n0": 50.0,
                "n1": 40.0,
                "n2": 40.0,
                "w0": 2.0,
                "w1": 2.0,
                "w2": 2.0,
            },
        ]
    )
    samples, failures = build_dataset(
        plans,
        [scenario(1984, "orig"), scenario(1984, "dry")],
        FakeAdapter(),
    )

    assert len(samples) == 2
    assert len(failures) == 2
    assert set(samples["weather_scenario_id"]) == {"1984_orig", "1984_dry"}
    assert set(samples["split_group"]) == {"train"}
    assert samples["simulated_yield_kg_ha"].eq(5040.0).all()
    assert samples["transplant_doy"].eq(date(1984, 6, 5).timetuple().tm_yday).all()
    assert failures["error"].eq("synthetic failure").all()
