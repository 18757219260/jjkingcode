---
name: agri-structure-note
description: Use when the user provides colloquial Chinese farming operation descriptions for wheat or rice crops, including fertilizer, irrigation, pesticide, topdressing, basal fertilizer, yield, cost, growth stages, or field plots. Also trigger when the user inputs farming data that needs structured recording and validation.
---

# 农业结构化记录 (Agri Structure Note)

## Overview

将农户口语化的中文农业描述提取为结构化数据，用 [schema.py](schema.py) 校验，以 Markdown 表格展示结果并一次性追问缺失字段。核心原则：**一次性聚合所有错误和缺失字段，不挤牙膏式逐个追问。**

## When to Use

- 农户用口语描述小麦或水稻的农事操作（施肥、灌溉、打药、成本、产量等）
- 需要多轮对话逐步补全结构化记录
- 需要校验数据合理性并输出完整记录

**When NOT to use:**
- 非小麦/水稻作物（如玉米、大豆）— schema.py 不支持
- 输入已是完全结构化的 JSON 数据
- 仅闲聊式问答，无需结构化记录

## Core Flow

### Step 0 — 加载地块

读取 `skill_inputs/*.geojson` → 构建 FieldBlock 列表。无地块则提示用户先在 GIS 系统中绘制。

### Step 1 — 字段提取

从口语中提取字段，匹配地块、识别作物、填充数据。

**作物识别（关键决策）：**

| 农户描述 | crop_type |
|---------|-----------|
| 提到"越冬期"或"返青期" | `winter_wheat` |
| 小麦但无越冬/返青环节（如夏玉米茬口播种） | `spring_wheat` |
| 提到"育秧期"或"移栽/插秧" | `rice` |

> ⚠️ 听到"小麦"不要直接判为 winter_wheat，先确认有无越冬/返青。

**方言映射：** 打底→底肥, 二胺→磷酸二铵

**非标单位：** 遇到"桶/袋/车"等非标单位，追问"1桶大约多少斤？"再填入。

**缺失字段：** 一次性列出所有缺失字段追问，不要逐个挤牙膏。

**土壤与轮作：** 主动追问农户：① 这块地土质怎么样？（砂土/壤土/黏土）② 上一季种的什么？（前茬）③ 有没有测土配方施肥建议卡？（可提供有机质、NPK、pH 数值）。耕作方式（秸秆还田/深耕/旋耕等）如有提到也一并提取。

### Step 2 — Pydantic 校验

```bash
python -c "from schema import FarmerSurveyRecord; print(FarmerSurveyRecord.model_validate_json(open('tmp.json').read()))"
```

校验通过 → Step 3。校验失败 → 用 `collect_validation_errors()` 一次性聚合所有错误，翻译成中文追问修正。

### Step 3 — 输出结果

每轮输出**完整** Markdown 表格（含前面所有轮次已确认的数据）。未提取字段显示 `—` 或 `待补充`。底部用 `❓ 还需补充以下信息：` 一次性追问所有缺失字段。

**输出结构：** 标题行（作物类型、品种、面积）→ 基本信息表 → 生育期表 → 追肥/灌溉/植保记录表 → 成本表 → ❓ 追问区

### Step 4 — 保存

农户确认后写入 `skill_outputs/{crop}_{date}.json`，包含 `geojson_ref` 用于 GIS 追溯。

## Quick Reference

### 作物生育期链

| 冬小麦 | 春小麦 | 水稻 |
|--------|--------|------|
| 播种→出苗→分蘖→越冬→返青→拔节→孕穗→抽穗→开花→灌浆→成熟→收获 | 播种→出苗→分蘖→拔节→孕穗→抽穗→开花→灌浆→成熟→收获 | 播种→育秧→移栽→分蘖→拔节→孕穗→抽穗→开花→灌浆→成熟→收获 |

### 关键阈值 (schema.py 硬编码)

| 项目 | winter_wheat | spring_wheat | rice |
|------|-------------|--------------|------|
| 产量 (斤/亩) | 400–1200 | 300–1000 | 800–1500 |
| 播种量 (斤/亩) | 15–35 | 25–45 | 3–10 |
| 基本苗 (万株/亩) | 25–35 | 30–40 | 15–25 |
| 含水量 (%) | 10–16 | 10–16 | 12–18 |
| 各项成本 (元/亩) | 0–5000 | 0–5000 | 0–5000 |

**肥料用量阈值：** 尿素 5–50, 复合肥 10–100, 磷酸二铵 10–60, 其他 1–200 (斤/亩)

**土壤养分阈值：** 有机质 5–50 g/kg, 碱解氮 30–200 mg/kg, 有效磷 3–80 mg/kg, 速效钾 50–400 mg/kg, pH 4.5–9.0

**土壤质地选项：** 砂土 / 壤土 / 黏土 / 砂壤土 / 黏壤土

**前茬作物选项：** 小麦 / 水稻 / 玉米 / 大豆 / 油菜 / 休闲 / 马铃薯 / 甘薯 / 棉花 / 花生

**耕作方式选项：** 秸秆全量还田 / 深耕翻 / 深松 / 旋耕 / 免耕

### 子记录类型

- **追肥 (FertilizationRecord):** fertilizer_type (仅"追肥"), fertilizer_name, npk_ratio, amount_jin_per_mu, method (撒施/无人机/水肥一体), growth_stage。⚠️ 底肥走 `base_fertilizer_amount_jin_per_mu`，不要放入 topdressings 数组。
- **灌溉 (IrrigationRecord):** method (小白龙/软管灌溉/喷灌/微喷灌/滴灌/畦灌/河灌/地下水灌), amount_mm (灌水量mm, 1方/亩≈1.5mm), growth_stage
- **植保 (ProtectionRecord):** target, chemical_name, method (撒施/无人机/喷雾器), growth_stage

### 动态时间锁

所有 `topdressings[N].date`、`irrigations[N].date`、`protections[N].date` 必须落在 `[planting_date, harvest_date]` 区间内。

## Common Mistakes

| 错误 | 正确 |
|------|------|
| 校验失败逐条报错 | 一次性聚合所有错误后追问修正 |
| 接受"桶/袋/车"等非标单位 | 追问换算："1桶大约多少斤？" |
| 春小麦或水稻记录越冬期 | 越冬期仅适用于 winter_wheat |
| 小麦记录育秧期或移栽期 | 仅适用于 rice |
| 听到"小麦"直接用 winter_wheat | 先确认有无越冬/返青，无则 spring_wheat |
| "第一次追肥"→ topdressings[1] | 数组从 0 开始，"第一次"→ topdressings[0] |
| "纯氮""氮肥"直接写入 fertilizer_name | "纯氮"是养分描述不是肥料名，追问具体品种（尿素/碳铵/硫铵） |
| 底肥放入 topdressings 数组 | 底肥走 `base_fertilizer_amount_jin_per_mu`，topdressings 仅放追肥。追肥才用 FertilizationRecord |
| 农户说"地挺肥的"不追问 | 顺势追问："有测土配方施肥建议卡吗？知道有机质/碱解氮/有效磷/速效钾/pH 吗？" |
| 只输出新增字段 | 每轮输出完整数据（含前面轮次已确认的值） |
| 挤牙膏式逐个追问缺失字段 | 一次性列出所有缺失字段 |
| 灌溉量"30方"填成数字 30（丢掉"方"单位） | 保留单位字符串传 `"30方"`，schema 的 parse_irrigation_amount 会自动折算为 45mm |
| 不问土壤和前茬 | 主动追问：土质（砂/壤/黏）？上茬种的什么？有测土报告吗？ |

## Field Mapping

常用口语到 JSON 属性的映射（完整字段定义见 [schema.py](schema.py) 中的 `CropRecord`）：

| 农户常用表达 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 品种 | `variety` | 所有 |
| 播种/下种 | `planting_date` | 所有 |
| 播种量 | `seeding_rate_jin_per_mu` | 所有 |
| 基本苗 | `base_seedlings_wan_per_mu` | 所有 |
| 越冬期 | `overwintering_date` | 仅冬小麦 |
| 返青期 | `greening_date` | 仅冬小麦 |
| 育秧期 | `seedling_date` | 仅水稻 |
| 移栽/插秧 | `transplanting_date` | 仅水稻 |
| 底施/底肥/基肥用量 | `base_fertilizer_amount_jin_per_mu` | 所有 |
| 追肥第N次 | `topdressings[N-1]` | 所有 |
| 浇水/灌溉第N次 | `irrigations[N-1]` | 所有 |
| 打药/防虫/治病/除草第N次 | `protections[N-1]` | 所有 |
| 产量 | `yield_jin_per_mu` | 所有 |
| 含水量 | `moisture_content` | 所有 |
| 种子成本/种子花了 | `seed_cost_per_mu` | 所有 |
| 肥料成本/肥料花了 | `fertilizer_cost_per_mu` | 所有 |
| 农药支出/打药花了 | `pesticide_cost_per_mu` | 所有 |
| 灌溉支出/浇水花了 | `irrigation_cost_per_mu` | 所有 |
| 机器支出/机械花了 | `machinery_cost_per_mu` | 所有 |
| 土地租金/地租 | `land_rent_per_mu` | 所有 |
| 售卖价格/卖价 | `selling_price_per_mu` | 所有 |

**土壤与轮作字段：**

| 农户常用表达 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 土质/土壤/地 | `soil_texture` | 所有 |
| 有机质 | `soil_organic_matter` | 所有 |
| 测土/土测/碱解氮/速效氮 | `soil_available_n` | 所有 |
| 有效磷/速效磷 | `soil_available_p` | 所有 |
| 速效钾 | `soil_available_k` | 所有 |
| pH/酸碱度 | `soil_ph` | 所有 |
| 前茬/上茬/上一季种了 | `previous_crop` | 所有 |
| 秸秆还田/深耕/旋耕/深松/免耕 | `tillage_methods` | 所有 |
| 浇了多少水/灌水量/方 | `irrigations[N-1].amount_mm` | 所有 |

生育期字段（出苗期/分蘖期/拔节期/孕穗期/抽穗期/开花期/灌浆期/成熟期/收获日期）各作物通用，从口语中的对应表达提取即可。
