from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

import pandas as pd


@dataclass(frozen=True)
class WeatherScenario:
    scenario_id: str
    source_year: int
    variant: str
    weather: pd.DataFrame

    def __post_init__(self):
        if self.variant not in {"orig", "dry", "wet", "heat"}:
            raise ValueError("unsupported weather variant")


@dataclass(frozen=True)
class ManagementEvent:
    event_name: str
    trigger_type: str
    target_dvs: float | None
    actual_dvs: float
    applied_date: date
    applied_doy: int
    requested_amount: float
    applied_amount: float
    unit: str


@dataclass(frozen=True)
class SimulationResult:
    success: bool
    yield_kg_ha: float | None
    management_events: tuple[ManagementEvent, ...]
    error: str | None

    @classmethod
    def succeeded(
        cls,
        *,
        yield_kg_ha: float,
        management_events: tuple[ManagementEvent, ...],
    ) -> "SimulationResult":
        return cls(True, float(yield_kg_ha), management_events, None)

    @classmethod
    def failed(cls, error: str) -> "SimulationResult":
        return cls(False, None, (), error)


class CropModelAdapter(Protocol):
    def simulate(
        self,
        *,
        year: int,
        weather: pd.DataFrame,
        transplant_date: date,
        plan: Any,
    ) -> SimulationResult: ...
