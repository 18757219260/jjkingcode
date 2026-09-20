from pathlib import Path

import pandas as pd

from surrogate_model.dataset import TRAIN_YEARS
from surrogate_model.scenarios import build_weather_scenarios
from surrogate_model.weather import WeatherPerturber


class FakeWeatherSource:
    def load_year(self, year: int) -> pd.DataFrame:
        days = pd.date_range(f"{year}-01-01", f"{year}-12-31", freq="D")
        return pd.DataFrame(
            {
                "DAY": days.date,
                "TMIN": 20.0,
                "TMAX": 30.0,
                "TEMP": 25.0,
                "RAIN": 0.2,
                "IRRAD": 20_000_000.0,
                "VAP": 15.0,
                "WIND": 2.0,
                "E0": 0.3,
                "ES0": 0.3,
                "ET0": 0.3,
            }
        )


def test_scenario_builder_adds_variants_only_for_training_years_and_caches(tmp_path: Path):
    scenarios = build_weather_scenarios(
        FakeWeatherSource(),
        years=[1984, 1985],
        training_years=TRAIN_YEARS,
        perturber=WeatherPerturber(
            latitude=32.2, elevation=21.7, angst_a=0.29, angst_b=0.49
        ),
        cache_dir=tmp_path,
    )

    assert [scenario.scenario_id for scenario in scenarios] == [
        "1984_orig",
        "1984_dry",
        "1984_wet",
        "1984_heat",
        "1985_orig",
    ]
    assert len(list(tmp_path.glob("*.pkl"))) == 5
    assert len(list(tmp_path.glob("*.json"))) == 5
    assert all(scenario.source_year in {1984, 1985} for scenario in scenarios)
    assert scenarios[0].weather.equals(
        FakeWeatherSource().load_year(1984)
    )


def test_scenario_cache_refreshes_when_source_weather_changes(tmp_path: Path):
    perturber = WeatherPerturber(
        latitude=32.2, elevation=21.7, angst_a=0.29, angst_b=0.49
    )
    build_weather_scenarios(
        FakeWeatherSource(),
        years=[1985],
        training_years=TRAIN_YEARS,
        perturber=perturber,
        cache_dir=tmp_path,
    )

    class ChangedSource(FakeWeatherSource):
        def load_year(self, year: int) -> pd.DataFrame:
            weather = super().load_year(year)
            weather["RAIN"] = 0.3
            return weather

    refreshed = build_weather_scenarios(
        ChangedSource(),
        years=[1985],
        training_years=TRAIN_YEARS,
        perturber=perturber,
        cache_dir=tmp_path,
    )
    assert refreshed[0].weather["RAIN"].eq(0.3).all()
