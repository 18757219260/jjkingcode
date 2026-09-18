"""Gymnasium environment for five-day water and nitrogen management."""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
from collections import namedtuple
from pathlib import Path
from typing import Any

import gymnasium as gym
import numpy as np
import yaml
from pcse import settings, signals
from pcse.base import ParameterProvider
from pcse.input import YAMLCropDataProvider
from pcse.models import Wofost81_NWLP_CWB_CNB
from pcse.tests.db_input import fetch_sitedata, fetch_soildata

from .action_space import make_action_space, parse_action
from .observations import make_observation_space, weather_features
from .weather_manager import MemoryWeatherDataProvider, ScenarioInfo, WeatherManager


class ZhenjiangRiceEnv(gym.Env[np.ndarray, np.ndarray]):
    """A five-day Gymnasium environment starting at rice transplanting.

    Actions are ``[nitrogen_kg_ha, irrigation_cm]`` and are applied once at
    the beginning of each five-day window.
    """

    metadata = {"render_modes": []}
    WINDOW_DAYS = 5
    TRANSPLANT_DVS = 0.33
    TRANSPLANT_STAGE = "TRANSPLANT"
    SCENARIO_IDS = WeatherManager.SCENARIO_IDS

    def __init__(
        self,
        weather_manager: WeatherManager | None = None,
        config_path: str | os.PathLike[str] | None = None,
    ) -> None:
        super().__init__()
        self.config_path = Path(config_path) if config_path else Path(__file__).resolve().parents[1] / "configs" / "environment.yaml"
        self.config = self._load_config(self.config_path)
        self.weather_manager = weather_manager or WeatherManager(
            lat=self.config["weather"]["lat"], lon=self.config["weather"]["lon"]
        )

        management = self.config["management"]
        self.window_days = int(management["window_days"])
        if self.window_days != self.WINDOW_DAYS:
            raise ValueError("ricegym currently requires a five-day management window")
        self.max_windows = int(management["max_windows"])
        self.nitrogen_max = float(management["nitrogen_max_kg_ha"])
        self.irrigation_max = float(management["irrigation_max_cm"])
        reward_config = self.config["reward"]
        self.yield_scale = float(reward_config["yield_scale_kg_ha"])
        self.nitrogen_weight = float(reward_config["nitrogen_weight"])
        self.irrigation_weight = float(reward_config["irrigation_weight"])

        self.action_space = make_action_space(self.nitrogen_max, self.irrigation_max)
        observation_low = np.array(
            [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -50.0, -50.0, -50.0, 0.0, 0.0, 0.0, -50.0, -50.0, -50.0, 0.0, 0.0, 0.0, -50.0, -50.0, -50.0, 0.0, 0.0, 0.0, -50.0, -50.0, -50.0, 0.0, 0.0, 0.0, -50.0, -50.0],
            dtype=np.float32,
        )
        observation_high = np.array(
            [3.0, 20.0, 50000.0, 30000.0, 2.0, 300.0, self.max_windows * self.nitrogen_max, self.max_windows * self.irrigation_max, 1000.0, 60.0, 60.0, 60.0, 1000.0, 100.0, 100.0, 60.0, 60.0, 60.0, 1000.0, 100.0, 100.0, 60.0, 60.0, 60.0, 1000.0, 100.0, 100.0, 60.0, 60.0, 60.0, 1000.0, 100.0, 100.0, 60.0, 60.0],
            dtype=np.float32,
        )
        self.observation_space = gym.spaces.Box(
            low=observation_low,
            high=observation_high,
            dtype=np.float32,
        )
        self.cropdata = self._load_crop_data()
        self.base_sitedata, self.base_soildata = self._load_site_and_soil()
        self._reset_state()

    @staticmethod
    def _load_config(path: Path | None = None) -> dict[str, Any]:
        config_path = path or Path(__file__).resolve().parents[1] / "configs" / "environment.yaml"
        with config_path.open("r", encoding="utf-8") as handle:
            config = yaml.safe_load(handle) or {}
        required = {"site", "soil", "weather", "management", "reward"}
        missing = required - set(config)
        if missing:
            raise ValueError(f"Environment configuration is missing sections: {sorted(missing)}")
        return config

    def _load_crop_data(self) -> YAMLCropDataProvider:
        params_path = Path(__file__).resolve().parents[1] / "configs" / "wofost_params"
        cropdata = YAMLCropDataProvider(
            model=Wofost81_NWLP_CWB_CNB,
            fpath=params_path,
            force_reload=True,
        )
        cropdata.set_active_crop("rice", "Rice_Zhenjiang_JS")
        return cropdata

    def _load_site_and_soil(self) -> tuple[dict[str, Any], dict[str, Any]]:
        site_config = self.config["site"]
        soil_config = self.config["soil"]
        database = os.path.join(settings.PCSE_USER_HOME, "pcse.db")
        connection = sqlite3.connect(database)
        connection.row_factory = self._namedtuple_factory
        try:
            site_data = fetch_sitedata(connection, int(site_config["grid"]), int(site_config["year"]))
            site_data.update({"CO2": float(site_config["CO2"]), "WAV": float(site_config["WAV"])})
            soil_data = fetch_soildata(connection, int(site_config["grid"]))
            soil_data.update({key: float(value) for key, value in soil_config.items()})
        finally:
            connection.close()
        return site_data, soil_data

    @staticmethod
    def _namedtuple_factory(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> Any:
        fields = [column[0] for column in cursor.description]
        return namedtuple("PCSERow", fields)(*row)

    def _reset_state(self) -> None:
        self.scenario_id: str | None = None
        self.scenario_info: ScenarioInfo | None = None
        self.weather_provider: MemoryWeatherDataProvider | None = None
        self.model: Wofost81_NWLP_CWB_CNB | None = None
        self.transplant_date: dt.date | None = None
        self.current_date: dt.date | None = None
        self.window_index = 0
        self.cumulative_n = 0.0
        self.cumulative_water = 0.0
        self.previous_twso = 0.0
        self.trajectory: list[dict[str, Any]] = []
        self._last_values: dict[str, float] = {}
        self._done = False
        self._error: str | None = None

    def reset(
        self,
        *,
        seed: int | None = None,
        options: dict[str, Any] | None = None,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        super().reset(seed=seed)
        self._reset_state()
        options = options or {}
        selected = options.get("scenario_id")
        if selected is None:
            if seed is None:
                selected = self.SCENARIO_IDS[0]
            else:
                selected = self.SCENARIO_IDS[int(self.np_random.integers(len(self.SCENARIO_IDS)))]
        if selected not in self.SCENARIO_IDS:
            raise ValueError(f"Unknown scenario_id {selected!r}")
        self.scenario_id = selected
        self.scenario_info, self.weather_provider = self.weather_manager.get_scenario(selected)
        self.transplant_date = dt.date(
            self.scenario_info.base_year,
            int(self.config["management"]["transplant_month"]),
            int(self.config["management"]["transplant_day"]),
        )
        self.current_date = self.transplant_date
        self.model = self._build_model(self.transplant_date, self.weather_provider)
        self.previous_twso = self._get_variable("TWSO", 0.0)
        self._record_snapshot()
        return self._observation(), self._base_info()

    def _build_model(
        self,
        transplant_date: dt.date,
        weather_provider: MemoryWeatherDataProvider,
    ) -> Wofost81_NWLP_CWB_CNB:
        params = ParameterProvider(
            cropdata=self.cropdata,
            sitedata=self.base_sitedata,
            soildata=self.base_soildata,
        )
        end_date = transplant_date + dt.timedelta(days=self.max_windows * self.window_days + 1)
        agromanagement = [
            {
                transplant_date: {
                    "CropCalendar": {
                        "crop_name": "rice",
                        "variety_name": "Rice_Zhenjiang_JS",
                        "crop_start_date": transplant_date,
                        "crop_start_type": "emergence",
                        "crop_end_date": end_date,
                        "crop_end_type": "maturity",
                        "max_duration": self.max_windows * self.window_days,
                    },
                    "TimedEvents": None,
                    "StateEvents": None,
                }
            },
            {end_date + dt.timedelta(days=1): None},
        ]
        return Wofost81_NWLP_CWB_CNB(params, weather_provider, agromanagement)

    def step(
        self, action: np.ndarray
    ) -> tuple[np.ndarray, float, bool, bool, dict[str, Any]]:
        if self.model is None or self.current_date is None or self._done:
            raise RuntimeError("Call reset() before stepping, and do not step after termination")
        parsed = parse_action(action, self.nitrogen_max, self.irrigation_max)
        nitrogen_before = self.cumulative_n
        water_before = self.cumulative_water
        twso_before = self._get_variable("TWSO", self.previous_twso)
        try:
            if parsed.nitrogen_kg_ha > 0:
                self.model._send_signal(
                    signal=signals.apply_n,
                    N_amount=parsed.nitrogen_kg_ha,
                    N_recovery=0.7,
                )
                self.cumulative_n += parsed.nitrogen_kg_ha
            if parsed.irrigation_cm > 0:
                self.model._send_signal(
                    signal=signals.irrigate,
                    amount=parsed.irrigation_cm,
                    efficiency=0.7,
                )
                self.cumulative_water += parsed.irrigation_cm

            for _ in range(self.window_days):
                self.model.run(days=1)
                self.current_date += dt.timedelta(days=1)
                self._record_snapshot()
                if self._crop_finished():
                    break
        except Exception as exc:
            self._error = f"PCSE model error: {exc}"
            self._done = True

        self.window_index += 1
        twso_after = self._get_variable("TWSO", twso_before)
        delta_twso = max(0.0, twso_after - twso_before)
        reward = (
            delta_twso / self.yield_scale
            - self.nitrogen_weight * (self.cumulative_n - nitrogen_before) / self.nitrogen_max
            - self.irrigation_weight * (self.cumulative_water - water_before) / self.irrigation_max
        )
        terminated = bool(self._error is None and self._crop_finished())
        truncated = bool(self._error is not None or (not terminated and self.window_index >= self.max_windows))
        self._done = terminated or truncated
        self.previous_twso = twso_after
        info = self._base_info()
        info.update(
            {
                "action": np.array([parsed.nitrogen_kg_ha, parsed.irrigation_cm], dtype=np.float32),
                "delta_twso_kg_ha": float(delta_twso),
                "nitrogen_kg_ha": parsed.nitrogen_kg_ha,
                "irrigation_cm": parsed.irrigation_cm,
                "raw_yield_kg_ha": self._raw_yield() if self._done else None,
                "effective_yield_kg_ha": self._effective_yield() if self._done else None,
                "cumulative_cost": self._cost(),
                "terminated_reason": self._termination_reason(terminated, truncated),
                "error": self._error,
                "trajectory": list(self.trajectory),
            }
        )
        return self._observation(), float(reward), terminated, truncated, info

    def _crop_finished(self) -> bool:
        if self.model is None:
            return False
        return bool(getattr(self.model, "flag_terminate", False)) or getattr(self.model, "crop", None) is None

    def _get_variable(self, name: str, default: float) -> float:
        if self.model is None:
            return self._last_values.get(name, default)
        if getattr(self.model, "crop", None) is None:
            return self._last_values.get(name, default)
        try:
            value = self.model.get_variable(name)
            if value is None:
                return self._last_values.get(name, default)
            numeric_value = float(value)
            self._last_values[name] = numeric_value
            return numeric_value
        except Exception:
            return self._last_values.get(name, default)

    def _stage_name(self) -> str:
        if self._done:
            return "DONE"
        dvs = self._get_variable("DVS", self.TRANSPLANT_DVS)
        if self.window_index == 0:
            return self.TRANSPLANT_STAGE
        if dvs < 0.65:
            return "VEGETATIVE"
        if dvs < 1.0:
            return "REPRODUCTIVE"
        return "GRAIN_FILLING"

    def _record_snapshot(self) -> None:
        if self.current_date is None:
            return
        self.trajectory.append(
            {
                "date": self.current_date.isoformat(),
                "window": self.window_index,
                "DVS": self._get_variable("DVS", self.TRANSPLANT_DVS),
                "LAI": self._get_variable("LAI", 0.0),
                "TAGP": self._get_variable("TAGP", 0.0),
                "TWSO": self._get_variable("TWSO", 0.0),
                "SM": self._get_variable("SM", 0.0),
                "RD": self._get_variable("RD", 0.0),
                "cumulative_n_kg_ha": self.cumulative_n,
                "cumulative_water_cm": self.cumulative_water,
            }
        )

    def _weather_features(self) -> np.ndarray:
        assert self.current_date is not None
        assert self.weather_provider is not None
        recent_rain = 0.0
        recent_temp: list[float] = []
        for offset in range(1, 8):
            weather = self.weather_provider(self.current_date - dt.timedelta(days=offset))
            recent_rain += float(weather.RAIN)
            recent_temp.append(float(weather.TEMP))
        features = [recent_rain, float(np.mean(recent_temp))]
        for offset in range(5):
            weather = self.weather_provider(self.current_date + dt.timedelta(days=offset))
            features.extend(
                [
                    float(weather.TMIN),
                    float(weather.TMAX),
                    float(weather.TEMP),
                    float(weather.RAIN),
                    float(weather.IRRAD) / 1e6,
                ]
            )
        return np.asarray(features, dtype=np.float32)

    def _observation(self) -> np.ndarray:
        values = np.array(
            [
                self._get_variable("DVS", self.TRANSPLANT_DVS),
                self._get_variable("LAI", 0.0),
                self._get_variable("TAGP", 0.0),
                self._get_variable("TWSO", 0.0),
                self._get_variable("SM", 0.0),
                self._get_variable("RD", 0.0),
                self.cumulative_n,
                self.cumulative_water,
            ],
            dtype=np.float32,
        )
        observation = np.concatenate([values, self._weather_features()]).astype(np.float32)
        if observation.shape != self.observation_space.shape or not np.all(np.isfinite(observation)):
            raise RuntimeError("RiceGym produced an invalid observation")
        return observation

    def _base_info(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "base_year": self.scenario_info.base_year if self.scenario_info else None,
            "date": self.current_date.isoformat() if self.current_date else None,
            "stage": self._stage_name(),
            "window_index": self.window_index,
            "transplant_dvs": self.TRANSPLANT_DVS,
            "cumulative_n_kg_ha": self.cumulative_n,
            "cumulative_water_cm": self.cumulative_water,
        }

    def _raw_yield(self) -> float:
        if self.model is None:
            return self._get_variable("TWSO", 0.0)
        try:
            summary = self.model.get_summary_output()
            if summary and summary[0].get("TWSO") is not None:
                return float(summary[0]["TWSO"])
        except Exception:
            pass
        return self._get_variable("TWSO", 0.0)

    def _cost(self) -> float:
        return self.nitrogen_weight * self.cumulative_n / self.nitrogen_max + self.irrigation_weight * self.cumulative_water / self.irrigation_max

    def _effective_yield(self) -> float:
        return max(0.0, self._raw_yield() - self.yield_scale * self._cost())

    def _termination_reason(self, terminated: bool, truncated: bool) -> str | None:
        if self._error:
            return "error"
        if terminated:
            return "model_terminated"
        if truncated:
            return "max_windows"
        return None
