from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd
from pcse.util import reference_ET


_REQUIRED_COLUMNS = {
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
}


def _saturation_vap(temperature: np.ndarray) -> np.ndarray:
    return 6.1078 * np.exp(17.27 * temperature / (temperature + 237.3))


@dataclass(frozen=True)
class WeatherPerturber:
    latitude: float
    elevation: float
    angst_a: float
    angst_b: float
    global_salt: int = 2026

    def transform(
        self, weather: pd.DataFrame, *, source_year: int, variant: str
    ) -> pd.DataFrame:
        missing = _REQUIRED_COLUMNS.difference(weather.columns)
        if missing:
            raise ValueError(f"weather is missing columns: {sorted(missing)}")
        if variant not in {"dry", "wet", "heat"}:
            raise ValueError("variant must be one of: dry, wet, heat")

        result = weather.copy(deep=True)
        days = pd.to_datetime(result["DAY"])
        if not (days.dt.year == source_year).all():
            raise ValueError("all weather dates must belong to source_year")

        base_start = pd.Timestamp(source_year, 6, 1)
        base_end = pd.Timestamp(source_year, 10, 15)
        base = days.between(base_start, base_end).to_numpy()
        delta_min = np.zeros(len(result), dtype=float)
        delta_max = np.zeros(len(result), dtype=float)
        modified = np.zeros(len(result), dtype=bool)

        if variant == "dry":
            self._apply_dry(result, days, base, delta_min, delta_max, modified)
        elif variant == "wet":
            self._apply_wet(result, days, base, delta_min, delta_max, modified)
        else:
            self._apply_heat(
                result,
                days,
                source_year,
                delta_min,
                delta_max,
                modified,
            )

        self._update_temperature_and_vap(
            result, variant, delta_min, delta_max, modified
        )
        self._recalculate_et(result, modified)
        result["DAY"] = pd.to_datetime(result["DAY"]).dt.date
        return result

    def _apply_dry(
        self,
        result: pd.DataFrame,
        days: pd.Series,
        base: np.ndarray,
        delta_min: np.ndarray,
        delta_max: np.ndarray,
        modified: np.ndarray,
    ) -> None:
        year = int(days.dt.year.iloc[0])
        drought = days.between(
            pd.Timestamp(year, 7, 15), pd.Timestamp(year, 8, 20)
        ).to_numpy()
        ordinary = base & ~drought
        result.loc[ordinary, "RAIN"] *= 0.50
        result.loc[drought, "RAIN"] *= 0.10
        result.loc[drought, "IRRAD"] = np.minimum(
            35_000_000.0, result.loc[drought, "IRRAD"] * 1.10
        )
        delta_min[drought] = 0.8
        delta_max[drought] = 1.5
        modified |= base

    def _apply_wet(
        self,
        result: pd.DataFrame,
        days: pd.Series,
        base: np.ndarray,
        delta_min: np.ndarray,
        delta_max: np.ndarray,
        modified: np.ndarray,
    ) -> None:
        original_rain = result["RAIN"].to_numpy(copy=True)
        rainy = base & (original_rain > 0.0)
        ordinary = rainy & (original_rain <= 1.0)
        heavy = rainy & (original_rain > 1.0)
        result.loc[ordinary, "RAIN"] = original_rain[ordinary] * 1.40
        result.loc[heavy, "RAIN"] = original_rain[heavy] * 1.60
        delta_min[rainy] = -0.5
        delta_max[rainy] = -1.5

        rainy_days = set(days[rainy])
        dim_days = set()
        for rainy_day in rainy_days:
            dim_days.update(
                {
                    rainy_day - pd.Timedelta(days=1),
                    rainy_day,
                    rainy_day + pd.Timedelta(days=1),
                }
            )
        dim = base & days.isin(dim_days).to_numpy()
        result.loc[dim, "IRRAD"] *= 0.80
        modified |= rainy | dim

    def _apply_heat(
        self,
        result: pd.DataFrame,
        days: pd.Series,
        source_year: int,
        delta_min: np.ndarray,
        delta_max: np.ndarray,
        modified: np.ndarray,
    ) -> None:
        temperature_period = days.between(
            pd.Timestamp(source_year, 7, 17), pd.Timestamp(source_year, 8, 23)
        ).to_numpy()
        event_period = days.between(
            pd.Timestamp(source_year, 7, 20), pd.Timestamp(source_year, 8, 20)
        ).to_numpy()
        core_period = days.between(
            pd.Timestamp(source_year, 8, 10), pd.Timestamp(source_year, 8, 16)
        ).to_numpy()

        indices = np.flatnonzero(temperature_period)
        target_max = np.full(len(indices), 3.0)
        target_min = np.full(len(indices), 1.8)
        target_max[core_period[indices]] = 4.5
        target_min[core_period[indices]] = 2.2
        factors_by_day = {
            date(source_year, 7, 17): 0.0,
            date(source_year, 7, 18): 0.25,
            date(source_year, 7, 19): 0.75,
            date(source_year, 8, 21): 0.75,
            date(source_year, 8, 22): 0.25,
            date(source_year, 8, 23): 0.0,
        }
        factors = np.array(
            [factors_by_day.get(days.iloc[index].date(), 1.0) for index in indices]
        )

        seed_key = (
            f"weather-perturbation-v1|{source_year}|heat|0|{self.global_salt}"
        )
        digest = hashlib.sha256(seed_key.encode("utf-8")).digest()
        seed = int.from_bytes(digest[:8], "big") % (2**31 - 1)
        rng = np.random.default_rng(seed)
        rho = 0.75
        sigma = 0.25
        innovation_scale = sigma * np.sqrt(1.0 - rho**2)
        raw_max = np.empty(len(indices))
        raw_min = np.empty(len(indices))
        raw_max[0] = target_max[0]
        raw_min[0] = target_min[0]
        for position in range(1, len(indices)):
            epsilon = np.clip(rng.normal(), -2.5, 2.5)
            raw_max[position] = (
                rho * raw_max[position - 1]
                + (1.0 - rho) * target_max[position]
                + innovation_scale * epsilon
            )
            raw_min[position] = (
                rho * raw_min[position - 1]
                + (1.0 - rho) * target_min[position]
                + innovation_scale
                * epsilon
                * (target_min[position] / target_max[position])
            )
        delta_max[indices] = np.maximum(0.0, raw_max) * factors
        delta_min[indices] = np.maximum(0.0, raw_min) * factors

        result.loc[event_period, "RAIN"] *= 0.30
        result.loc[event_period, "IRRAD"] = np.minimum(
            35_000_000.0, result.loc[event_period, "IRRAD"] * 1.15
        )
        modified |= temperature_period | event_period

    def _update_temperature_and_vap(
        self,
        result: pd.DataFrame,
        variant: str,
        delta_min: np.ndarray,
        delta_max: np.ndarray,
        modified: np.ndarray,
    ) -> None:
        if not modified.any():
            return
        original_temp = result["TEMP"].to_numpy(copy=True)
        original_vap = result["VAP"].to_numpy(copy=True)
        tmin = result["TMIN"].to_numpy(copy=True) + delta_min
        tmax = np.maximum(tmin + 1.0, result["TMAX"].to_numpy(copy=True) + delta_max)
        temp = np.clip(original_temp + (delta_min + delta_max) / 2.0, tmin, tmax)

        result.loc[modified, "TMIN"] = np.round(tmin[modified], 2)
        result.loc[modified, "TMAX"] = np.round(tmax[modified], 2)
        result.loc[modified, "TEMP"] = np.round(temp[modified], 2)

        adjusted_tmin = result["TMIN"].to_numpy()
        adjusted_temp = result["TEMP"].to_numpy()
        if variant == "wet":
            relative_humidity = np.clip(
                original_vap / _saturation_vap(original_temp), 0.20, 0.98
            )
            vap = relative_humidity * _saturation_vap(adjusted_temp)
        else:
            vap = original_vap
        vap = np.minimum(vap, _saturation_vap(adjusted_tmin))
        result.loc[modified, "VAP"] = vap[modified]

    def _recalculate_et(self, result: pd.DataFrame, modified: np.ndarray) -> None:
        for index in np.flatnonzero(modified):
            weather = result.iloc[index]
            e0, es0, et0 = reference_ET(
                DAY=pd.Timestamp(weather["DAY"]).date(),
                LAT=self.latitude,
                ELEV=self.elevation,
                TMIN=float(weather["TMIN"]),
                TMAX=float(weather["TMAX"]),
                IRRAD=float(weather["IRRAD"]),
                VAP=float(weather["VAP"]),
                WIND=float(weather["WIND"]),
                ANGSTA=self.angst_a,
                ANGSTB=self.angst_b,
                ETMODEL="PM",
            )
            result.at[index, "E0"] = e0 / 10.0
            result.at[index, "ES0"] = es0 / 10.0
            result.at[index, "ET0"] = et0 / 10.0
