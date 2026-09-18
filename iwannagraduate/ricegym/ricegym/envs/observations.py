"""Observation layout shared by feature extraction and Gymnasium bounds."""
from __future__ import annotations

import datetime as dt

import gymnasium as gym
import numpy as np

FORECAST_DAYS = 5
HISTORY_DAYS = 7
# PCSE rain is cm/day; radiation is converted from J/m²/day to MJ/m²/day.
WEATHER_COLUMNS = (
    ('TMIN', -50.0, 60.0, 1.0),
    ('TMAX', -50.0, 60.0, 1.0),
    ('TEMP', -50.0, 60.0, 1.0),
    ('RAIN', 0.0, 1000.0, 1.0),
    ('IRRAD', 0.0, 100.0, 1e-6),
)


def make_observation_space(max_windows, nitrogen_max, irrigation_max):
    state_bounds = [
        (0, 3), (0, 20), (0, 50000), (0, 30000), (0, 2), (0, 300),
        (0, max_windows * nitrogen_max), (0, max_windows * irrigation_max),
    ]
    history_bounds = [(0, 1000), (-50, 60)]
    forecast_bounds = [(low, high) for _, low, high, _ in WEATHER_COLUMNS] * FORECAST_DAYS
    low, high = zip(*(state_bounds + history_bounds + forecast_bounds))
    return gym.spaces.Box(np.array(low, dtype=np.float32), np.array(high, dtype=np.float32))


def weather_features(provider, current_date):
    history = [provider(current_date - dt.timedelta(days=offset)) for offset in range(1, HISTORY_DAYS + 1)]
    features = [sum(float(row.RAIN) for row in history), float(np.mean([row.TEMP for row in history]))]
    for offset in range(FORECAST_DAYS):
        weather = provider(current_date + dt.timedelta(days=offset))
        features.extend(float(getattr(weather, name)) * scale for name, _, _, scale in WEATHER_COLUMNS)
    return np.asarray(features, dtype=np.float32)
