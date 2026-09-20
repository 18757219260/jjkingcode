import pandas as pd

from surrogate_model.adapters import SimulationResult
from surrogate_model.validation import validate_pareto_candidates


class Adapter:
    def simulate(self, *, year, weather, transplant_date, plan):
        yield_value = 6000.0 + plan["n0"] - 2.0 * plan["w0"]
        return SimulationResult.succeeded(
            yield_kg_ha=yield_value,
            management_events=(),
        )


def weather(year=2000):
    days = pd.date_range(f"{year}-01-01", f"{year}-12-31", freq="D")
    return pd.DataFrame({"DAY": days.date})


def test_pareto_validation_reports_actual_yield_error_and_membership():
    candidates = pd.DataFrame(
        [
            {
                "transplant_offset": 0,
                "n0": 40.0,
                "n1": 40.0,
                "n2": 40.0,
                "w0": 2.0,
                "w1": 2.0,
                "w2": 2.0,
                "predicted_yield_kg_ha": 6100.0,
                "total_n_kg_ha": 120.0,
                "total_irrigation_cm": 6.0,
            },
            {
                "transplant_offset": 1,
                "n0": 50.0,
                "n1": 50.0,
                "n2": 50.0,
                "w0": 3.0,
                "w1": 3.0,
                "w2": 3.0,
                "predicted_yield_kg_ha": 6200.0,
                "total_n_kg_ha": 150.0,
                "total_irrigation_cm": 9.0,
            },
        ]
    )
    result = validate_pareto_candidates(
        candidates,
        Adapter(),
        weather(2000),
        year=2000,
    )

    assert result["validation_success"].all()
    assert result["validated_yield_kg_ha"].notna().all()
    assert result["yield_error_kg_ha"].notna().all()
    assert result["actual_pareto"].dtype == bool
    assert result["actual_pareto"].any()
