"""Dependency-light episode evaluation for RiceGym policies."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .envs.weather_manager import WeatherManager


@dataclass(frozen=True)
class EpisodeResult:
    policy_name: str
    scenario_id: str
    terminated: bool
    truncated: bool
    total_reward: float
    raw_yield_kg_ha: float | None
    effective_yield_kg_ha: float | None
    total_n_kg_ha: float
    total_water_cm: float
    cumulative_cost: float | None
    termination_reason: str | None
    error: str | None
    actions: tuple[list[float], ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _get_action(
    policy: Any,
    observation: np.ndarray,
    info: Mapping[str, Any],
    *,
    deterministic: bool,
) -> np.ndarray:
    if hasattr(policy, "action"):
        action = policy.action(observation, info=info)
    elif hasattr(policy, "predict"):
        prediction = policy.predict(observation, deterministic=deterministic)
        action = prediction[0] if isinstance(prediction, tuple) else prediction
    else:
        raise TypeError("Policy must provide action() or predict()")
    return np.asarray(action, dtype=np.float32).reshape(2)


def run_episode(
    env: Any,
    policy: Any,
    scenario_id: str,
    *,
    policy_name: str = "policy",
    deterministic: bool = True,
) -> EpisodeResult:
    actions: list[list[float]] = []
    total_reward = 0.0
    terminated = False
    truncated = False
    final_info: dict[str, Any] = {}
    error: str | None = None

    try:
        if hasattr(policy, "reset"):
            policy.reset()
        observation, info = env.reset(options={"scenario_id": scenario_id})
        final_info = dict(info)
    except Exception as exc:
        error = str(exc)
        truncated = True
        final_info = {"error": error, "termination_reason": "error"}
    else:
        for _ in range(int(env.max_windows)):
            try:
                action = _get_action(
                    policy, observation, info, deterministic=deterministic
                )
                actions.append(action.astype(float).tolist())
                observation, reward, terminated, truncated, final_info = env.step(action)
            except Exception as exc:
                error = str(exc)
                truncated = True
                final_info = {
                    **final_info,
                    "error": error,
                    "termination_reason": "error",
                }
                break
            total_reward += float(reward)
            if terminated or truncated:
                break
            info = final_info

        if not terminated and not truncated:
            truncated = True
            error = "episode exceeded max_windows without termination"
            final_info = {
                **final_info,
                "error": error,
                "termination_reason": "max_windows",
            }

    reported_error = final_info.get("error")
    error = error or (str(reported_error) if reported_error else None)
    termination_reason = final_info.get("termination_reason")
    if termination_reason is None:
        if error:
            termination_reason = "error"
        elif terminated:
            termination_reason = "model_terminated"
        elif truncated:
            termination_reason = "max_windows"
    return EpisodeResult(
        policy_name=policy_name,
        scenario_id=scenario_id,
        terminated=bool(terminated),
        truncated=bool(truncated),
        total_reward=total_reward,
        raw_yield_kg_ha=_optional_float(final_info.get("raw_yield_kg_ha")),
        effective_yield_kg_ha=_optional_float(final_info.get("effective_yield_kg_ha")),
        total_n_kg_ha=float(final_info.get("cumulative_n_kg_ha", 0.0)),
        total_water_cm=float(final_info.get("cumulative_water_cm", 0.0)),
        cumulative_cost=_optional_float(final_info.get("cumulative_cost")),
        termination_reason=str(termination_reason) if termination_reason else None,
        error=error,
        actions=tuple(actions),
    )


def evaluate_policies(
    env_factory: Callable[[], Any],
    policies: Mapping[str, Any],
    scenario_ids: Sequence[str] = WeatherManager.SCENARIO_IDS,
    *,
    deterministic: bool = True,
) -> list[EpisodeResult]:
    results: list[EpisodeResult] = []
    for policy_name, policy in policies.items():
        for scenario_id in scenario_ids:
            env = env_factory()
            try:
                results.append(
                    run_episode(
                        env,
                        policy,
                        scenario_id,
                        policy_name=policy_name,
                        deterministic=deterministic,
                    )
                )
            finally:
                close = getattr(env, "close", None)
                if close is not None:
                    close()
    return results


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return float(value)
