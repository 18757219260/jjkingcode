import numpy as np

from ricegym.envs import WeatherManager, ZhenjiangRiceEnv


CANONICAL_FIVE = ("hist_2000", "hist_2008", "hist_2013", "hist_2017", "hist_2022")


def test_all_five_historical_scenarios_reach_model_termination():
    for scenario_id in CANONICAL_FIVE:
        env = ZhenjiangRiceEnv()
        observation, info = env.reset(options={"scenario_id": scenario_id})
        terminated = truncated = False
        for _ in range(env.max_windows):
            observation, reward, terminated, truncated, info = env.step(
                np.zeros(2, dtype=np.float32)
            )
            if terminated or truncated:
                break
        assert terminated, (scenario_id, info)
        assert not truncated
        assert info["error"] is None
        assert info["raw_yield_kg_ha"] is not None
        assert info["raw_yield_kg_ha"] > 0
        assert observation[0] > 1.8


def test_all_126_scenarios_initialize_validly():
    env = ZhenjiangRiceEnv()
    for scenario_id in WeatherManager.SCENARIO_IDS:
        observation, info = env.reset(options={"scenario_id": scenario_id})
        assert env.observation_space.contains(observation)
        assert info["scenario_id"] == scenario_id
        assert info["split_group"] in ("train", "val", "test")
        assert info["stage"] == "TRANSPLANT"
