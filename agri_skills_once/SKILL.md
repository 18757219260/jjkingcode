---
name: agri-skills-once
description: Use when the user provides colloquial Chinese farming operation descriptions for wheat or rice crops (fertilizing, irrigation, pesticide, yield, cost, growth stages, field plots) that need structured recording and validation.
---

# 农业口语一次性结构化技能 (Agri Skills Once)

## Overview

将农户口语化的中文农业描述一次性提取为标准结构化数据，调用 [schema.py](schema.py) 校验与公制归一化，支持多农时增量合并落盘至 `skill_outputs/` 目录，并输出 Markdown 结构化卡片与异常提示。

**核心原则：**
- **公制统一标准** — 斤自动折算为千克（1斤=0.5kg），公分/寸折算为厘米，方折算为毫米水层，农历自动换算为标准公历 `YYYY-MM-DD`。
- **硬校验 vs 软警告分离** — 不可能的值（负值/时序颠倒/无效日历）直接报硬错误并拒绝落盘；超出常规范围的值（高产田/大用量）生成 `validation_warnings` 软警告提示确认。
- **多农时增量智能合并** — 农户在不同生长阶段（播种/追肥/收获）多次口述时，系统基于“管理分区+年份”自动合并到同一档案，避免覆盖历史。
- **模块化轻量解耦** — 外部工具与扩展分类（GIS、土壤养分、成本效益、气象、品种库）通过 [config.json](config.json) 一键开关，默认全关保持纯粹。

## When to Use

- 仅小麦（冬小麦/春小麦）和水稻
- 农户口语化的农事操作描述

## 数据结构

```
数据结构体系
├── 1. 基本信息 (basic_info: 管理分区, 品种名称, 作物类型, 地块位置, 面积, 年份)
├── 2. 耕作与整地 (tillage_info: 前茬作物, 秸秆处理, 泡田, 耕地, 耕深, 打浆, 平地方式)
├── 3. 播种与移栽 (sowing_info: 种植方式, 播种日期, 播量, 播深, 育秧, 移栽, 行株距, 穴苗数, 基本苗)
├── 4. 施肥管理 (fertilization_records: 施肥类型(底肥/追肥), 肥料类型, 施肥量, 方式, 备注)
├── 5. 灌溉与排水 (irrigation_records: 灌排类型, 操作日期, 水深描述, 排水状态, 灌水量, 灌溉方式)
├── 6. 植保防治 (plant_protection_records: 喷药日期, 防治对象, 药剂名称, 用量, 施药方式)
├── 7. 巡田与生育期 (scouting_and_phenology: 巡田见闻列表 + 关键生理发育期标记)
├── 8. 收获信息 (harvest_info: 收获日期, 亩产量, 含水量, 备注)
├── 9. 土壤与测土养分 (soil_and_nutrients: 可选扩展，由 config.json 中的 enable_soil 开启)
├── 10. 成本与经济效益 (cost_and_economics: 可选扩展，由 config.json 中的 enable_costs 开启)
└── 11. 杂项与系统上下文 (gis_info, weather_ref, notes, validation_warnings, raw_input)
```

## Core Flow (一次性执行工作流)

### Phase 0 — 加载配置与初始化

1. 读取 [config.json](config.json) 确定是否启用扩展模块（`enable_gis`, `enable_costs`, `enable_soil`, `enable_weather`, `enable_variety`）。
2. 环境依赖：Python 3.10+，`pydantic>=2.0`，`zhdate`。

### Phase 1 — 一次性口语提取与公制折算

从农户提供的全部口语信息中提取所有明确提及的字段：
- **术语与单位标准化**：口语/方言查 [terminology_guide.md](terminology_guide.md) 标准化；杂项见闻记入 `notes` 或 `scouting_records`。
- **字段定位与折算**：查 [field_mapping.md](field_mapping.md) 定位字段。
- **基准年份与日期精度**：
  - 口述未明示年份的完整月日，基准年份统一参考当前系统时间（调用 `datetime.date.today().year`）。
  - 只有月份或“上旬/中旬/下旬”时不得猜成某一天；应追问具体日期，无法确认则保留在 `notes`。
- **作物类型识别**：
  - 提到“越冬/返青” -> `winter_wheat`
  - 小麦但无越冬/返青 -> `spring_wheat`
  - 提到“育秧/插秧/落谷/泡田/打浆” -> `rice`
- **未提及字段处理**：未提及的字段保持 `null` 或空列表 `[]`，**绝不编造虚假数据**。

### Phase 2 — 严格硬校验与软校验

调用 [schema.py](schema.py) 执行双层校验：
1. **硬校验拦截 (Hard Validation)**：
   - 物理不可能值（用量 < 0、深度 < 0、产量 < 0、无效日历如 2月30日）直接抛出 `ValidationError`；
   - 时序严重颠倒（移栽早于播种、收获早于插秧/播种、打浆早于泡田、平地早于耕地、施肥打药晚于收获）。
   - **硬拦截响应**：直接停止落盘，在回复中明确指出错误原因（例如：`⚠️ 校验失败：收获日期早于插秧日期，请核对！`）。
2. **软校验检查 (Soft Validation)**：
   - 检查亩产是否超出常规高产区间（水稻 > 850kg/亩，小麦 > 650kg/亩）；
   - 检查单次施肥是否过量（尿素单次 > 50kg/亩）或偏低；
   - 生成 `validation_warnings` 提示，允许正常落盘。

### Phase 3 — 增量合并与文件落盘

数据持久化与多轮合并**必须且只能通过执行以下 Python 代码完成**：
```python
from schema import merge_and_save_record
result = merge_and_save_record(extracted_dict, output_dir="skill_outputs")
```
- **工作机制**：系统自动加载该地块在 `skill_outputs/{管理分区}_{年份}.json` 的历史档案，执行单值字段安全补充、事件列表业务指纹复合去重追加（施肥/灌溉/植保/巡田），以及口述与备注列表追加。
- **⚠️ 严禁行为**：**严禁自行手写 `json.dump` 覆盖写入旧文件**，否则会导致上一轮的播种或整地历史数据丢失！

### Phase 4 — 三段式结果交付输出

向用户输出完整的三段式交付格式：
1. **结构化卡片 / Markdown 摘要表**：清晰展示本次提取及合并后的最新农事状态（标明原口语与折算后公制数值）；
2. **⚠️ 业务与农艺提示**（若存在 `validation_warnings` 软警告，醒目提示用户）；
3. **JSON 保存路径**：展示落盘的 JSON 路径。

## Common Mistakes

| 错误操作 | 正确规范 |
| :--- | :--- |
| 将“下种30斤”直接存为 30 | 必须折算为公制 15.0 kg/亩 |
| 农户未提及年份时随意脑补历史年份 | 调用 `datetime.date.today()` 动态获取基准年，冬小麦秋播自动推导为 `today.year - 1` |
| 农户未提及的字段填入默认值或编造猜测 | 保持 null 或空列表 [] |
| 自行用 json.dump 覆盖档案导致前序农时数据丢失 | 必须且只能调用 `merge_and_save_record` 进行智能合并 |
| 遇到时序冲突（如收获早于播种）仍然强行存盘 | 严格触发硬拦截报错，拒绝落盘 |
| 外部工具报错导致主流程中断 | 外部工具一律降级跳过，不影响核心大类抽取 |
