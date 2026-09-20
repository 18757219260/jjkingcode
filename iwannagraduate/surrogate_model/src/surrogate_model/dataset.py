from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta

import json

import numpy as np
import pandas as pd

from surrogate_model.adapters import CropModelAdapter, WeatherScenario
from surrogate_model.features import compute_weather_features


TRAIN_YEARS = frozenset(
    {
        1984,
        1986,
        1988,
        1989,
        1990,
        1992,
        1993,
        1995,
        1996,
        1997,
        1998,
        1999,
        2002,
        2005,
        2007,
        2008,
        2009,
        2011,
        2012,
        2014,
        2015,
        2017,
        2019,
        2020,
        2022,
        2023,
        2024,
        2025,
    }
)
VALIDATION_YEARS = frozenset({1991, 2001, 2003, 2004, 2006, 2018, 2021})
TEST_YEARS = frozenset({1985, 1987, 1994, 2000, 2010, 2013, 2016})


def split_for_year(year: int) -> str:
    if year in TRAIN_YEARS:
        return "train"
    if year in VALIDATION_YEARS:
        return "val"
    if year in TEST_YEARS:
        return "test"
    raise ValueError(f"year {year} is outside the fixed 1984-2025 split")


def transplant_date(year: int, offset: int) -> date:
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ValueError("transplant offset must be an integer")
    if not -10 <= offset <= 10:
        raise ValueError("transplant offset must be between -10 and 10")
    return date(year, 6, 5) + timedelta(days=offset)


def build_dataset(
    plans: pd.DataFrame,
    scenarios: list[WeatherScenario],
    adapter: CropModelAdapter,
    *,
    split_group_override: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    required_plan_columns = {
        "plan_id",
        "transplant_offset",
        "n0",
        "n1",
        "n2",
        "w0",
        "w1",
        "w2",
    }
    missing = required_plan_columns.difference(plans.columns)
    if missing:
        raise ValueError(f"plans are missing columns: {sorted(missing)}")

    samples: list[dict] = []
    failures: list[dict] = []
    feature_cache: dict[tuple[str, int], dict[str, float | int]] = {}
    for scenario in scenarios:
        group = split_group_override or split_for_year(scenario.source_year)
        for _, plan in plans.iterrows():
            offset = int(plan["transplant_offset"])
            planting = transplant_date(scenario.source_year, offset)
            metadata = {
                "sample_id": f"{scenario.scenario_id}:{plan['plan_id']}",
                "plan_id": plan["plan_id"],
                "weather_scenario_id": scenario.scenario_id,
                "year": scenario.source_year,
                "weather_variant": scenario.variant,
                "is_perturbed": scenario.variant != "orig",
                "split_group": group,
            }
            cache_key = (scenario.scenario_id, offset)
            weather_features = feature_cache.get(cache_key)
            if weather_features is None:
                weather_features = compute_weather_features(scenario.weather, planting)
                feature_cache[cache_key] = weather_features
            features = {
                **weather_features,
                "transplant_doy": planting.timetuple().tm_yday,
                "n0": float(plan["n0"]),
                "n1": float(plan["n1"]),
                "n2": float(plan["n2"]),
                "w0": float(plan["w0"]),
                "w1": float(plan["w1"]),
                "w2": float(plan["w2"]),
            }
            result = adapter.simulate(
                year=scenario.source_year,
                weather=scenario.weather,
                transplant_date=planting,
                plan=plan,
            )
            if not result.success or result.yield_kg_ha is None:
                failures.append({**metadata, "error": result.error or "simulation failed"})
                continue
            if not np.isfinite(result.yield_kg_ha):
                failures.append({**metadata, "error": "non-finite simulated yield"})
                continue
            samples.append(
                {
                    **metadata,
                    **features,
                    "simulated_yield_kg_ha": result.yield_kg_ha,
                    "total_n_kg_ha": features["n0"] + features["n1"] + features["n2"],
                    "total_irrigation_cm": features["w0"] + features["w1"] + features["w2"],
                    "management_events": json.dumps(
                        [asdict(event) for event in result.management_events],
                        default=str,
                        ensure_ascii=False,
                    ),
                }
            )
    failure_columns = [
        "sample_id",
        "plan_id",
        "weather_scenario_id",
        "year",
        "weather_variant",
        "is_perturbed",
        "split_group",
        "error",
    ]
    return pd.DataFrame(samples), pd.DataFrame(failures, columns=failure_columns)
