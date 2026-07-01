# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Purpose

将农户口语化农事描述通过 AI 多轮对话抽取为结构化数据，对齐《水稻小麦施肥及产量调查表》。核心场景：用户在 GIS 地图画地块 → 口述农事操作 → AI 自动关联地块并结构化录入。

## 仓库结构

当前工作树只保留两个有意义的文件，其余全部由平台 AI Agent 能力覆盖：

```
├── skill.md        ← AI Agent 执行说明书（流程 + 行为规范）
└── schema.py       ← Pydantic 校验模型（唯一需要维护的代码）
```

## schema.py 的 6 个模型

| 模型 | 职责 |
|---|---|
| `FieldBlock` | 地块引用 — `name`, `geojson_ref`, `feature_index`, `area_mu`, `center_lon`, `center_lat` |
| `FertilizationRecord` | 单次追肥 — `id` (UUID 稳定标识)、日期、肥料名、NPK 比例、亩用量、方式、生育期 |
| `IrrigationRecord` | 单次灌溉 — `id` (UUID 稳定标识)、日期、亩用量、方式、生育期 |
| `CropRecord` | 单一作物完整记录 — 含 `field_block: Optional[FieldBlock]` 关联地块，20+ 字段 |
| `FarmerSurveyRecord` | 顶层模型 — `wheat` + `rice` 两个可选 `CropRecord` |
| `LLMResponse` | AI 提取结果的结构化 schema — `extracted`, `corrections`, `erased`, `next_question` |

## 校验规则（硬编码在 schema.py 中）

- **用量越界**：尿素 5–50 斤/亩，复合肥 10–100 斤/亩，磷酸二铵 10–60 斤/亩（模糊匹配，"颗粒尿素"命中"尿素"阈值）
- **产量区间**：小麦 400–1200 斤/亩，水稻 800–1500 斤/亩
- **播量区间**：小麦 15–35 斤/亩，水稻 3–10 斤/亩
- **基本苗**：小麦 25–35 万株/亩，水稻 15–25 万株/亩
- **含水量**：小麦 10–16%，水稻 12–18%
- **生育期-作物互斥**：小麦不可用育秧期，水稻不可用返青期
- **严格时序链**：播种 ≤ 返青/育秧 ≤ 拔节/移栽 ≤ 开花 ≤ 灌浆 ≤ 成熟 ≤ 收获（普适，无地域限制）
- **生育期间隔**：播种→返青/育秧≥5d，返青/育秧→拔节/移栽≥5d，拔节/移栽→收获≥15d，开花→成熟≥10d，灌浆→成熟≥7d
- **冬小麦跨年自愈**：任何后续生育期（返青/拔节/…/收获）早于播种且同年 → 播种年份-1（不再仅依赖收获日期）
- **方言映射**：打底→底肥，二胺→磷酸二铵；非标单位（桶/袋/车）→ 追问换算

## skill.md 的 5 步流程

| 步骤 | 谁做 | 说明 |
|---|---|---|
| 0. 获取地块 | Agent + glob | 读取 `skill_inputs/*.geojson` → 建立地块名录（名称+面积+坐标）；无地块则提示用户 GIS 绘图 |
| 1. 字段提取 | **AI Agent 自己** | 解析农户口语，地块名自动映射到步骤 0 的名录，缺失字段主动追问 |
| 2. Pydantic 校验 | `schema.py` | 校验通过/失败 → AI 一次性报告所有问题 → 进入 Step 2.5 |
| 2.5. 可编辑表格 | `render_editable_table()` | 将 CropRecord 渲染为自包含 HTML 表格，每个字段格是 `<input>` 直连属性名。空字段 placeholder 显示 `DEFAULT_VALUES` 建议。网页端可直接编辑，对话端继续口语输入——同一份数据 |
| 3. 关联保存 | Agent + file_write | 写入 `skill_outputs/`，JSON 带 `geojson_ref` 可追溯到源地块 |

### 新增常量和函数

- `DEFAULT_VALUES` — 按作物类型的智能默认值（播量/基本苗/含水量），仅 3 个字段，均为农学上变幅小的值
- `render_editable_table(crop_record)` — 返回自包含 HTML 字符串（inline CSS + `<input data-field="...">` 元素），7 个分组，状态色标

## 地块耦合方式

用户 GIS 绘图 → GeoJSON 入会话 → 步骤 0 读取地块名录 → 农户说"东区" → 步骤 1 自动映射 `field_block.name = "南京试验田-东区"` → `area_mu` 自动从地块面积填充 → 步骤 3 保存时带 `geojson_ref`。

## 参考文件

- [结构化数据标准_参考.md](结构化数据标准_参考.md) — 调查表原文（字段定义）
- 七星农场慧耕耘大模型训练小麦水稻施肥及产量表.pdf — 原始 PDF 表单
