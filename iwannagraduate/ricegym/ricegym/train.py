"""Single-run PPO trainer for the RiceGym environment.

This module intentionally contains one fixed PPO configuration. It is a
training entry point, not a convergence or hyperparameter experiment runner.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any, Sequence

import gymnasium as gym
import numpy as np

from ricegym.baselines import FixedCalendarPolicy
from ricegym.evaluation import EpisodeResult, evaluate_policies
from ricegym.envs import WeatherManager, ZhenjiangRiceEnv


PPO_PARAMETERS: dict[str, Any] = {
    "n_steps": 64,
    "batch_size": 32,
    "learning_rate": 3e-4,
    "gamma": 0.99,
    "device": "cpu",
}


class ScenarioSamplingEnv(gym.Wrapper):
    """Choose one configured historical scenario on each episode reset."""

    def __init__(
        self,
        env: ZhenjiangRiceEnv,
        scenario_ids: Sequence[str],
        *,
        seed: int,
    ) -> None:
        super().__init__(env)
        if not scenario_ids:
            raise ValueError("At least one training scenario is required")
        valid = set(WeatherManager.SCENARIO_IDS) | set(WeatherManager.ALIASES.keys())
        unknown = set(scenario_ids) - valid
        if unknown:
            raise ValueError(f"Unknown training scenarios: {sorted(unknown)}")
        self.scenario_ids = tuple(WeatherManager.resolve_scenario_id(s) for s in scenario_ids)
        self._rng = np.random.default_rng(seed)

    def reset(
        self,
        *,
        seed: int | None = None,
        options: dict[str, Any] | None = None,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        if seed is not None:
            self._rng = np.random.default_rng(seed)
        options = dict(options or {})
        scenario_id = options.get("scenario_id")
        if scenario_id is None:
            scenario_id = self.scenario_ids[int(self._rng.integers(len(self.scenario_ids)))]
        else:
            scenario_id = WeatherManager.resolve_scenario_id(scenario_id)
        if scenario_id not in self.scenario_ids:
            raise ValueError(
                f"Scenario {scenario_id!r} is not in the training set {self.scenario_ids}"
            )
        options["scenario_id"] = scenario_id
        return self.env.reset(seed=seed, options=options)


class NormalizedPPOPolicy:
    """Adapt an SB3 policy trained with VecNormalize to raw RiceGym episodes."""

    def __init__(self, model: Any, normalizer: Any) -> None:
        self.model = model
        self.normalizer = normalizer

    def reset(self) -> None:
        return None

    def action(self, observation: np.ndarray, *, info: dict[str, Any]) -> np.ndarray:
        del info
        batch = np.asarray(observation, dtype=np.float32)[None, :]
        normalized = self.normalizer.normalize_obs(batch)
        action, _ = self.model.predict(normalized, deterministic=True)
        return np.asarray(action, dtype=np.float32).reshape(2)


def parse_scenarios(value: str) -> tuple[str, ...]:
    scenario_ids = tuple(item.strip() for item in value.split(",") if item.strip())
    if not scenario_ids:
        raise argparse.ArgumentTypeError("At least one scenario is required")
    valid = set(WeatherManager.SCENARIO_IDS) | set(WeatherManager.ALIASES.keys())
    unknown = set(scenario_ids) - valid
    if unknown:
        raise argparse.ArgumentTypeError(f"Unknown scenarios: {sorted(unknown)}")
    return tuple(WeatherManager.resolve_scenario_id(s) for s in scenario_ids)


def build_training_env(
    scenario_ids: Sequence[str],
    *,
    seed: int,
    monitor_dir: Path,
) -> Any:
    from stable_baselines3.common.monitor import Monitor

    base_env = ZhenjiangRiceEnv()
    sampled_env = ScenarioSamplingEnv(base_env, scenario_ids, seed=seed)
    return Monitor(
        sampled_env,
        filename=str(monitor_dir / "train"),
        allow_early_resets=True,
    )


def _require_rl_dependencies() -> tuple[Any, Any, Any, Any]:
    try:
        from stable_baselines3 import PPO
        from stable_baselines3.common.vec_env import DummyVecEnv, VecNormalize
    except ImportError as exc:
        raise RuntimeError(
            "PPO training requires the optional dependencies. "
            "Install them with: pip install -e '.[rl]'"
        ) from exc
    try:
        from stable_baselines3.common.monitor import Monitor
    except ImportError as exc:
        raise RuntimeError("Stable-Baselines3 Monitor is unavailable") from exc
    return PPO, DummyVecEnv, VecNormalize, Monitor


def train_ppo(
    *,
    output_dir: str | Path,
    total_timesteps: int,
    seed: int,
    train_scenarios: Sequence[str],
    tensorboard: bool = False,
) -> tuple[Any, Any, Path]:
    """Train one PPO model and save its model, normalization state, and logs."""
    if total_timesteps <= 0:
        raise ValueError("total_timesteps must be positive")
    output_path = Path(output_dir)
    monitor_dir = output_path / "monitor"
    tensorboard_dir = output_path / "tensorboard"
    monitor_dir.mkdir(parents=True, exist_ok=True)
    if tensorboard:
        tensorboard_dir.mkdir(parents=True, exist_ok=True)

    PPO, DummyVecEnv, VecNormalize, _ = _require_rl_dependencies()
    vector_env = DummyVecEnv(
        [
            lambda: build_training_env(
                train_scenarios,
                seed=seed,
                monitor_dir=monitor_dir,
            )
        ]
    )
    vector_env.seed(seed)
    normalized_env = VecNormalize(
        vector_env,
        norm_obs=True,
        norm_reward=False,
        clip_obs=10.0,
    )
    tensorboard_log = str(tensorboard_dir) if tensorboard else None
    model = PPO(
        "MlpPolicy",
        normalized_env,
        seed=seed,
        verbose=1,
        tensorboard_log=tensorboard_log,
        **PPO_PARAMETERS,
    )
    model.learn(total_timesteps=int(total_timesteps), progress_bar=False)
    model_path = output_path / "model.zip"
    normalize_path = output_path / "vecnormalize.pkl"
    model.save(model_path)
    normalized_env.save(normalize_path)
    return model, normalized_env, output_path


def _write_results(results: Sequence[EpisodeResult], path: Path) -> None:
    rows = [result.as_dict() for result in results]
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    csv_path = path.with_suffix(".csv")
    fields = [
        "policy_name",
        "scenario_id",
        "terminated",
        "truncated",
        "total_reward",
        "raw_yield_kg_ha",
        "effective_yield_kg_ha",
        "total_n_kg_ha",
        "total_water_cm",
        "cumulative_cost",
        "termination_reason",
        "error",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row[field] for field in fields})


def _write_comparison(results: Sequence[EpisodeResult], path: Path) -> None:
    grouped: dict[str, dict[str, EpisodeResult]] = {}
    for result in results:
        grouped.setdefault(result.scenario_id, {})[result.policy_name] = result
    fields = [
        "scenario_id",
        "ppo_raw_yield_kg_ha",
        "baseline_raw_yield_kg_ha",
        "ppo_minus_baseline_raw_yield_kg_ha",
        "ppo_total_n_kg_ha",
        "baseline_total_n_kg_ha",
        "ppo_total_water_cm",
        "baseline_total_water_cm",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for scenario_id, policies in grouped.items():
            ppo = policies.get("ppo")
            baseline = policies.get("fixed_calendar")
            if ppo is None or baseline is None:
                continue
            ppo_yield = ppo.raw_yield_kg_ha
            baseline_yield = baseline.raw_yield_kg_ha
            writer.writerow(
                {
                    "scenario_id": scenario_id,
                    "ppo_raw_yield_kg_ha": ppo_yield,
                    "baseline_raw_yield_kg_ha": baseline_yield,
                    "ppo_minus_baseline_raw_yield_kg_ha": (
                        ppo_yield - baseline_yield
                        if ppo_yield is not None and baseline_yield is not None
                        else None
                    ),
                    "ppo_total_n_kg_ha": ppo.total_n_kg_ha,
                    "baseline_total_n_kg_ha": baseline.total_n_kg_ha,
                    "ppo_total_water_cm": ppo.total_water_cm,
                    "baseline_total_water_cm": baseline.total_water_cm,
                }
            )


def evaluate_trained_model(
    model: Any,
    normalizer: Any,
    scenario_ids: Sequence[str],
) -> list[EpisodeResult]:
    normalizer.training = False
    normalizer.norm_reward = False
    policy = NormalizedPPOPolicy(model, normalizer)
    return evaluate_policies(
        ZhenjiangRiceEnv,
        {"ppo": policy},
        scenario_ids,
        deterministic=True,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Train one PPO RiceGym policy")
    parser.add_argument("--timesteps", type=int, default=2048)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--train-scenarios",
        type=parse_scenarios,
        default=WeatherManager.TRAIN_SCENARIOS,
        help="Comma-separated scenarios used during training (default: 112 training scenarios)",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/ppo"))
    parser.add_argument("--tensorboard", action="store_true")
    parser.add_argument("--compare-baseline", action="store_true")
    parser.add_argument("--baseline-calendar", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.compare_baseline and args.baseline_calendar is None:
        raise SystemExit("--compare-baseline requires --baseline-calendar")

    baseline: FixedCalendarPolicy | None = None
    if args.compare_baseline:
        probe_env = ZhenjiangRiceEnv()
        try:
            management = probe_env.config["management"]
            baseline = FixedCalendarPolicy.from_yaml(
                args.baseline_calendar,
                nitrogen_max=float(probe_env.action_space.high[0]),
                irrigation_max=float(probe_env.action_space.high[1]),
                decision_start=(
                    f"{int(management['transplant_month']):02d}-"
                    f"{int(management['transplant_day']):02d}"
                ),
                window_days=probe_env.window_days,
            )
        finally:
            probe_env.close()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    model, normalized_env, output_path = train_ppo(
        output_dir=args.output_dir,
        total_timesteps=args.timesteps,
        seed=args.seed,
        train_scenarios=args.train_scenarios,
        tensorboard=args.tensorboard,
    )
    config = {
        "seed": args.seed,
        "total_timesteps": args.timesteps,
        "train_scenarios": list(args.train_scenarios),
        "evaluation_scenarios": list(WeatherManager.SCENARIO_IDS),
        "ppo_parameters": PPO_PARAMETERS,
        "baseline_calendar": str(args.baseline_calendar) if args.baseline_calendar else None,
        "compare_baseline": args.compare_baseline,
    }
    (output_path / "run_config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    ppo_results = evaluate_trained_model(model, normalized_env, WeatherManager.SCENARIO_IDS)
    results = list(ppo_results)
    _write_results(ppo_results, output_path / "ppo_results.json")
    if baseline is not None:
        baseline_results = evaluate_policies(
            ZhenjiangRiceEnv,
            {"fixed_calendar": baseline},
            WeatherManager.SCENARIO_IDS,
        )
        results.extend(baseline_results)
        _write_results(baseline_results, output_path / "fixed_calendar_results.json")
        _write_comparison(results, output_path / "comparison.csv")
    normalized_env.close()


if __name__ == "__main__":
    main()
