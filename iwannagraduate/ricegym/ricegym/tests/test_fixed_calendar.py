from pathlib import Path

import numpy as np
import pytest

from ricegym.baselines import (
    FixedCalendarPolicy,
    IncompleteBaselineCalendarError,
)
from ricegym.envs import ZhenjiangRiceEnv


TEMPLATE = Path(__file__).parents[1] / "configs" / "fixed_calendar.yaml"


def completed_payload():
    return {
        "events": [
            {
                "name": "transplant",
                "month_day": "05-20",
                "nitrogen_kg_ha": 10.0,
                "irrigation_cm": 1.0,
            },
            {
                "name": "tillering",
                "month_day": "06-17",
                "nitrogen_kg_ha": 20.0,
                "irrigation_cm": 2.0,
            },
            {
                "name": "reproductive",
                "month_day": "07-15",
                "nitrogen_kg_ha": 15.0,
                "irrigation_cm": 1.5,
            },
            {
                "name": "grain_filling",
                "month_day": "08-05",
                "nitrogen_kg_ha": 0.0,
                "irrigation_cm": 0.5,
            },
        ]
    }


def make_policy(payload=None):
    return FixedCalendarPolicy.from_mapping(
        payload or completed_payload(), nitrogen_max=60.0, irrigation_max=5.0
    )


def test_shipped_template_rejects_all_blank_amounts():
    with pytest.raises(IncompleteBaselineCalendarError) as exc_info:
        FixedCalendarPolicy.from_yaml(TEMPLATE, nitrogen_max=60.0, irrigation_max=5.0)
    message = str(exc_info.value)
    assert message.count("nitrogen_kg_ha is blank") == 4
    assert message.count("irrigation_cm is blank") == 4


def test_calendar_emits_event_actions_and_explicit_zero_between_events():
    policy = make_policy()
    observation = np.zeros(35, dtype=np.float32)
    event_action = policy.action(observation, info={"date": "2000-05-20"})
    idle_action = policy.action(observation, info={"date": "2000-05-27"})
    np.testing.assert_array_equal(event_action, [10.0, 1.0])
    np.testing.assert_array_equal(idle_action, [0.0, 0.0])
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        policy.action(observation, info={"date": "May 20"})


def test_calendar_rejects_bad_dates_and_amounts():
    payload = completed_payload()
    payload["events"][1]["month_day"] = "05-20"
    payload["events"][2]["nitrogen_kg_ha"] = -1.0
    payload["events"][3]["irrigation_cm"] = 6.0
    with pytest.raises(IncompleteBaselineCalendarError) as exc_info:
        make_policy(payload)
    message = str(exc_info.value)
    assert "duplicates" in message
    assert "non-negative" in message
    assert "exceeds per-window limit" in message


def test_calendar_uses_configured_decision_grid():
    payload = {
        "events": [{
            "name": "custom_start",
            "month_day": "05-21",
            "nitrogen_kg_ha": 10.0,
            "irrigation_cm": 1.0,
        }]
    }
    policy = FixedCalendarPolicy.from_mapping(
        payload,
        nitrogen_max=60.0,
        irrigation_max=5.0,
        decision_start="05-21",
        window_days=7,
    )
    np.testing.assert_array_equal(
        policy.action(np.zeros(35, dtype=np.float32), info={"date": "2000-05-21"}),
        [10.0, 1.0],
    )


def test_completed_calendar_runs_one_season():
    env = ZhenjiangRiceEnv()
    policy = make_policy()
    observation, info = env.reset(options={"scenario_id": "hist_2008"})
    terminated = truncated = False
    while not terminated and not truncated:
        action = policy.action(observation, info=info)
        observation, reward, terminated, truncated, info = env.step(action)
    assert terminated
    assert not truncated
    assert info["error"] is None
    assert info["cumulative_n_kg_ha"] == pytest.approx(45.0)
    assert info["cumulative_water_cm"] == pytest.approx(5.0)
