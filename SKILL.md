---
name: agri-structure-note
description: Use when the user provides colloquial Chinese farming operation descriptions for wheat or rice crops, including fertilizer, irrigation, pesticide, topdressing, basal fertilizer, yield, cost, growth stages, or field plots. Also trigger when the user inputs farming data that needs structured recording and validation.
---

# 农业结构化记录 (Agri Structure Note)

## Overview

将农户口语化的中文农业描述提取为结构化数据，用 [schema.py](schema.py) 校验，以 Markdown 表格展示结果并分轮追问缺失字段。

**核心原则：**
- **硬校验 vs 软警告分离** — 不可能的值（负值/时序颠倒/非法枚举）报硬错误必须修正；超出常规范围的值（高产田/大用量）给软警告，农户确认即可保留。
- **分轮追问，不挤牙膏也不一口气全问** — 必问信息第 1 轮问完，按话题分组第 2 轮逐组追问，选填项第 3 轮标注"可不答"。
- **方言靠理解，不靠硬编码** — 口语→字段映射和方言变体统一查 [terminology_guide.md](terminology_guide.md)，不确定直接问农户。

## When to Use

- 农户用口语描述小麦或水稻的农事操作（施肥、灌溉、打药、成本、产量等）
- 需要多轮对话逐步补全结构化记录
- 需要校验数据合理性并输出完整记录

**When NOT to use:**
- 非小麦/水稻作物（如玉米、大豆）— schema.py 不支持
- 输入已是完全结构化的 JSON 数据
- 仅闲聊式问答，无需结构化记录

## Core Flow

### Phase 0 — 加载上下文

读取 `skill_inputs/*.geojson` → 构建 FieldBlock 列表。无地块则提示用户先在 GIS 系统中绘制。

整个对话过程中自然记住：农户已确认过的单位换算（如"1袋50斤"）、已回答的字段、作物类型——这些都是同一段对话内的上下文，不要重复追问。

### Phase 1 — 首次提取

从农户第一句话提取所有能确定的字段，然后输出**完整 Markdown 表格**（已提取 + 待补充）。

**提取要点：**
- 口语→字段映射：查 [terminology_guide.md](terminology_guide.md) 第 8 节；方言变体查第 1-7 节
- 非标单位：首次遇到"桶/袋/车"追问换算，记住换算值后本会话不再重复问
- 作物识别（关键决策）：

| 农户描述 | crop_type |
|---------|-----------|
| 提到"越冬期"或"返青期" | `winter_wheat` |
| 小麦但无越冬/返青环节 | `spring_wheat` |
| 提到"育秧期"或"移栽/插秧" | `rice` |

> ⚠️ 听到"小麦"不要直接判为 winter_wheat，先确认有无越冬/返青。

### Phase 2 — 分层追问

**第 1 轮（必问，一次性问完，最多 6-7 项）：**

| 字段 | 说明 |
|------|------|
| 作物类型 | 若尚未确定 |
| 地块 | 匹配 GeoJSON FieldBlock |
| 品种 | |
| 面积 | |
| 播种日期 | |
| 收获日期 | 水稻可问预计收获 |
| 产量 | |

**第 2 轮（按话题分组，一组一轮）：**

根据农户已提到的内容，逐组追问。没说到的组可以跳过。

| 分组 | 追问内容 | 是否必问 |
|------|---------|---------|
| 肥料 | 底肥种类+用量、追肥每次日期/品种/用量/方式 | 农户提过施肥则追问 |
| 灌溉 | 每次日期/方式/水量 | 农户提过浇水则追问 |
| 植保 | 每次日期/防治对象/药剂/方式 | 农户提过打药则追问 |
| 土壤基础 | 土质（砂土/壤土/黏土）、前茬作物、耕作方式 | ✅ 每个农户都能答，必问 |

> **土壤基础放这里而非第 1 轮**：土质/前茬/耕作方式农户张口就能答，但和第 1 轮的基础信息混在一起会显得问题太多，故归入话题组。

**第 3 轮（选填，明确标注"不知道可以不答"）：**

| 选填项 | 说明 |
|--------|------|
| 测土数据 | 有机质/NPK/pH。先问"有没有测土配方施肥建议卡？"；农户说"没测过"→ `soil_test_available=False`，跳过全部土壤养分字段，不再问 |
| 详细生育期日期 | 出苗/分蘖/拔节等具体日期，农户大概记得就问，记不得跳过 |
| 成本明细 | 种子/肥料/农药/灌溉/机械/地租，逐项 |
| 售卖价格 | |
| 含水量 | 收获时水分 |

**追问规则：**
- 已回答过的不重问
- 农户说"就这些"/"差不多了" → 停止追问，进入 Phase 3
- 农户说"不知道"/"没测过"/"不记得" → 标记跳过，不纠缠
- 每轮最多 5-6 个问题
- 每回答完一组，输出更新后的完整表格

### Phase 3 — 校验与确认

1. 运行 Pydantic 硬校验：先把当前提取结果写入 `tmp.json`，再校验（本项目用虚拟环境解释器 `.venv/bin/python`）：
   ```bash
   .venv/bin/python -c "from schema import FarmerSurveyRecord; print(FarmerSurveyRecord.model_validate_json(open('tmp.json').read()))"
   ```
   - 通过 → 进入软校验
   - 失败 → 用 `collect_validation_errors()` 一次性聚合所有错误，翻译成中文追问修正
2. 运行 `soft_validate()` 软校验，收集警告：

   ```python
   from schema import soft_validate
   warnings = soft_validate(record)
   ```

   将警告显示为"⚠️ 建议确认"区，农户可确认保留（如"产量确实这么高"）或修正。
3. 最终确认："以上信息确认无误吗？确认后保存。"

### Phase 4 — 保存

农户确认后写入 `skill_outputs/{crop}_{date}.json`，包含：
- `geojson_ref` 用于 GIS 追溯
- `soil_test_available` 标记
- 软警告清单（validation_warnings）随记录保存

## Common Mistakes

| 错误 | 正确 |
|------|------|
| "第一次追肥"→ topdressings[1] | 数组从 0 开始，"第一次"→ topdressings[0] |
| "纯氮""氮肥"直接写入 fertilizer_name | "纯氮"是养分描述不是肥料名，追问具体品种（尿素/碳铵/硫铵） |
| "三个15"直接写入 fertilizer_name | 是复合肥 NPK 说法：`fertilizer_name="复合肥"`，`npk_ratio="15-15-15"` |
| 底肥放入 topdressings 数组 | 底肥走 `base_fertilizer_amount_jin_per_mu`，topdressings 仅放追肥 |
| 农户说"地挺肥的"不追问 | 顺势问土质/前茬（第2轮），有测土报告吗（第3轮） |
| 灌溉量"30方"填成数字 30（丢掉"方"单位） | 保留单位字符串传 `"30方"`，schema 的 parse_irrigation_amount 会自动折算为 45mm |

## 数据结构与阈值

- **字段定义、阈值、校验规则、作物生育期链**：见 [schema.py](schema.py)（`CropRecord`、`AMOUNT_THRESHOLDS`、`YIELD_RANGES`、`COST_RANGE` 等）
- **口语→字段映射、方言变体、单位量词**：见 [terminology_guide.md](terminology_guide.md)
- **子记录结构**：`FertilizationRecord`/`IrrigationRecord`/`ProtectionRecord` 定义见 schema.py；`topdressings` 仅放追肥，底肥走 `base_fertilizer_amount_jin_per_mu`
- **动态时间锁**：所有子记录日期必须落在 `[planting_date, harvest_date]` 区间内
