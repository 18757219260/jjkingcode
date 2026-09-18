"""RiceGym package."""

from gymnasium.envs.registration import register

register(
    id="ZhenjiangRice-v0",
    entry_point="ricegym.envs:ZhenjiangRiceEnv",
)

from .envs import ZhenjiangRiceEnv

__all__ = ["ZhenjiangRiceEnv"]
