import numpy as np
import pytest

from ricegym.envs import WeatherManager, ZhenjiangRiceEnv


@pytest.fixture(scope="module")
def env() -> ZhenjiangRiceEnv:
    return ZhenjiangRiceEnv()


def test_weather_manager_has_exact_126_scenarios():
    manager = WeatherManager()
    assert len(WeatherManager.SCENARIO_IDS) == 126
    assert tuple(item.scenario_id for item in manager.list_scenarios()) == WeatherManager.SCENARIO_IDS
    assert len(WeatherManager.TRAIN_SCENARIOS) == 112
    assert len(WeatherManager.VAL_SCENARIOS) == 7
    assert len(WeatherManager.TEST_SCENARIOS) == 7


def test_weather_manager_alias_resolution():
    manager = WeatherManager()
    for alias, canonical in WeatherManager.ALIASES.items():
        assert WeatherManager.resolve_scenario_id(alias) == canonical
        info_alias, wdp_alias = manager.get_scenario(alias)
        info_can, wdp_can = manager.get_scenario(canonical)
        assert info_alias.scenario_id == canonical
        assert info_alias.base_year == info_can.base_year
        assert wdp_alias == wdp_can


def test_reset_starts_at_transplant_dvs(env: ZhenjiangRiceEnv):
    observation, info = env.reset(options={"scenario_id": "hist_2000"})
    assert observation.shape == env.observation_space.shape
    assert env.observation_space.contains(observation)
    assert observation[0] == pytest.approx(0.33, abs=1e-6)
    assert observation[2] == pytest.approx(110.5, abs=1e-5)
    assert info["stage"] == "TRANSPLANT"
    assert info["date"] == "2000-05-20"


def test_seven_day_action_updates_water_and_nitrogen(env: ZhenjiangRiceEnv):
    env.reset(options={"scenario_id": "hist_2008"})
    observation, reward, terminated, truncated, info = env.step(
        np.array([12.0, 1.5], dtype=np.float32)
    )
    assert not terminated
    assert not truncated
    assert observation[6] == pytest.approx(12.0)
    assert observation[7] == pytest.approx(1.5)
    assert info["cumulative_n_kg_ha"] == pytest.approx(12.0)
    assert info["cumulative_water_cm"] == pytest.approx(1.5)
    assert info["date"] == "2008-05-27"
    assert len(env.trajectory) == 8


def test_action_values_are_clipped_at_environment_boundary(env: ZhenjiangRiceEnv):
    env.reset(options={"scenario_id": "hist_2013"})
    _, _, _, _, info = env.step(np.array([999.0, 999.0], dtype=np.float32))
    assert info["nitrogen_kg_ha"] == env.nitrogen_max
    assert info["irrigation_cm"] == env.irrigation_max


def test_nonfinite_action_is_rejected(env: ZhenjiangRiceEnv):
    env.reset(options={"scenario_id": "hist_2017"})
    with pytest.raises(ValueError, match="finite"):
        env.step(np.array([np.nan, 0.0], dtype=np.float32))


def test_same_seed_and_scenario_are_reproducible():
    first = ZhenjiangRiceEnv()
    second = ZhenjiangRiceEnv()
    obs_first, info_first = first.reset(seed=11, options={"scenario_id": "hist_2022"})
    obs_second, info_second = second.reset(seed=11, options={"scenario_id": "hist_2022"})
    np.testing.assert_array_equal(obs_first, obs_second)
    assert info_first["date"] == info_second["date"]
    next_first = first.step(np.array([4.0, 0.5], dtype=np.float32))
    next_second = second.step(np.array([4.0, 0.5], dtype=np.float32))
    np.testing.assert_array_equal(next_first[0], next_second[0])
    assert next_first[1:4] == next_second[1:4]
