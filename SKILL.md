---
name: agri-structure-note
description: Use when converting farmers' colloquial agricultural descriptions into structured survey data aligned with the Rice & Wheat Fertilization and Yield Survey Form (水稻小麦施肥及产量调查表). Triggered when user talks about crops, fertilizers, irrigation, field blocks, or provides spoken farming operation records.
---

# Agri Structure Note

将农户口语化农事描述通过 AI 多轮对话抽取为结构化数据。

## 4-Step Flow

### Step 0 — 获取地块名录

```
Glob skill_inputs/*.geojson → 解析 features → 建立名录
```

对每个 feature 提取 `name`, `area_mu`, `center_lon`, `center_lat`，构建 `FieldBlock` 名录。

**若无 GeoJSON 文件** → 告知用户："请先在 GIS 地图上绘制地块范围，导出 GeoJSON 放入 `skill_inputs/` 目录。"

### Step 1 — 字段提取（AI Agent）

解析农户口语输入，执行以下子任务：

1. **地块匹配** — 将农户提到的地块名（如"东区"）模糊匹配到 Step 0 名录，自动填入 `FieldBlock`（含 `name`, `area_mu`, `geojson_ref`）
2. **作物识别** — 判断是小麦还是水稻，创建对应 `CropRecord`
3. **字段填充** — 尽可能从口语中提取所有字段
4. **方言映射**：
   | 农户说 | 标准化为 |
   |--------|---------|
   | 打底 | 底肥 |
   | 二胺 | 磷酸二铵 |
   | 尿素 | 尿素 |
   | 小白龙 | 小白龙 |
5. **非标单位追问** — 遇到"桶/袋/车"等非标单位，追问："1桶大约多少斤？"

**缺失字段处理** — 主动列出缺失字段并在 `next_question` 中一次性追问，不要挤牙膏式逐个问。

### Step 2 — Pydantic 校验

```bash
python -c "from schema import FarmerSurveyRecord; print(FarmerSurveyRecord.model_validate_json(open('tmp.json').read()))"
```

校验通过 → 进入 Step 3。
校验失败 → **一次性报告所有错误**（利用 Pydantic `ValidationError` 聚合能力），追问修正。

**关键校验规则**（由 schema.py 硬编码）：
- 尿素 5-50 斤/亩，复合肥 10-100 斤/亩，磷酸二铵 10-60 斤/亩
- 小麦产量 400-1200 斤/亩，水稻 800-1500 斤/亩
- 小麦不可用育秧期，水稻不可用返青期
- 严格时序链条：播种 ≤ 返青/育秧 ≤ 拔节/移栽 ≤ 开花 ≤ 灌浆 ≤ 成熟 ≤ 收获（普适，无地域限制）
- 冬小麦跨年播种日期自动修正（10-11月播种 → 次年6月收获）

### Step 3 — 关联保存

```python
# 写入 skill_outputs/{farmer_name}_{crop_type}_{date}.json
# 包含 geojson_ref 可追溯到源地块
```

## Field Mapping

| 调查表字段 | CropRecord 属性 |
|---|---|
| 面积 | `area_mu` |
| 品种 | `variety` |
| 播种日期 | `planting_date` |
| 播种量 | `seeding_rate_jin_per_mu` |
| 基本苗 | `base_seedlings_wan_per_mu` |
| 底肥用量 | `base_fertilizer_amount_jin_per_mu` |
| 追肥 | `topdressings: List[FertilizationRecord]` |
| 灌溉 | `irrigations: List[IrrigationRecord]` |
| 收获日期 | `harvest_date` |
| 产量 | `yield_jin_per_mu` |
| 生育期 | `tillering_stage` … `maturity_stage` |
| 各项成本 | `seed_cost_per_mu` … `selling_price_per_mu` |

## I/O Convention

```
skill_inputs/   ← 地块 GeoJSON（GIS 绘图 → AI 会话传入）
skill_outputs/  ← 结构化 JSON（带 geojson_ref 可溯源）
```

## Common Mistakes

| 错误 | 纠正 |
|------|------|
| 逐个字段追问（挤牙膏） | 一次性列出所有缺失字段追问 |
| 校验失败只报告第一个错误 | 用 Pydantic `ValidationError` 一次性聚合所有错误 |
| 不读 GeoJSON 直接解析口语 | 必须先执行 Step 0 建立地块名录 |
| 接受非标单位不追问 | "桶/袋/车" → 追问换算 |
| 接受方言不映射 | 打底→底肥，二胺→磷酸二铵 |
| 保存不带 geojson_ref | 必须带 `geojson_ref` 才能追溯源地块 |
