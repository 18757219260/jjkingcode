from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import pandas as pd
from pymoo.algorithms.moo.nsga2 import NSGA2
from pymoo.core.problem import Problem
from pymoo.optimize import minimize

from surrogate_model.dataset import transplant_date
from surrogate_model.features import FEATURE_COLUMNS, compute_weather_features


_DECISION_COLUMNS = ["transplant_offset", "n0", "n1", "n2", "w0", "w1", "w2"]
_LOWER = np.array([-10.0, 30.0, 20.0, 40.0, 1.0, 0.0, 1.0])
_UPPER = np.array([10.0, 90.0, 70.0, 120.0, 5.0, 6.0, 5.0])


def _feature_values(
    weather: pd.DataFrame,
    year: int,
    plan: Mapping[str, float | int],
    weather_cache: dict[int, dict[str, float | int]] | None = None,
) -> dict[str, float | int]:
    offset_value = float(plan["transplant_offset"])
    if not offset_value.is_integer():
        raise ValueError("transplant_offset must be an integer")
    offset = int(offset_value)
    planting = transplant_date(year, offset)
    weather_features = None if weather_cache is None else weather_cache.get(offset)
    if weather_features is None:
        weather_features = compute_weather_features(weather, planting)
        if weather_cache is not None:
            weather_cache[offset] = weather_features
    return {
        **weather_features,
        "transplant_doy": planting.timetuple().tm_yday,
        "n0": float(plan["n0"]),
        "n1": float(plan["n1"]),
        "n2": float(plan["n2"]),
        "w0": float(plan["w0"]),
        "w1": float(plan["w1"]),
        "w2": float(plan["w2"]),
    }


def evaluate_plan(
    model,
    weather: pd.DataFrame,
    *,
    year: int,
    plan: Mapping[str, float | int],
) -> dict[str, float | int | tuple[float, float, float]]:
    missing = set(_DECISION_COLUMNS).difference(plan)
    if missing:
        raise ValueError(f"plan is missing fields: {sorted(missing)}")
    feature_values = _feature_values(weather, year, plan)
    feature_frame = pd.DataFrame([feature_values], columns=FEATURE_COLUMNS)
    predicted_yield = float(np.asarray(model.predict(feature_frame)).reshape(-1)[0])
    total_n = feature_values["n0"] + feature_values["n1"] + feature_values["n2"]
    total_water = feature_values["w0"] + feature_values["w1"] + feature_values["w2"]
    return {
        **{
            name: int(float(plan[name]))
            if name == "transplant_offset"
            else float(plan[name])
            for name in _DECISION_COLUMNS
        },
        "transplant_doy": feature_values["transplant_doy"],
        "predicted_yield_kg_ha": predicted_yield,
        "total_n_kg_ha": total_n,
        "total_irrigation_cm": total_water,
        "objectives": (-predicted_yield, total_n, total_water),
    }


class _SurrogateProblem(Problem):
    def __init__(self, model, weather: pd.DataFrame, year: int):
        super().__init__(
            n_var=7,
            n_obj=3,
            n_ieq_constr=2,
            xl=_LOWER,
            xu=_UPPER,
        )
        self.model = model
        self.weather = weather
        self.year = year
        self.weather_feature_cache: dict[int, dict[str, float | int]] = {}

    def _evaluate(self, x, out, *args, **kwargs):
        features = []
        total_n = []
        total_water = []
        for vector in np.atleast_2d(x):
            decoded = vector.copy()
            decoded[0] = np.rint(decoded[0])
            plan = dict(zip(_DECISION_COLUMNS, decoded))
            feature_values = _feature_values(
                self.weather,
                self.year,
                plan,
                self.weather_feature_cache,
            )
            features.append(feature_values)
            total_n.append(
                feature_values["n0"] + feature_values["n1"] + feature_values["n2"]
            )
            total_water.append(
                feature_values["w0"] + feature_values["w1"] + feature_values["w2"]
            )
        predictions = np.asarray(
            self.model.predict(pd.DataFrame(features, columns=FEATURE_COLUMNS)),
            dtype=float,
        )
        nitrogen = np.asarray(total_n, dtype=float)
        water = np.asarray(total_water, dtype=float)
        out["F"] = np.column_stack((-predictions, nitrogen, water))
        out["G"] = np.column_stack((120.0 - nitrogen, nitrogen - 260.0))


def optimize_pareto(
    model,
    weather: pd.DataFrame,
    *,
    year: int,
    population_size: int = 128,
    generations: int = 100,
    seed: int = 2026,
) -> pd.DataFrame:
    if population_size < 4 or generations < 1:
        raise ValueError("population_size must be >= 4 and generations must be >= 1")
    problem = _SurrogateProblem(model, weather, year)
    result = minimize(
        problem,
        NSGA2(pop_size=population_size, eliminate_duplicates=True),
        termination=("n_gen", generations),
        seed=seed,
        verbose=False,
    )
    if result.X is None:
        raise RuntimeError("NSGA-II did not find a feasible candidate")

    rows = []
    for vector in np.atleast_2d(result.X):
        decoded = vector.copy()
        decoded[0] = np.rint(decoded[0])
        evaluation = evaluate_plan(
            model,
            weather,
            year=year,
            plan=dict(zip(_DECISION_COLUMNS, decoded)),
        )
        evaluation.pop("objectives")
        rows.append(evaluation)
    frame = pd.DataFrame(rows)
    frame[_DECISION_COLUMNS[1:]] = frame[_DECISION_COLUMNS[1:]].round(8)
    frame = frame.drop_duplicates(subset=_DECISION_COLUMNS).reset_index(drop=True)
    return frame.sort_values(
        ["predicted_yield_kg_ha", "total_n_kg_ha", "total_irrigation_cm"],
        ascending=[False, True, True],
    ).reset_index(drop=True)
