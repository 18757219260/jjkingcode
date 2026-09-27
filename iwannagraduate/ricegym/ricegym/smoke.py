from __future__ import annotations

import argparse

import numpy as np

from ricegym.envs import WeatherManager, ZhenjiangRiceEnv


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a short ricegym smoke simulation")
    all_choices = WeatherManager.SCENARIO_IDS + tuple(WeatherManager.ALIASES.keys())
    parser.add_argument("--scenario", choices=all_choices, default="2008_orig")
    args = parser.parse_args()

    env = ZhenjiangRiceEnv()
    observation, info = env.reset(options={"scenario_id": args.scenario})
    steps = 0
    total_reward = 0.0
    while steps < env.max_windows:
        observation, reward, terminated, truncated, info = env.step(
            np.array([0.0, 0.0], dtype=np.float32)
        )
        total_reward += reward
        steps += 1
        if terminated or truncated:
            break
    print(
        {
            "scenario": args.scenario,
            "steps": steps,
            "date": info["date"],
            "terminated": terminated,
            "truncated": truncated,
            "raw_yield_kg_ha": info.get("raw_yield_kg_ha"),
            "total_reward": total_reward,
        }
    )


if __name__ == "__main__":
    main()
