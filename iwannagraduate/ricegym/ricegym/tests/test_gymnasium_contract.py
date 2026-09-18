from gymnasium.utils.env_checker import check_env

from ricegym.envs import ZhenjiangRiceEnv


def test_gymnasium_checker():
    check_env(ZhenjiangRiceEnv(), skip_render_check=True)
