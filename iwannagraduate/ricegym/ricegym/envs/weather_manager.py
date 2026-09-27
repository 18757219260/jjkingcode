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
    scenario_type: str = "orig"
    split_group: str = "train"
    pre_rain_mm: float = 0.0
    season_tmean: float = 0.0
    season_rain_mm: float = 0.0
    season_rad_mj: float = 0.0
    season_heat_days: int = 0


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
    """Loads the 126 historical and perturbed scenarios shipped with ricegym."""

    TRAIN_YEARS = frozenset(
        {
            1984, 1986, 1988, 1989, 1990, 1992, 1993, 1995, 1996, 1997,
            1998, 1999, 2002, 2005, 2007, 2008, 2009, 2011, 2012, 2014,
            2015, 2017, 2019, 2020, 2022, 2023, 2024, 2025,
        }
    )
    VALIDATION_YEARS = frozenset({1991, 2001, 2003, 2004, 2006, 2018, 2021})
    TEST_YEARS = frozenset({1985, 1987, 1994, 2000, 2010, 2013, 2016})

    TRAIN_SCENARIOS = tuple(
        sorted(f"{y}_{v}" for y in TRAIN_YEARS for v in ("dry", "heat", "orig", "wet"))
    )
    VAL_SCENARIOS = tuple(sorted(f"{y}_orig" for y in VALIDATION_YEARS))
    TEST_SCENARIOS = tuple(sorted(f"{y}_orig" for y in TEST_YEARS))
    SCENARIO_IDS = tuple(sorted(TRAIN_SCENARIOS + VAL_SCENARIOS + TEST_SCENARIOS))

    ALIASES = {
        "hist_2000": "2000_orig",
        "hist_2008": "2008_orig",
        "hist_2013": "2013_orig",
        "hist_2017": "2017_orig",
        "hist_2022": "2022_orig",
    }

    CACHE_FILE = Path(__file__).resolve().parents[1] / "data" / "weather_126_scenarios.pkl"
    LEGACY_CACHE_FILE = Path(__file__).resolve().parents[1] / "data" / "weather_five_years.pkl"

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

    @classmethod
    def resolve_scenario_id(cls, scenario_id: str) -> str:
        if scenario_id in cls.ALIASES:
            return cls.ALIASES[scenario_id]
        if scenario_id.startswith("hist_"):
            candidate = f"{scenario_id.split('_')[1]}_orig"
            if candidate in cls.SCENARIO_IDS:
                return candidate
        return scenario_id

    def _load_cache(self) -> None:
        cache_path = self.CACHE_FILE if self.CACHE_FILE.exists() else self.LEGACY_CACHE_FILE
        with cache_path.open("rb") as handle:
            data: dict[str, Any] = pickle.load(handle)

        available = set(data.get("scenario_ids", ()))

        if cache_path == self.CACHE_FILE:
            missing = set(self.SCENARIO_IDS) - available
            if missing:
                raise ValueError(f"Weather cache is missing scenarios: {sorted(missing)}")
            target_ids = self.SCENARIO_IDS
        else:
            target_ids = tuple(data.get("scenario_ids", ()))

        for scenario_id in target_ids:
            raw_info = data["info_dict"][scenario_id]
            self.scenarios_info[scenario_id] = ScenarioInfo(
                scenario_id=scenario_id,
                base_year=int(raw_info["base_year"]),
                description=str(raw_info["description"]),
                scenario_type=str(raw_info.get("scenario_type", "Normal")),
                split_group=str(raw_info.get("split_group", "train")),
                pre_rain_mm=float(raw_info.get("pre_rain_mm", 0.0)),
                season_tmean=float(raw_info.get("season_tmean", 0.0)),
                season_rain_mm=float(raw_info.get("season_rain_mm", 0.0)),
                season_rad_mj=float(raw_info.get("season_rad_mj", 0.0)),
                season_heat_days=int(raw_info.get("season_heat_days", 0)),
            )
            self.scenarios_wdp[scenario_id] = MemoryWeatherDataProvider(
                records=data["records"][scenario_id], lat=self.lat, lon=self.lon
            )

        for alias, target in self.ALIASES.items():
            if target in self.scenarios_info:
                self.scenarios_info[alias] = self.scenarios_info[target]
                self.scenarios_wdp[alias] = self.scenarios_wdp[target]

    def get_scenario(
        self, scenario_id: str
    ) -> tuple[ScenarioInfo, MemoryWeatherDataProvider]:
        canonical_id = self.resolve_scenario_id(scenario_id)
        try:
            return self.scenarios_info[canonical_id], self.scenarios_wdp[canonical_id]
        except KeyError as exc:
            valid_ids = self.SCENARIO_IDS + tuple(self.ALIASES.keys())
            raise KeyError(
                f"Unknown scenario {scenario_id!r}; choose from {valid_ids}"
            ) from exc

    def list_scenarios(self) -> list[ScenarioInfo]:
        return [self.scenarios_info[sid] for sid in self.SCENARIO_IDS]

    def get_weather(self, scenario_id: str, day: dt.date) -> WeatherDataContainer:
        canonical_id = self.resolve_scenario_id(scenario_id)
        return self.scenarios_wdp[canonical_id](day)
