"""Offline weather scenarios used by the rice environment."""

from __future__ import annotations

import datetime as dt
import math
import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pcse.base import WeatherDataContainer, WeatherDataProvider


@dataclass(frozen=True)
class ScenarioInfo:
    scenario_id: str
    base_year: int
    description: str
    scenario_type: str = "Normal"


class MemoryWeatherDataProvider(WeatherDataProvider):
    """A PCSE provider backed by an in-package, offline record set."""

    def __init__(
        self,
        records: dict[dt.date, WeatherDataContainer],
        lat: float,
        lon: float,
    ) -> None:
        super().__init__()
        self.latitude = lat
        self.longitude = lon
        self.elevation = 21.7
        self.min_date = min(records) if records else dt.date(1980, 1, 1)
        self.max_date = max(records) if records else dt.date(2030, 12, 31)
        for day, record in records.items():
            self._store_WeatherDataContainer(record, day)

    def __call__(self, day: dt.date, member_id: int = 0) -> WeatherDataContainer:
        key_date = self.check_keydate(day)
        if (key_date, member_id) in self.store:
            return self.store[(key_date, member_id)]
        if key_date < self.min_date:
            return self.store[(self.min_date, member_id)]
        if key_date > self.max_date:
            return self.store[(self.max_date, member_id)]
        return super().__call__(day, member_id)


class WeatherManager:
    """Loads the five fixed historical scenarios shipped with ricegym."""

    SCENARIO_IDS = ("hist_2000", "hist_2008", "hist_2013", "hist_2017", "hist_2022")
    CACHE_FILE = Path(__file__).resolve().parents[1] / "data" / "weather_five_years.pkl"

    def __init__(self, lat: float = 32.20, lon: float = 119.45) -> None:
        if isinstance(lat, bool) or isinstance(lon, bool):
            raise ValueError(f"Invalid weather coordinates: lat={lat}, lon={lon}")
        self.lat = float(lat)
        self.lon = float(lon)
        if (
            not math.isfinite(self.lat)
            or not math.isfinite(self.lon)
            or not -90 <= self.lat <= 90
            or not -180 <= self.lon <= 180
        ):
            raise ValueError(f"Invalid weather coordinates: lat={self.lat}, lon={self.lon}")
        self.scenarios_info: dict[str, ScenarioInfo] = {}
        self.scenarios_wdp: dict[str, MemoryWeatherDataProvider] = {}
        self._load_cache()

    def _load_cache(self) -> None:
        with self.CACHE_FILE.open("rb") as handle:
            data: dict[str, Any] = pickle.load(handle)
        available = set(data.get("scenario_ids", ()))
        missing = set(self.SCENARIO_IDS) - available
        if missing:
            raise ValueError(f"Weather cache is missing scenarios: {sorted(missing)}")

        for scenario_id in self.SCENARIO_IDS:
            raw_info = data["info_dict"][scenario_id]
            self.scenarios_info[scenario_id] = ScenarioInfo(
                scenario_id=scenario_id,
                base_year=int(raw_info["base_year"]),
                description=str(raw_info["description"]),
                scenario_type=str(raw_info.get("scenario_type", "Normal")),
            )
            self.scenarios_wdp[scenario_id] = MemoryWeatherDataProvider(
                records=data["records"][scenario_id], lat=self.lat, lon=self.lon
            )

    def get_scenario(
        self, scenario_id: str
    ) -> tuple[ScenarioInfo, MemoryWeatherDataProvider]:
        try:
            return self.scenarios_info[scenario_id], self.scenarios_wdp[scenario_id]
        except KeyError as exc:
            raise KeyError(
                f"Unknown scenario {scenario_id!r}; choose from {self.SCENARIO_IDS}"
            ) from exc

    def list_scenarios(self) -> list[ScenarioInfo]:
        return [self.scenarios_info[sid] for sid in self.SCENARIO_IDS]

    def get_weather(self, scenario_id: str, day: dt.date) -> WeatherDataContainer:
        return self.scenarios_wdp[scenario_id](day)
