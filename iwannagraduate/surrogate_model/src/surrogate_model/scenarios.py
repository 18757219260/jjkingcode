from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

import pandas as pd
from pcse.input import NASAPowerWeatherDataProvider

from surrogate_model.adapters import WeatherScenario
from surrogate_model.weather import WeatherPerturber


class HistoricalWeatherSource(Protocol):
    def load_year(self, year: int) -> pd.DataFrame: ...


class NASAHistoricalWeatherSource:
    def __init__(
        self,
        *,
        latitude: float,
        longitude: float,
        force_update: bool = False,
    ) -> None:
        self.provider = NASAPowerWeatherDataProvider(
            latitude=latitude,
            longitude=longitude,
            force_update=force_update,
            ETmodel="PM",
        )
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.elevation = float(self.provider.elevation)
        self.angst_a = float(self.provider.angstA)
        self.angst_b = float(self.provider.angstB)

    def load_year(self, year: int) -> pd.DataFrame:
        if not 1984 <= year <= 2025:
            raise ValueError("historical weather year must be within 1984-2025")
        rows = []
        current = date(year, 1, 1)
        end = date(year, 12, 31)
        while current <= end:
            weather = self.provider(current)
            rows.append(
                {
                    "DAY": current,
                    "TMIN": float(weather.TMIN),
                    "TMAX": float(weather.TMAX),
                    "TEMP": float(weather.TEMP),
                    "RAIN": float(weather.RAIN),
                    "IRRAD": float(weather.IRRAD),
                    "VAP": float(weather.VAP),
                    "WIND": float(weather.WIND),
                    "E0": float(weather.E0),
                    "ES0": float(weather.ES0),
                    "ET0": float(weather.ET0),
                }
            )
            current += timedelta(days=1)
        return pd.DataFrame(rows)


def _weather_digest(weather: pd.DataFrame) -> str:
    canonical = weather.to_csv(
        index=False,
        date_format="%Y-%m-%d",
        float_format="%.17g",
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _load_or_write(
    cache_dir: Path,
    scenario_id: str,
    source_year: int,
    variant: str,
    weather: pd.DataFrame,
    *,
    global_salt: int,
) -> pd.DataFrame:
    data_path = cache_dir / f"{scenario_id}.pkl"
    metadata_path = cache_dir / f"{scenario_id}.json"
    weather_digest = _weather_digest(weather)
    expected_seed_key = (
        None
        if variant == "orig"
        else f"weather-perturbation-v1|{source_year}|{variant}|0|{global_salt}"
    )
    if data_path.exists() and metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        digest = hashlib.sha256(data_path.read_bytes()).hexdigest()
        if digest != metadata.get("sha256"):
            raise ValueError(f"weather cache hash mismatch: {scenario_id}")
        cache_matches = (
            metadata.get("algorithm") == "weather-perturbation-v1"
            and metadata.get("global_salt") == global_salt
            and metadata.get("seed_key") == expected_seed_key
            and metadata.get("weather_sha256") == weather_digest
        )
        if cache_matches:
            return pd.read_pickle(data_path)

    weather.to_pickle(data_path)
    digest = hashlib.sha256(data_path.read_bytes()).hexdigest()
    metadata = {
        "scenario_id": scenario_id,
        "source_year": source_year,
        "variant": variant,
        "rows": len(weather),
        "first_date": str(weather["DAY"].iloc[0]),
        "last_date": str(weather["DAY"].iloc[-1]),
        "sha256": digest,
        "weather_sha256": weather_digest,
        "algorithm": "weather-perturbation-v1",
        "global_salt": global_salt,
        "seed_key": expected_seed_key,
    }
    metadata_path.write_text(
        json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8"
    )
    return weather


def build_weather_scenarios(
    source: HistoricalWeatherSource,
    *,
    years: list[int] | range,
    training_years: set[int] | frozenset[int] | None = None,
    perturber: WeatherPerturber,
    cache_dir: str | Path,
    all_variants: bool = False,
) -> list[WeatherScenario]:
    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)
    scenarios: list[WeatherScenario] = []
    for year in years:
        original = source.load_year(year)
        if all_variants:
            variants = ["orig", "dry", "wet", "heat"]
        else:
            variants = (
                ["orig", "dry", "wet", "heat"]
                if (training_years is not None and year in training_years)
                else ["orig"]
            )
        for variant in variants:
            scenario_id = f"{year}_{variant}"
            weather = (
                original.copy(deep=True)
                if variant == "orig"
                else perturber.transform(original, source_year=year, variant=variant)
            )
            cached = _load_or_write(
                cache_path,
                scenario_id,
                year,
                variant,
                weather,
                global_salt=perturber.global_salt,
            )
            scenarios.append(
                WeatherScenario(
                    scenario_id=scenario_id,
                    source_year=year,
                    variant=variant,
                    weather=cached,
                )
            )
    return scenarios
