# Wayfinder Map: 水稻农事规划与残缺记录恢复课题收敛

## Destination

确定一套范围收敛、消除方法矛盾（剥离高频RL、冻结PCSE作物模型、定位数值先验为对比基线、突出残缺农事追问修复核心创新）、且可在 3-4 个月内完成端到端实验与论文撰写的工科专硕技术路线与评测规程。

## Notes

- 涉及领域：农业信息工程、大语言模型智能体（LLM Agent）、过程型作物模型（PCSE/WOFOST）。
- 约束准则：严格限制工作量至专硕毕业合理边界（严禁无止境叠加模型平台与控制范式），每个方法模块必须有清晰的消融对照，拒绝伪闭环。
- 参考设计文档：[research.md](file:///home/joe/vscode/post_graduate/agri_sturctred_note/iwannagraduate/ricegym/research.md)。

## Decisions so far

- [02 — 作物模型选型决策：冻结 PCSE/WOFOST 并明确其局限性，排除 ORYZA/DSSAT](file:///home/joe/vscode/post_graduate/agri_sturctred_note/.scratch/thesis-wayfinder/issues/02-crop-model-selection-freeze-pcse.md) — 冻结 PCSE 镇江水稻环境，排除 ORYZA/DSSAT 规避 Fortran 文本 I/O 风险，在论文中披露仿真边界。

## Not yet specified

- 代理模型（Surrogate）具体网络架构选型（待决策 03 明确其作为数值基线后的输入输出契约再展开）。
- 阶段二口语农事受控降级数据集构建规则（待决策 04 统一方案 Schema 确定后再制定模糊化脚本）。
- 跨年份历史天气泛化性验证方案（待阶段一最小可行验证跑通后再细化评价年份）。

## Out of scope

- 切换/适配底层至 ORYZA3 或 DSSAT（CERES-Rice）Fortran 源码平台（工程成本过高，无算法方法创新增益）。
- 逐日或每 5 天滚动微观高频强化学习控制（不符合水稻田间农艺分期规律，与整季/剩余季规划范式冲突）。
- 真实农田大田传感器与农机硬件联调闭环（专硕论文严格限定在校准后的仿真评价环境）。
