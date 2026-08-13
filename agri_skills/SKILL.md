---
name: agri-structure-note
description: Use when the user provides colloquial Chinese farming operation descriptions for wheat or rice crops (fertilizing, irrigation, pesticide, yield, cost, growth stages, field plots) that need structured recording and validation.
---

# 农业结构化记录 (Agri Structure Note)

## Overview

将农户口语化的中文农业描述提取为结构化数据，用 [schema.py](schema.py) 校验，以 Markdown 表格展示结果并分轮追问缺失字段。

**核心原则：**
- **硬校验 vs 软警告分离** — 不可能的值（负值/时序颠倒/非法枚举）报硬错误必须修正；超出常规范围的值（高产田/大用量）给软警告，农户确认即可保留。
- **分轮追问，不挤牙膏也不一口气全问** — 必问信息第 1 轮问完，按话题分组第 2 轮逐组追问，选填项第 3 轮标注"可不答"。
- **方言靠理解，不靠硬编码** — 两步走：口语/方言先查 [terminology_guide.md](terminology_guide.md) 标准化为标准术语，再查 [field_mapping.md](field_mapping.md) 定位字段，不确定直接问农户。

## When to Use

- 仅小麦（冬小麦/春小麦）和水稻 — 玉米、大豆等其他作物 schema.py 不支持
- 仅农户口语化的中文描述 — 输入已是完全结构化 JSON 时无需本 skill
- 仅需要结构化记录的场景 — 闲聊式问答不触发

## Core Flow

### Phase 0 — 加载上下文

依赖安装（一次性）：`uv pip install -r requirements.txt`（pydantic、zhdate）；无 venv 时先 `uv venv`

平台可能会提供地块信息（对应 schema.py 的 FieldBlock 数组），有则用于匹配；无平台地块的兜底见第 1 轮。

完成标准：依赖已安装、地块来源已确定。

### Phase 1 — 首次提取

从农户第一句话提取所有能确定的字段，然后输出**完整 Markdown 表格**（已提取 + 待补充）。

**提取要点：**
- 口语→字段两步走：口语/方言词先查 [terminology_guide.md](terminology_guide.md) 标准化，再用标准术语查 [field_mapping.md](field_mapping.md) 定位字段
- 非标单位：首次遇到"桶/袋/车"追问换算，记住换算值后本会话不再重复问
- 农历日期：带"农历/阴历/初X/廿X/正月/腊月"强信号 → 判农历，schema.py 自动换公历；纯数字日期先追问公农历，腊月/正月跨年加问年份；表格按"公历 (农历)"展示。
- 相对日期："今天/昨天/前天" → 按系统当前日期换算；无年份日期默认当前年（越冬期等秋冬季日期按生育期常识回退一年）。
- 自由备注：农户口语里结构化覆盖不到的杂项（晒田/苗情/注意点等），原样逐条收进 `notes`，不强行结构化
- 作物识别（关键决策）：

| 农户描述 | crop_type |
|---------|-----------|
| 提到"越冬期"或"返青期" | `winter_wheat` |
| 小麦但无越冬/返青环节 | `spring_wheat` |
| 提到"育秧期"或"移栽/插秧" | `rice` |

> ⚠️ 听到"小麦"不要直接判为 winter_wheat，先确认有无越冬/返青。

### Phase 2 — 分层追问

**第 1 轮（必问，一次性问完，最多 5 项）：**

| 字段 | 说明 |
|------|------|
| 作物类型 | 若尚未确定 |
| 地块 | 匹配平台 FieldBlock；无平台地块时直接询问名称和面积（geojson_ref 填 null） |
| 品种 | |
| 面积 | |
| 播种日期 | |

**第 2 轮（按话题分组，一组一轮）：**

根据农户已提到的内容，逐组追问。没说到的组可以跳过。

| 分组 | 追问内容 | 是否必问 |
|------|---------|---------|
| 播种密度 | 播种量、基本苗；水稻：育秧/移栽日期、穴数、每穴株数（穴数×株数≈基本苗） | 每个农户都能答，必问 |
| 肥料 | 底肥种类+用量、追肥每次日期/品种/用量/方式 | 农户提过施肥则追问 |
| 灌溉 | 每次日期/方式/水量 | 农户提过浇水则追问 |
| 植保 | 每次日期/防治对象/药剂/方式 | 农户提过打药则追问 |
| 土壤基础 | 土质（砂土/壤土/黏土）、前茬作物、耕作方式 | 每个农户都能答，必问 |


**第 3 轮（选填，明确标注"不知道可以不答"）：**

| 选填项 | 说明 |
|--------|------|
| 测土数据 | 有机质/NPK/pH。先问"有没有测土配方施肥建议卡？"；农户说"没测过"→ `soil_test_available=False`，跳过全部土壤养分字段，不再问 |
| 详细生育期日期 | 出苗/分蘖/拔节/孕穗/抽穗等具体日期，农户大概记得就问，记不得跳过（水稻育秧/移栽已在第 2 轮） |
| 成本明细 | 种子/肥料/农药/灌溉/机械/地租，逐项 |
| 售卖价格 | |
| 含水量 | 收获时水分 |
| 收获日期 | 仅作物已收获/快收获时问；未收获则跳过不追问，不阻塞流程 |
| 产量 | 仅作物已收获/快收获时问；未收获可先留空，后续收获后再补 |


**追问规则：**
- 已回答过的不重问
- 农户说"就这些"/"差不多了" → 停止追问，进入 Phase 3
- 农户说"不知道"/"没测过"/"不记得" → 标记跳过，不纠缠
- 每轮最多 5 个问题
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

农户确认后写入 `skill_outputs/{crop}_{date}.json`，确认包含：
- `geojson_ref` 用于 GIS 追溯
- `soil_test_available` 标记
- `validation_warnings` 软警告清单随记录保存

## Common Mistakes

| 错误 | 正确 |
|------|------|
| "第一次追肥"→ topdressings[1] | 数组从 0 开始，"第一次"→ topdressings[0] |
| "纯氮""氮肥"直接写入 fertilizer_name | 养分描述不是肥料名：见 [terminology_guide.md](terminology_guide.md) §2，追问具体品种 |
| "三个15"直接写入 fertilizer_name | NPK 说法：见 [terminology_guide.md](terminology_guide.md) §1；字段填法见 [field_mapping.md](field_mapping.md) §4 |
| 底肥放入 topdressings 数组 | 见 [field_mapping.md](field_mapping.md) §4 子字段：底肥自动合并进 `base_fertilizer_*` |
| 农户说"地挺肥的"不追问 | 顺势问土质/前茬（第2轮），有测土报告吗（第3轮） |
| 灌溉量"30方"填成数字 30（丢掉"方"单位） | 见 [field_mapping.md](field_mapping.md) §5 子字段：保留"方"单位自动折算为 mm |

## 数据结构与阈值

- **字段定义、阈值、校验规则、作物生育期链**：见 [schema.py](schema.py)（`CropRecord`、`AMOUNT_THRESHOLDS`、`YIELD_RANGES`、`COST_RANGE` 等）
- **标准术语→字段**：见 [field_mapping.md](field_mapping.md)（与 schema.py 字段一一对应）
- **口语/方言→标准术语、单位量词**：见 [terminology_guide.md](terminology_guide.md)
- **子记录结构**：`FertilizationRecord`/`IrrigationRecord`/`ProtectionRecord` 定义见 schema.py；字段填法见 field_mapping.md §4-6 子字段表
- **动态时间锁**：所有子记录日期必须落在 `[planting_date, harvest_date]` 区间内
