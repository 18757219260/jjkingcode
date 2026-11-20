---
name: agri-structed
description: Use when extracting wheat or rice farming records (field logs, oral descriptions), appending/correcting operations, or looking up requested soil, historical-weather, or variety references for a plot season.
---

# 农事事实结构化提取与两阶段记录

本技能处理水稻/小麦标准农事记录提取与入库。详细数据契约见 `references/schema_and_mapping.md`，土壤、历史气象与品种查询工具见 `references/auxiliary_tools.md`。

## 执行流程状态机

### 步骤 1：上下文与意图对齐
- **新建记录**：地块作季明确时直接提取；若地块/作季模糊，调用 `AgriRead(action="context")` 消歧。
- **修改/补充**：调用 `AgriRead(action="pending"|"records"|"record")` 获取目标 `event_id` 或 `record_id`；补充传 `intent="supplement"`，纠错传 `intent="correct"`。

### 步骤 2：事实提取与预览（强制网关）
- 提取用户陈述事实（未提及字段遵循领域静默原则保持 `null` 或缺省，严禁臆造）。
- **任何轮次一律先调用 `AgriPreview`** 生成草稿、折纯计算与校验结果。
- **红线禁令**：严禁在本步骤直接调用 `AgriCommit`。必须获得 `preview_id` 且经过用户确认。

### 步骤 3：交互核对与挂起等待（完成准则）
- 若存在地块或关键品种歧义，可先用 `tools/variety.py` 核实本地品种档案，再调用 `AskUserQuestion(options=[...])` 进行单选消歧。
- 当信息满足记录条件时，调用 `AskUserQuestion(question="已为您整理本次农事记录，请核对：", form=..., submit_label="确认并保存")` 下发预填表单。
- **阶段完成准则**：向用户展示表单后，**立即结束当前工具轮次，等待用户反馈**。

### 步骤 4：确认落盘
- **仅在用户在表单中点击确认提交后**，调用 `AgriCommit(preview_id=...)`。
- 若存在告警或重复，且用户已知情确认，分别传入 `acknowledge_warnings=true` 或 `allow_duplicate=true`。
- 严禁向 `AgriCommit` 传入未经预览确认的数据。
