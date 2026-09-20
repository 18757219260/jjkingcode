# 镇江水稻代理模型与多目标优化

该包独立完成：NASA POWER逐日天气、dry/wet/heat训练增强、PCSE产量样本、XGBoost/LightGBM连续回归、NSGA-II三目标搜索和PCSE回代验证。它不修改或训练RiceGym强化学习环境。

## 输入与输出

模型输入固定为12维：

```text
pre_rain_mm, season_tmean, season_rain_mm, season_rad_mj,
season_heat_days, transplant_doy, n0, n1, n2, w0, w1, w2
```

标签为 `simulated_yield_kg_ha`（PCSE终末TWSO，kg/ha）。优化目标为最大化预测产量、最小化总施氮量、最小化总灌溉量。

管理事件：`n0/w0` 在移栽日触发，`n1` 在DVS=0.40、`n2/w1` 在DVS=0.75、`w2` 在DVS=1.00触发。每次模拟输出实际施用日期、DOY和触发时DVS。

## 安装与测试

```bash
uv pip install -e iwannagraduate/surrogate_model
pytest -c iwannagraduate/surrogate_model/pyproject.toml iwannagraduate/surrogate_model/tests
```

PCSE模拟依赖本机 `$PCSE_USER_HOME/pcse.db` 中的 grid 31031 站点与土壤参数。首次NASA POWER读取需要网络，之后使用PCSE及本包缓存。

## 命令

```bash
surrogate-model sample --output iwannagraduate/surrogate_model/artifacts/run
surrogate-model weather --config iwannagraduate/surrogate_model/configs/pilot.yaml --output iwannagraduate/surrogate_model/artifacts/run
surrogate-model generate --config iwannagraduate/surrogate_model/configs/pilot.yaml --output iwannagraduate/surrogate_model/artifacts/run
surrogate-model benchmark --dataset iwannagraduate/surrogate_model/artifacts/run/samples.csv --output iwannagraduate/surrogate_model/artifacts/run/models
surrogate-model optimize \
  --model iwannagraduate/surrogate_model/artifacts/run/models/xgboost.joblib \
  --weather-dir iwannagraduate/surrogate_model/artifacts/run/weather --year 2000 \
  --output iwannagraduate/surrogate_model/artifacts/run/pareto_2000.csv
surrogate-model validate-pareto \
  --config iwannagraduate/surrogate_model/configs/pilot.yaml \
  --candidates iwannagraduate/surrogate_model/artifacts/run/pareto_2000.csv \
  --weather-dir iwannagraduate/surrogate_model/artifacts/run/weather --year 2000 \
  --output iwannagraduate/surrogate_model/artifacts/run/pareto_2000_validated.csv
```

完整流程：

```bash
surrogate-model pilot --config iwannagraduate/surrogate_model/configs/pilot.yaml --output iwannagraduate/surrogate_model/artifacts/run
```

## 数据隔离

天气变体只从28个训练年份生成，并始终跟随来源年份留在训练集。验证和测试年份仅使用原始历史天气。额外32套管理方案只用于 `management_holdout`，不参与训练或调参。

历史天气测试和合成压力情景必须分别报告。所有产量是PCSE/WOFOST模型结果，不是田间实测产量，也不是CERES-Rice结果。当前WOFOST参数化未证明包含显式的水稻花粉高温败育机理，`season_heat_days`只能学习PCSE实际产生的响应，不能据此宣称真实热害绝收效应。

移栽后120天天气属于已知完整天气情景，因此当前优化结果是历史/合成天气下的事后情景最优，不是移栽时可获得的实时预测建议。`heat`同时改变温度、降水和辐射，应表述为高温—少雨—高辐射复合情景，不能解释为单一温度因果效应。
