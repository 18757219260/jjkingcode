"""Continuous water and nitrogen action definition."""

from __future__ import annotations

from dataclasses import dataclass

import gymnasium as gym
import numpy as np


@dataclass(frozen=True)
class WaterNitrogenAction:
    nitrogen_kg_ha: float
    irrigation_cm: float


def make_action_space(nitrogen_max: float, irrigation_max: float) -> gym.spaces.Box:
    return gym.spaces.Box(
        low=np.array([0.0, 0.0], dtype=np.float32),
        high=np.array([nitrogen_max, irrigation_max], dtype=np.float32),
        dtype=np.float32,
    )


def parse_action(
    action: np.ndarray,
    nitrogen_max: float,
    irrigation_max: float,
) -> WaterNitrogenAction:
    values = np.asarray(action, dtype=np.float64)
    if values.shape != (2,):
        raise ValueError(f"Expected action shape (2,), got {values.shape}")
    if not np.all(np.isfinite(values)):
        raise ValueError("Nitrogen and irrigation actions must be finite")
    clipped = np.clip(values, [0.0, 0.0], [nitrogen_max, irrigation_max])
    return WaterNitrogenAction(float(clipped[0]), float(clipped[1]))
