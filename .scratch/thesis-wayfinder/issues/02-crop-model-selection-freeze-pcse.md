# 02 — 作物模型选型决策：冻结 PCSE/WOFOST 并明确其局限性，排除 ORYZA/DSSAT

**Question:** 是否在专硕毕业论文中正式冻结当前已验证跑通的 Python 原生 PCSE/WOFOST 8.1 镇江水稻环境，将 ORYZA3 和 DSSAT（CERES-Rice）排除出实现范围（仅在绪论与讨论中说明），以规避 Fortran 外部封装的巨大工程风险？

**Type:** wayfinder:research

**Blocked by:** None — can start immediately.

**Status:** closed

## 决议结论 (Resolution)
1. **正式冻结 PCSE/WOFOST 8.1（镇江水稻参数）**：作为论文唯一闭环仿真验证沙箱。单季模拟 150~350ms，内存级零 I/O 交互，支持高并发采样。
2. **彻底排除 ORYZA3 与 DSSAT**：二者基于 Fortran 外部程序，依赖严苛固定列宽文本 I/O，无原生水稻 Gym 步进交互，存在多进程文件争用沙箱死锁风险；切换模型对计算机/信息专硕方法学创新增量为 0，且会增加 4~6 周无价值的工程内耗。
3. **学术合规处理**：在毕业论文方法章节明确披露 PCSE WOFOST 8.1 在水田水文（CWB 桶模型）和厌氧氮循环（CNB 好氧假设）上的机理简化，将其客观定义为 算法验证的基准交互仿真床（Benchmark Simulation Testbed）。
