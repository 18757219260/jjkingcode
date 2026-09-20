from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd


FEATURE_COLUMNS = [
    "pre_rain_mm",
    "season_tmean",
    "season_rain_mm",
    "season_rad_mj",
    "season_heat_days",
    "transplant_doy",
    "n0",
    "n1",
    "n2",
    "w0",
    "w1",
    "w2",
]


def compute_weather_features(
    weather: pd.DataFrame, transplant_date: date
) -> dict[str, float | int]:
    required = {"DAY", "TEMP", "TMAX", "RAIN", "IRRAD"}
    missing_columns = required.difference(weather.columns)
    if missing_columns:
        raise ValueError(f"weather is missing columns: {sorted(missing_columns)}")

    frame = weather.loc[:, sorted(required)].copy()
    frame["DAY"] = pd.to_datetime(frame["DAY"])
    if frame["DAY"].duplicated().any():
        raise ValueError("weather contains duplicate days")
    frame = frame.set_index("DAY").sort_index()

    pre_start = transplant_date - timedelta(days=30)
    season_end = transplant_date + timedelta(days=119)
    expected = pd.date_range(pre_start, season_end, freq="D")
    actual = frame.index.intersection(expected)
    if len(actual) != len(expected):
        missing = expected.difference(frame.index)
        raise ValueError(f"weather is missing {len(missing)} required days")

    selected = frame.loc[expected]
    values = selected[["TEMP", "TMAX", "RAIN", "IRRAD"]].to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("weather contains non-finite values")
    if (selected[["RAIN", "IRRAD"]] < 0.0).any().any():
        raise ValueError("weather contains negative rain or radiation")

    pre = selected.iloc[:30]
    season = selected.iloc[30:]
    return {
        "pre_rain_mm": float(pre["RAIN"].sum() * 10.0),
        "season_tmean": float(season["TEMP"].mean()),
        "season_rain_mm": float(season["RAIN"].sum() * 10.0),
        "season_rad_mj": float(season["IRRAD"].sum() / 1_000_000.0),
        "season_heat_days": int((season["TMAX"] >= 35.0).sum()),
    }
