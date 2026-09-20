import numpy as np
import pandas as pd

from surrogate_model.optimize import evaluate_plan, optimize_pareto


class YieldModel:
    def predict(self, features):
        return (
            3000.0
            + 8.0 * features["n0"].to_numpy()
            + 6.0 * features["n1"].to_numpy()
            + 10.0 * features["n2"].to_numpy()
            + 20.0 * features["w0"].to_numpy()
            + 30.0 * features["w1"].to_numpy()
            + 15.0 * features["w2"].to_numpy()
        )


def weather(year=2000):
    days = pd.date_range(f"{year}-04-20", f"{year}-10-20", freq="D")
    return pd.DataFrame(
        {
            "DAY": days.date,
            "TEMP": 25.0,
            "TMAX": 34.0,
            "RAIN": 0.2,
            "IRRAD": 18_000_000.0,
        }
    )


def test_plan_evaluation_has_three_correctly_directed_objectives():
    plan = {
        "transplant_offset": 0,
        "n0": 40.0,
        "n1": 40.0,
        "n2": 40.0,
        "w0": 2.0,
        "w1": 2.0,
        "w2": 2.0,
    }
    result = evaluate_plan(YieldModel(), weather(), year=2000, plan=plan)

    assert result["transplant_doy"] == 157
    assert result["total_n_kg_ha"] == 120.0
    assert result["total_irrigation_cm"] == 6.0
    assert result["objectives"] == (
        -result["predicted_yield_kg_ha"],
        120.0,
        6.0,
    )


def test_nsga2_returns_only_feasible_unique_candidates():
    result = optimize_pareto(
        YieldModel(),
        weather(),
        year=2000,
        population_size=32,
        generations=8,
        seed=2026,
    )

    assert not result.empty
    assert not result[
        ["transplant_offset", "n0", "n1", "n2", "w0", "w1", "w2"]
    ].duplicated().any()
    assert result["transplant_offset"].between(-10, 10).all()
    assert np.equal(result["transplant_offset"] % 1, 0).all()
    assert result["total_n_kg_ha"].between(120.0, 260.0).all()
    assert result["total_irrigation_cm"].between(2.0, 16.0).all()
    assert np.isfinite(result["predicted_yield_kg_ha"]).all()
