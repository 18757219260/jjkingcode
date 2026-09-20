from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from surrogate_model.features import FEATURE_COLUMNS
from surrogate_model.models import benchmark_models


def frame(size: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    data = pd.DataFrame(
        {
            "pre_rain_mm": rng.uniform(0, 300, size),
            "season_tmean": rng.uniform(20, 30, size),
            "season_rain_mm": rng.uniform(200, 1000, size),
            "season_rad_mj": rng.uniform(1200, 2200, size),
            "season_heat_days": rng.integers(0, 30, size),
            "transplant_doy": rng.integers(146, 168, size),
            "n0": rng.uniform(30, 90, size),
            "n1": rng.uniform(20, 70, size),
            "n2": rng.uniform(40, 120, size),
            "w0": rng.uniform(1, 5, size),
            "w1": rng.uniform(0, 6, size),
            "w2": rng.uniform(1, 5, size),
        }
    )
    data["year"] = rng.integers(1984, 2026, size)
    data["split_group"] = "train"
    data["simulated_yield_kg_ha"] = (
        3500
        + 8 * data["n0"]
        + 5 * data["n1"]
        + 10 * data["n2"]
        + 30 * data["w1"]
        + 2 * data["season_tmean"]
    )
    return data


def test_benchmark_trains_continuous_models_and_persists_artifacts(tmp_path: Path):
    train = frame(160, 1)
    validation = frame(48, 2)
    result = benchmark_models(train, validation, tmp_path, seed=2026)

    assert set(result.metrics) == {"xgboost", "lightgbm"}
    assert result.best_model_name in result.metrics
    assert all(np.isfinite(metric["rmse"]) for metric in result.metrics.values())
    assert set(result.feature_columns) == set(FEATURE_COLUMNS)

    sample = validation.loc[:4, FEATURE_COLUMNS]
    for name in result.metrics:
        path = tmp_path / f"{name}.joblib"
        assert path.exists()
        restored = joblib.load(path)
        predictions = restored.predict(sample)
        assert predictions.shape == (5,)
        assert np.issubdtype(predictions.dtype, np.floating)
