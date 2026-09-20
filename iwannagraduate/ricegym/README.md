# RiceGym 镇江水稻环境

`ricegym` 是一个独立的 Gymnasium 原型环境，将 `pcse_datawhale` 中的镇江水稻参数接入七日水肥管理动作。它只用于验证环境、输入和模型反馈接口，不代表最终论文模型、强化学习效果或田间增产结论。

## 当前契约

- 品种：`Rice_Zhenjiang_JS`。
- 模型：PCSE WOFOST 8.1 水氮限制模型 `Wofost81_NWLP_CWB_CNB`。
- 移栽：对外阶段名为 `TRANSPLANT`；模型使用 `crop_start_type="emergence"` 读取参数中的 `DVSI=0.33` 和 `TDWI=130.0`。
- 情景：离线缓存中的 `hist_2000`、`hist_2008`、`hist_2013`、`hist_2017`、`hist_2022`。
- 动作：`[nitrogen_kg_ha, irrigation_cm]`，每个七日窗口开始时执行一次。
- 观测：固定长度数值向量；日期、情景、阶段和轨迹在 `info` 中返回。
- API：`reset(seed=None, options=None)` 与 `step(action)` 遵循 Gymnasium API。

## 安装与运行

在仓库根目录执行：

```bash
uv pip install --python .venv/bin/python -e iwannagraduate/ricegym
PYTHONPATH=iwannagraduate/ricegym .venv/bin/python -m ricegym.smoke --scenario hist_2008
PYTHONPATH=iwannagraduate/ricegym .venv/bin/python -m pytest iwannagraduate/ricegym/ricegym/tests -q
```

也可以直接创建环境：

```python
import gymnasium as gym
import ricegym

env = gym.make("ZhenjiangRice-v0")
observation, info = env.reset(options={"scenario_id": "hist_2008"})
observation, reward, terminated, truncated, info = env.step([20.0, 1.0])
```

## 固定日历基线

`configs/fixed_calendar.yaml` 是一个**不可直接执行的模板**。它预留四个节点：移栽期、分蘖期、拔节孕穗期和灌浆期；其中 `nitrogen_kg_ha` 与 `irrigation_cm` 故意为空，空值不会被解释为零，也没有内置农艺推荐值。

请复制模板并填写四个节点的实际数值。策略会严格检查日期、水肥数值、非负性和每个七日窗口的动作上限；事件日期还必须落在从 5 月 20 日开始的七日决策点上，否则环境永远不会执行该事件。任何未填写、越界或无法执行的字段都会在运行前报错。

## PPO 训练

PPO 是可选依赖，不引入旧 CropGym 的 TensorFlow、旧版 Gym 或旧版 Stable-Baselines3：

```bash
uv pip install --python .venv/bin/python -e 'iwannagraduate/ricegym[rl]'
PYTHONPATH=iwannagraduate/ricegym .venv/bin/python -m ricegym.train \
  --timesteps 128 \
  --output-dir iwannagraduate/ricegym/outputs/ppo-smoke
```

训练目录会保存：

- `model.zip`：PPO 模型；
- `vecnormalize.pkl`：观测归一化状态，必须和模型一起保留；
- `monitor/`：Monitor 训练日志；
- `tensorboard/`：启用 `--tensorboard` 时生成；
- `run_config.json`、`ppo_results.json/csv`：本次运行配置和五个情景的基础评估结果。

填写完成的日历后，可以额外比较固定日历策略：

```bash
PYTHONPATH=iwannagraduate/ricegym .venv/bin/python -m ricegym.train \
  --timesteps 128 \
  --output-dir iwannagraduate/ricegym/outputs/ppo-with-baseline \
  --compare-baseline \
  --baseline-calendar /path/to/completed_fixed_calendar.yaml
```

比较输出只用于确认 PPO 和固定日历在相同五个历史情景上能够运行，不代表收敛、最优性、统计显著性、泛化能力或田间增产结论。本阶段不包含收敛性测试和超参数实验。
