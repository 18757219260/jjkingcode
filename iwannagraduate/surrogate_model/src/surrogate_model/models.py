from __future__ import annotations

import json
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
from lightgbm import LGBMRegressor
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from xgboost import XGBRegressor

from surrogate_model.features import FEATURE_COLUMNS


TARGET_COLUMN = "simulated_yield_kg_ha"


@dataclass(frozen=True)
class BenchmarkResult:
    metrics: dict[str, dict[str, float]]
    best_model_name: str
    feature_columns: tuple[str, ...]


def _training_arrays(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    required = set(FEATURE_COLUMNS) | {TARGET_COLUMN}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"dataset is missing columns: {sorted(missing)}")
    features = frame.loc[:, FEATURE_COLUMNS].astype(float)
    target = frame[TARGET_COLUMN].astype(float)
    if not np.isfinite(features.to_numpy()).all() or not np.isfinite(target).all():
        raise ValueError("training data contains non-finite values")
    return features, target


def benchmark_models(
    train: pd.DataFrame,
    validation: pd.DataFrame,
    output_dir: str | Path,
    *,
    seed: int,
) -> BenchmarkResult:
    x_train, y_train = _training_arrays(train)
    x_validation, y_validation = _training_arrays(validation)
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    models = {
        "xgboost": XGBRegressor(
            objective="reg:squarederror",
            n_estimators=500,
            max_depth=5,
            learning_rate=0.05,
            subsample=0.9,
            colsample_bytree=0.9,
            reg_lambda=1.0,
            random_state=seed,
            n_jobs=1,
            early_stopping_rounds=25,
        ),
        "lightgbm": LGBMRegressor(
            objective="regression",
            n_estimators=500,
            learning_rate=0.05,
            num_leaves=31,
            min_child_samples=10,
            subsample=0.9,
            colsample_bytree=0.9,
            reg_lambda=1.0,
            random_state=seed,
            n_jobs=1,
            verbosity=-1,
        ),
    }

    metrics: dict[str, dict[str, float]] = {}
    model_parameters = {
        name: model.get_params(deep=True) for name, model in models.items()
    }
    for name, model in models.items():
        fit_kwargs = {}
        if name == "xgboost":
            fit_kwargs["eval_set"] = [(x_validation, y_validation)]
            fit_kwargs["verbose"] = False
        else:
            fit_kwargs["eval_X"] = x_validation
            fit_kwargs["eval_y"] = y_validation
            fit_kwargs["callbacks"] = [lgb.early_stopping(25, verbose=False)]
        model.fit(x_train, y_train, **fit_kwargs)
        predictions = model.predict(x_validation).astype(float)
        metrics[name] = {
            "rmse": float(root_mean_squared_error(y_validation, predictions)),
            "mae": float(mean_absolute_error(y_validation, predictions)),
            "r2": float(r2_score(y_validation, predictions)),
        }
        joblib.dump(model, output_path / f"{name}.joblib")

    best_model_name = min(metrics, key=lambda name: metrics[name]["rmse"])
    manifest = {
        "best_model": best_model_name,
        "feature_columns": FEATURE_COLUMNS,
        "target_column": TARGET_COLUMN,
        "metrics": metrics,
        "model_parameters": model_parameters,
        "versions": {
            "joblib": version("joblib"),
            "lightgbm": version("lightgbm"),
            "numpy": version("numpy"),
            "pandas": version("pandas"),
            "scikit-learn": version("scikit-learn"),
            "xgboost": version("xgboost"),
        },
        "seed": seed,
    }
    (output_path / "metrics.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True, default=str), encoding="utf-8"
    )
    return BenchmarkResult(
        metrics=metrics,
        best_model_name=best_model_name,
        feature_columns=tuple(FEATURE_COLUMNS),
    )


def evaluate_model(model, dataset: pd.DataFrame) -> dict[str, float]:
    features, target = _training_arrays(dataset)
    predictions = np.asarray(model.predict(features), dtype=float)
    return {
        "rmse": float(root_mean_squared_error(target, predictions)),
        "mae": float(mean_absolute_error(target, predictions)),
        "r2": float(r2_score(target, predictions)),
    }
