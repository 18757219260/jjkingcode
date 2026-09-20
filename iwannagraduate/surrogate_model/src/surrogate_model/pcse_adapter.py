from __future__ import annotations

import copy
import math
import os
import sqlite3
from collections import namedtuple
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping

import pandas as pd
import yaml
from pcse import settings
from pcse.base import ParameterProvider, WeatherDataContainer, WeatherDataProvider
from pcse.input import YAMLCropDataProvider
from pcse.models import Wofost81_NWLP_CWB_CNB
from pcse.tests.db_input import fetch_sitedata, fetch_soildata

from surrogate_model.adapters import ManagementEvent, SimulationResult


_WEATHER_COLUMNS = [
    "DAY",
    "TMIN",
    "TMAX",
    "TEMP",
    "RAIN",
    "IRRAD",
    "VAP",
    "WIND",
    "E0",
    "ES0",
    "ET0",
]


def weather_records_to_frame(
    records: Mapping[date, WeatherDataContainer],
) -> pd.DataFrame:
    rows = []
    for day, weather in sorted(records.items()):
        rows.append(
            {
                "DAY": day,
                **{name: float(getattr(weather, name)) for name in _WEATHER_COLUMNS[1:]},
            }
        )
    return pd.DataFrame(rows, columns=_WEATHER_COLUMNS)


class DataFrameWeatherProvider(WeatherDataProvider):
    def __init__(
        self,
        weather: pd.DataFrame,
        *,
        latitude: float,
        longitude: float,
        elevation: float,
    ) -> None:
        super().__init__()
        missing = set(_WEATHER_COLUMNS).difference(weather.columns)
        if missing:
            raise ValueError(f"weather is missing PCSE columns: {sorted(missing)}")
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.elevation = float(elevation)
        days = pd.to_datetime(weather["DAY"]).dt.date
        if days.duplicated().any():
            raise ValueError("weather contains duplicate days")
        self.min_date = min(days)
        self.max_date = max(days)
        for (_, row), day in zip(weather.iterrows(), days):
            container = WeatherDataContainer(
                DAY=day,
                LAT=self.latitude,
                LON=self.longitude,
                ELEV=self.elevation,
                TMIN=float(row["TMIN"]),
                TMAX=float(row["TMAX"]),
                TEMP=float(row["TEMP"]),
                RAIN=float(row["RAIN"]),
                IRRAD=float(row["IRRAD"]),
                VAP=float(row["VAP"]),
                WIND=float(row["WIND"]),
                E0=float(row["E0"]),
                ES0=float(row["ES0"]),
                ET0=float(row["ET0"]),
            )
            self._store_WeatherDataContainer(container, day)


def _row_factory(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> Any:
    fields = [column[0] for column in cursor.description]
    return namedtuple("PCSERow", fields)._make(row)


def _safe_variable(model: Any, name: str, default: float = 0.0) -> float:
    try:
        value = model.get_variable(name)
        return default if value is None else float(value)
    except (AttributeError, KeyError, TypeError, ValueError):
        return default


class PCSEAdapter:
    def __init__(
        self,
        *,
        config: dict[str, Any],
        cropdata: YAMLCropDataProvider,
        site_data: dict[str, Any],
        soil_data: dict[str, Any],
    ) -> None:
        self.config = config
        self.cropdata = cropdata
        self.site_data = site_data
        self.soil_data = soil_data
        self._weather_providers: dict[
            int, tuple[pd.DataFrame, DataFrameWeatherProvider]
        ] = {}

    @classmethod
    def from_files(
        cls,
        config_path: str | os.PathLike[str],
        crop_params_dir: str | os.PathLike[str],
        database_path: str | os.PathLike[str] | None = None,
    ) -> "PCSEAdapter":
        with Path(config_path).open("r", encoding="utf-8") as handle:
            config = yaml.safe_load(handle)
        cropdata = YAMLCropDataProvider(
            model=Wofost81_NWLP_CWB_CNB,
            fpath=Path(crop_params_dir),
            force_reload=True,
        )
        cropdata.set_active_crop(config["crop"]["name"], config["crop"]["variety"])

        database = Path(database_path) if database_path else Path(settings.PCSE_USER_HOME) / "pcse.db"
        if not database.exists():
            raise FileNotFoundError(f"PCSE database not found: {database}")
        connection = sqlite3.connect(database)
        connection.row_factory = _row_factory
        try:
            site_config = config["site"]
            site_data = fetch_sitedata(
                connection, int(site_config["grid"]), int(site_config["year"])
            )
            site_data.update(
                {"CO2": float(site_config["CO2"]), "WAV": float(site_config["WAV"])}
            )
            soil_data = fetch_soildata(connection, int(site_config["grid"]))
            soil_data.update(
                {name: float(value) for name, value in config["soil"].items()}
            )
        finally:
            connection.close()
        return cls(
            config=config,
            cropdata=cropdata,
            site_data=site_data,
            soil_data=soil_data,
        )

    def simulate(
        self,
        *,
        year: int,
        weather: pd.DataFrame,
        transplant_date: date,
        plan: Mapping[str, Any],
    ) -> SimulationResult:
        try:
            values = self._validate_plan(plan)
            if transplant_date.year != year:
                raise ValueError("transplant_date must belong to simulation year")
            model = self._build_model(weather, transplant_date, values)
            events = self._run_and_record(model, transplant_date, values)
            yield_kg_ha = self._summary_yield(model)
            if not math.isfinite(yield_kg_ha):
                raise ValueError("PCSE returned non-finite TWSO")
            return SimulationResult.succeeded(
                yield_kg_ha=yield_kg_ha,
                management_events=tuple(events),
            )
        except Exception as exc:
            return SimulationResult.failed(f"{type(exc).__name__}: {exc}")

    def _validate_plan(self, plan: Mapping[str, Any]) -> dict[str, float]:
        bounds = {
            "n0": (30.0, 90.0),
            "n1": (20.0, 70.0),
            "n2": (40.0, 120.0),
            "w0": (1.0, 5.0),
            "w1": (0.0, 6.0),
            "w2": (1.0, 5.0),
        }
        values: dict[str, float] = {}
        for name, (lower, upper) in bounds.items():
            value = float(plan[name])
            if not math.isfinite(value) or not lower <= value <= upper:
                raise ValueError(f"{name} must be within [{lower}, {upper}]")
            values[name] = value
        total_n = values["n0"] + values["n1"] + values["n2"]
        if not 120.0 <= total_n <= 260.0:
            raise ValueError("total nitrogen must be within [120, 260] kg N/ha")
        return values

    def _build_model(
        self,
        weather: pd.DataFrame,
        transplant_date: date,
        values: dict[str, float],
    ) -> Wofost81_NWLP_CWB_CNB:
        weather_config = self.config["weather"]
        provider_key = id(weather)
        cached_provider = self._weather_providers.get(provider_key)
        provider = (
            cached_provider[1]
            if cached_provider is not None and cached_provider[0] is weather
            else None
        )
        if provider is None:
            provider = DataFrameWeatherProvider(
                weather,
                latitude=float(weather_config["latitude"]),
                longitude=float(weather_config["longitude"]),
                elevation=float(weather_config["elevation"]),
            )
            self._weather_providers[provider_key] = (weather, provider)
        max_duration = int(self.config["crop"]["max_duration_days"])
        required_days = pd.date_range(
            transplant_date, transplant_date + timedelta(days=max_duration), freq="D"
        ).date
        available = set(pd.to_datetime(weather["DAY"]).dt.date)
        missing = [day for day in required_days if day not in available]
        if missing:
            raise ValueError(f"weather is missing {len(missing)} simulation days")

        management = self.config["management"]
        n_recovery = float(management["nitrogen_recovery"])
        water_efficiency = float(management["irrigation_efficiency"])
        end_date = transplant_date + timedelta(days=max_duration)
        timed_events = [
            {
                "event_signal": "apply_n",
                "name": "n0",
                "comment": "kg N/ha",
                "events_table": [
                    {
                        transplant_date: {
                            "N_amount": values["n0"],
                            "N_recovery": n_recovery,
                        }
                    }
                ],
            },
            {
                "event_signal": "irrigate",
                "name": "w0",
                "comment": "cm water",
                "events_table": [
                    {
                        transplant_date: {
                            "amount": values["w0"],
                            "efficiency": water_efficiency,
                        }
                    }
                ],
            },
        ]
        state_events = [
            {
                "event_signal": "apply_n",
                "event_state": "DVS",
                "zero_condition": "rising",
                "name": "stage nitrogen",
                "comment": "kg N/ha",
                "events_table": [
                    {
                        float(management["n1_dvs"]): {
                            "N_amount": values["n1"],
                            "N_recovery": n_recovery,
                        }
                    },
                    {
                        float(management["n2_dvs"]): {
                            "N_amount": values["n2"],
                            "N_recovery": n_recovery,
                        }
                    },
                ],
            },
            {
                "event_signal": "irrigate",
                "event_state": "DVS",
                "zero_condition": "rising",
                "name": "stage irrigation",
                "comment": "cm water",
                "events_table": [
                    {
                        float(management["w1_dvs"]): {
                            "amount": values["w1"],
                            "efficiency": water_efficiency,
                        }
                    },
                    {
                        float(management["w2_dvs"]): {
                            "amount": values["w2"],
                            "efficiency": water_efficiency,
                        }
                    },
                ],
            },
        ]
        agromanagement = [
            {
                transplant_date: {
                    "CropCalendar": {
                        "crop_name": self.config["crop"]["name"],
                        "variety_name": self.config["crop"]["variety"],
                        "crop_start_date": transplant_date,
                        "crop_start_type": "emergence",
                        "crop_end_date": end_date,
                        "crop_end_type": "maturity",
                        "max_duration": max_duration,
                    },
                    "TimedEvents": timed_events,
                    "StateEvents": state_events,
                }
            },
            {end_date + timedelta(days=1): None},
        ]
        params = ParameterProvider(
            cropdata=self.cropdata,
            sitedata=copy.deepcopy(self.site_data),
            soildata=copy.deepcopy(self.soil_data),
        )
        return Wofost81_NWLP_CWB_CNB(params, provider, agromanagement)

    def _run_and_record(
        self,
        model: Wofost81_NWLP_CWB_CNB,
        transplant_date: date,
        values: dict[str, float],
    ) -> list[ManagementEvent]:
        initial_dvs = _safe_variable(model, "DVS")
        events = [
            ManagementEvent(
                event_name="n0",
                trigger_type="timed",
                target_dvs=None,
                actual_dvs=initial_dvs,
                applied_date=transplant_date,
                applied_doy=transplant_date.timetuple().tm_yday,
                requested_amount=values["n0"],
                applied_amount=values["n0"],
                unit="kg N/ha",
            ),
            ManagementEvent(
                event_name="w0",
                trigger_type="timed",
                target_dvs=None,
                actual_dvs=initial_dvs,
                applied_date=transplant_date,
                applied_doy=transplant_date.timetuple().tm_yday,
                requested_amount=values["w0"],
                applied_amount=values["w0"],
                unit="cm",
            ),
        ]
        management = self.config["management"]
        pending = [
            ("n1", float(management["n1_dvs"]), values["n1"], "kg N/ha"),
            ("n2", float(management["n2_dvs"]), values["n2"], "kg N/ha"),
            ("w1", float(management["w1_dvs"]), values["w1"], "cm"),
            ("w2", float(management["w2_dvs"]), values["w2"], "cm"),
        ]
        previous_dvs = initial_dvs
        max_duration = int(self.config["crop"]["max_duration_days"])
        for _ in range(max_duration + 2):
            if model.flag_terminate:
                break
            model.run(days=1)
            current_dvs = _safe_variable(model, "DVS", previous_dvs)
            remaining = []
            for name, target, amount, unit in pending:
                if previous_dvs < target <= current_dvs:
                    applied_date = model.day
                    events.append(
                        ManagementEvent(
                            event_name=name,
                            trigger_type="dvs",
                            target_dvs=target,
                            actual_dvs=current_dvs,
                            applied_date=applied_date,
                            applied_doy=applied_date.timetuple().tm_yday,
                            requested_amount=amount,
                            applied_amount=amount,
                            unit=unit,
                        )
                    )
                else:
                    remaining.append((name, target, amount, unit))
            pending = remaining
            previous_dvs = current_dvs
        if not model.flag_terminate:
            raise RuntimeError("PCSE did not terminate within the configured duration")
        if pending:
            names = ", ".join(item[0] for item in pending)
            raise RuntimeError(f"management events were not reached: {names}")
        order = {"n0": 0, "w0": 1, "n1": 2, "n2": 3, "w1": 4, "w2": 5}
        return sorted(events, key=lambda event: order[event.event_name])

    @staticmethod
    def _summary_yield(model: Wofost81_NWLP_CWB_CNB) -> float:
        summary = model.get_summary_output()
        if summary and summary[0].get("TWSO") is not None:
            return float(summary[0]["TWSO"])
        return _safe_variable(model, "TWSO")
