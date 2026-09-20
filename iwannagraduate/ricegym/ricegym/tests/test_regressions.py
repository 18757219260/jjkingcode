from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

from ricegym.envs import ZhenjiangRiceEnv
from ricegym.evaluation import run_episode


def configuration(tmp_path, **changes):
    source = Path(__file__).parents[1] / 'configs' / 'environment.yaml'
    config = yaml.safe_load(source.read_text())
    for section, values in changes.items():
        config[section].update(values)
    path = tmp_path / 'custom.yaml'
    path.write_text(yaml.safe_dump(config))
    return path


def test_custom_configuration_is_used(tmp_path):
    env = ZhenjiangRiceEnv(config_path=configuration(tmp_path, management={'nitrogen_max_kg_ha': 25}))
    try:
        assert env.nitrogen_max == 25
        assert env.action_space.high[0] == 25
    finally:
        env.close()


@pytest.mark.parametrize('value', [0, -1, float('inf')])
def test_invalid_reward_scale_is_rejected(tmp_path, value):
    with pytest.raises(ValueError, match='yield_scale'):
        ZhenjiangRiceEnv(config_path=configuration(tmp_path, reward={'yield_scale_kg_ha': value}))


@pytest.mark.parametrize('field,value', [
    ('max_windows', 0),
    ('max_windows', 2.5),
    ('nitrogen_max_kg_ha', float('inf')),
    ('nitrogen_max_kg_ha', True),
    ('irrigation_max_cm', -1),
])
def test_invalid_management_config_is_rejected(tmp_path, field, value):
    with pytest.raises(ValueError, match=field):
        ZhenjiangRiceEnv(config_path=configuration(tmp_path, management={field: value}))


def test_invalid_weather_coordinates_are_rejected(tmp_path):
    with pytest.raises(ValueError, match='coordinates'):
        ZhenjiangRiceEnv(config_path=configuration(tmp_path, weather={'lat': 91}))


def test_observation_bounds_match_every_forecast_day():
    env = ZhenjiangRiceEnv()
    try:
        env.reset(options={'scenario_id': 'hist_2000'})
        env.weather_provider = lambda day: SimpleNamespace(TMIN=-10, TMAX=-2, TEMP=-5, RAIN=0, IRRAD=1e6)
        assert env.observation_space.contains(env._observation())
    finally:
        env.close()


class StubEnv:
    max_windows = 2
    def reset(self, **kwargs):
        return np.zeros(2), {}
    def step(self, action):
        return np.zeros(2), 0.0, False, False, {}


class Policy:
    def action(self, observation, *, info):
        return np.zeros(2)


def test_policy_exception_has_termination_reason():
    class BrokenPolicy(Policy):
        def action(self, observation, *, info):
            raise RuntimeError('bad policy')
    result = run_episode(StubEnv(), BrokenPolicy(), 'test')
    assert result.truncated and not result.terminated
    assert result.termination_reason == 'error'
    assert result.error == 'bad policy'


def test_evaluation_budget_exhaustion_has_termination_reason():
    result = run_episode(StubEnv(), Policy(), 'test')
    assert result.truncated
    assert result.termination_reason == 'max_windows'


def test_reset_exception_is_reported():
    class BrokenEnv(StubEnv):
        def reset(self, **kwargs):
            raise RuntimeError('reset failed')
    result = run_episode(BrokenEnv(), Policy(), 'test')
    assert result.truncated
    assert result.termination_reason == 'error'
    assert result.error == 'reset failed'


def test_policy_reset_exception_is_reported():
    class BrokenPolicy(Policy):
        def reset(self):
            raise RuntimeError('policy reset failed')
    result = run_episode(StubEnv(), BrokenPolicy(), 'test')
    assert result.truncated
    assert result.termination_reason == 'error'
    assert result.error == 'policy reset failed'


def test_calendar_rejects_event_that_would_be_silently_skipped():
    from ricegym.baselines.fixed_calendar import FixedCalendarPolicy, CalendarEvent
    with pytest.raises(ValueError, match='window'):
        FixedCalendarPolicy(
            [CalendarEvent('fertilize', '05-22', 10, 0)],
            nitrogen_max=60,
            irrigation_max=5,
        )
