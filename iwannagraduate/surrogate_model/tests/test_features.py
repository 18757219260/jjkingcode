from datetime import date

import pandas as pd
import pytest

from surrogate_model.features import compute_weather_features


def test_weather_features_use_fixed_windows_and_pcse_unit_conversions():
    transplant = date(2000, 6, 5)
    days = pd.date_range("2000-05-06", "2000-10-02", freq="D")
    weather = pd.DataFrame(
        {
            "DAY": days.date,
            "TEMP": 25.0,
            "TMAX": 34.0,
            "RAIN": 0.2,
            "IRRAD": 1_000_000.0,
        }
    )
    pre = pd.to_datetime(weather["DAY"]).between("2000-05-06", "2000-06-04")
    weather.loc[pre, "RAIN"] = 0.1
    season = pd.to_datetime(weather["DAY"]).between("2000-06-05", "2000-10-02")
    weather.loc[season & (weather.index % 10 == 0), "TMAX"] = 35.0

    features = compute_weather_features(weather, transplant)

    assert features == pytest.approx(
        {
            "pre_rain_mm": 30.0,
            "season_tmean": 25.0,
            "season_rain_mm": 240.0,
            "season_rad_mj": 120.0,
            "season_heat_days": 12,
        }
    )


def test_weather_features_reject_missing_days():
    transplant = date(2000, 6, 5)
    days = pd.date_range("2000-05-06", "2000-10-02", freq="D").delete(40)
    weather = pd.DataFrame(
        {
            "DAY": days.date,
            "TEMP": 25.0,
            "TMAX": 34.0,
            "RAIN": 0.0,
            "IRRAD": 1_000_000.0,
        }
    )
    with pytest.raises(ValueError, match="missing"):
        compute_weather_features(weather, transplant)
