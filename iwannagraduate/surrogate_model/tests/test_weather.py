from datetime import date

import numpy as np
import pandas as pd

from surrogate_model.weather import WeatherPerturber


def weather_frame(year: int = 2000) -> pd.DataFrame:
    days = pd.date_range(f"{year}-05-30", f"{year}-10-16", freq="D")
    frame = pd.DataFrame(
        {
            "DAY": days.date,
            "TMIN": 20.0,
            "TMAX": 30.0,
            "TEMP": 25.0,
            "RAIN": 0.5,
            "IRRAD": 20_000_000.0,
            "VAP": 15.0,
            "WIND": 2.0,
            "E0": 0.0,
            "ES0": 0.0,
            "ET0": 0.0,
        }
    )
    frame.loc[frame["DAY"] == date(year, 6, 10), "RAIN"] = 0.0
    frame.loc[frame["DAY"] == date(year, 6, 12), "RAIN"] = 1.2
    return frame


def row(frame: pd.DataFrame, day: date) -> pd.Series:
    return frame.loc[frame["DAY"] == day].iloc[0]


def perturber() -> WeatherPerturber:
    return WeatherPerturber(latitude=32.20, elevation=10.0, angst_a=0.29, angst_b=0.49)


def test_dry_uses_final_period_multipliers_without_mutating_source():
    source = weather_frame()
    original = source.copy(deep=True)
    dry = perturber().transform(source, source_year=2000, variant="dry")

    pd.testing.assert_frame_equal(source, original)
    assert row(dry, date(2000, 5, 31))["RAIN"] == 0.5
    assert row(dry, date(2000, 6, 1))["RAIN"] == 0.25
    assert row(dry, date(2000, 7, 14))["RAIN"] == 0.25
    assert row(dry, date(2000, 7, 15))["RAIN"] == 0.05
    assert row(dry, date(2000, 8, 20))["RAIN"] == 0.05
    assert row(dry, date(2000, 8, 21))["RAIN"] == 0.25
    assert row(dry, date(2000, 10, 16))["RAIN"] == 0.5
    assert row(dry, date(2000, 7, 15))["TMAX"] == 31.5
    assert row(dry, date(2000, 7, 15))["TMIN"] == 20.8
    assert row(dry, date(2000, 7, 15))["IRRAD"] == 22_000_000.0
    assert row(dry, date(2000, 7, 15))["ET0"] > 0.0


def test_wet_classifies_original_rain_and_dims_neighbor_union_once():
    wet = perturber().transform(weather_frame(), source_year=2000, variant="wet")

    assert row(wet, date(2000, 6, 10))["RAIN"] == 0.0
    assert row(wet, date(2000, 6, 11))["RAIN"] == 0.7
    assert row(wet, date(2000, 6, 12))["RAIN"] == 1.92
    assert row(wet, date(2000, 6, 12))["IRRAD"] == 16_000_000.0
    assert row(wet, date(2000, 6, 12))["TMAX"] == 28.5
    assert row(wet, date(2000, 6, 12))["TMIN"] == 19.5


def test_heat_is_reproducible_tapered_and_physically_ordered():
    source = weather_frame()
    first = perturber().transform(source, source_year=2000, variant="heat")
    second = perturber().transform(source, source_year=2000, variant="heat")

    pd.testing.assert_frame_equal(first, second)
    assert row(first, date(2000, 7, 17))["TMAX"] == 30.0
    assert row(first, date(2000, 7, 18))["TMAX"] > 30.0
    assert row(first, date(2000, 8, 23))["TMAX"] == 30.0
    assert row(first, date(2000, 8, 10))["RAIN"] == 0.15
    assert row(first, date(2000, 8, 10))["IRRAD"] == 23_000_000.0
    assert (first["TMIN"] <= first["TEMP"]).all()
    assert (first["TEMP"] <= first["TMAX"]).all()
    assert np.isfinite(first[["E0", "ES0", "ET0"]].to_numpy()).all()
