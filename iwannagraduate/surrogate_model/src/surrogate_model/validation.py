from __future__ import annotations

from dataclasses import asdict
import json

import numpy as np
import pandas as pd

from surrogate_model.adapters import CropModelAdapter
from surrogate_model.dataset import transplant_date


def _nondominated(objectives: np.ndarray) -> np.ndarray:
    mask = np.ones(len(objectives), dtype=bool)
    for index, candidate in enumerate(objectives):
        if not mask[index]:
            continue
        dominated = np.all(objectives <= candidate, axis=1) & np.any(
            objectives < candidate, axis=1
        )
        if dominated.any():
            mask[index] = False
    return mask


def validate_pareto_candidates(
    candidates: pd.DataFrame,
    adapter: CropModelAdapter,
    weather: pd.DataFrame,
    *,
    year: int,
) -> pd.DataFrame:
    required = {
        "transplant_offset",
        "n0",
        "n1",
        "n2",
        "w0",
        "w1",
        "w2",
        "predicted_yield_kg_ha",
        "total_n_kg_ha",
        "total_irrigation_cm",
    }
    missing = required.difference(candidates.columns)
    if missing:
        raise ValueError(f"candidates are missing columns: {sorted(missing)}")

    rows = []
    for _, candidate in candidates.iterrows():
        planting = transplant_date(year, int(candidate["transplant_offset"]))
        result = adapter.simulate(
            year=year,
            weather=weather,
            transplant_date=planting,
            plan=candidate,
        )
        row = candidate.to_dict()
        row["validation_success"] = result.success
        row["validation_error"] = result.error
        row["validated_yield_kg_ha"] = result.yield_kg_ha
        if result.success and result.yield_kg_ha is not None:
            error = float(result.yield_kg_ha - candidate["predicted_yield_kg_ha"])
            row["yield_error_kg_ha"] = error
            row["yield_error_percent"] = (
                100.0 * error / result.yield_kg_ha if result.yield_kg_ha else np.nan
            )
        else:
            row["yield_error_kg_ha"] = np.nan
            row["yield_error_percent"] = np.nan
        row["management_events"] = json.dumps(
            [asdict(event) for event in result.management_events],
            default=str,
            ensure_ascii=False,
        )
        rows.append(row)

    frame = pd.DataFrame(rows)
    frame["actual_pareto"] = False
    successful = frame["validation_success"] & frame["validated_yield_kg_ha"].notna()
    if successful.any():
        objectives = np.column_stack(
            [
                -frame.loc[successful, "validated_yield_kg_ha"].to_numpy(),
                frame.loc[successful, "total_n_kg_ha"].to_numpy(),
                frame.loc[successful, "total_irrigation_cm"].to_numpy(),
            ]
        )
        frame.loc[successful, "actual_pareto"] = _nondominated(objectives)
    frame["actual_pareto"] = frame["actual_pareto"].astype(bool)
    return frame
