import numpy as np

from ricegym.evaluation import evaluate_policies, run_episode
from ricegym.envs import ZhenjiangRiceEnv


class ZeroActionPolicy:
    def reset(self):
        self.calls = []

    def action(self, observation, *, info):
        self.calls.append(info["scenario_id"])
        return np.zeros(2, dtype=np.float32)


class PredictPolicy:
    def __init__(self):
        self.deterministic_values = []

    def predict(self, observation, *, deterministic):
        self.deterministic_values.append(deterministic)
        return np.zeros(2, dtype=np.float32), None


def test_evaluation_preserves_requested_order_and_final_metrics():
    policy = ZeroActionPolicy()
    scenarios = ("hist_2000", "hist_2022")
    results = evaluate_policies(
        ZhenjiangRiceEnv,
        {"zero": policy},
        scenarios,
    )
    assert [result.scenario_id for result in results] == list(scenarios)
    assert all(result.terminated for result in results)
    assert all(result.raw_yield_kg_ha is not None for result in results)
    assert all(result.error is None for result in results)


def test_evaluation_supports_sb3_style_predict():
    policy = PredictPolicy()
    result = run_episode(
        ZhenjiangRiceEnv(),
        policy,
        "hist_2008",
        policy_name="fake_ppo",
    )
    assert result.terminated
    assert result.error is None
    assert policy.deterministic_values
    assert all(policy.deterministic_values)
