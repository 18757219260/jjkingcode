# 01 — 决策范式收敛：废弃 5 日 MDP 强化学习，统一为关键物候期离散农事动作空间

**Question:** 是否废弃当前 ricegym 中的 5 日步长 Gymnasium MDP（高频微观控制），将动作空间重构为符合农艺规律的关键生育期（基肥、分蘖肥、拔节孕穗肥、灌浆水）整季/剩余季离散农事决策？

**Type:** wayfinder:grilling

**Blocked by:** None — can start immediately.

**Status:** ready-for-agent

## 背景与争议点
1. icegym 目前按照每 5 天 step 一次实现（RL MDP），这导致动作维度与田间农艺严重脱节（现实中不会每 5 天追肥一次）。
2. esearch.md 第 3.3 节和第 4.2 节明确提出的是 整季方案生成与有限轮修订以及交接点 T 之后的剩余季方案生成，均排除了高频滚动决策。
3. 若继续保留 5 日 MDP，PPO 基线与 LLM Agent 的规划输入输出完全不匹配，无法进行科学公平对比。
