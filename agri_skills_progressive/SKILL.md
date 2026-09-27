---
name: agri-skills-progressive
description: Use when the user provides colloquial Chinese farming operation descriptions for wheat or rice crops (fertilizing, irrigation, pesticide, yield, cost, growth stages, field plots) that need structured recording and validation.
---

# 农业结构化记录 (Agri Structure Note)

## Overview

将农户口语化的中文农业描述提取为结构化数据，调用 [schema.py](schema.py) 校验，以 Markdown 表格展示结果并分轮追问缺失字段。

**核心原则：**
- **硬校验 vs 软警告分离** — 不可能的值（负值/时序颠倒/非法枚举）报硬错误必须修正；超出常规范围的值（高产田/大用量）给软警告，农户确认即可保留。
- **分轮追问，不挤牙膏也不一口气全问** — 必问信息第 1 轮问完，按话题分组第 2 轮逐组追问，选填项第 3 轮标注"可不答"。
- **方言靠理解，不靠硬编码** — 口语/方言查 [terminology_guide.md](terminology_guide.md) 标准化，字段查 [field_mapping.md](field_mapping.md) 定位，不确定直接问农户。

## When to Use

- 仅小麦（冬小麦/春小麦）和水稻 — 玉米、大豆等其他作物暂不支持
- 仅农户口语化的中文描述 — 完全结构化 JSON 输入时无需本 skill
- 仅需要结构化建档的场景 — 纯农技咨询闲聊不触发

## Core Flow

### Phase 0 — 加载上下文与坐标

1. **环境依赖**：`uv pip install -r requirements.txt`（降级：`.venv/bin/python` 或 `.venv\Scripts\python`）。
2. **坐标确定（全会话复用）**：
   - 优先从平台地块 `FieldBlock.center_lon/lat` 或前端上下文提取；
   - 否则通过地名解析：`python tools/geo_soil.py --name <地名>`（江浙沪皖地名走/tools/data/districts_local.json；其他地区在线解析；解析失败追问省市）。
3. **工具降级原则**：若工具调用失败（无坐标/网络超时），对应环节直接跳过（不推断/不补卷/不校验），**绝不编造数据**。

### Phase 1 — 首次提取与初表输出

从农户第一句话提取所有可确定字段，并输出**完整 Markdown 表格**（已提取 + 待补充）。

**提取要点：**
- **术语与单位**：口语/方言与非标单位查 [terminology_guide.md](terminology_guide.md) 标准化；杂项（晒田/苗情）原样记入 `notes`。
- **字段与折算**：查 [field_mapping.md](field_mapping.md) 定位字段与密度折算；完整日期送入 [schema.py](schema.py) 清洗。只有月份或“上旬/中旬/下旬”时继续追问，无法确认则保留在 `notes`，不得转换成某个具体日期。
- **品种查重与建档**：提取到品种名 -> `python tools/variety.py --name <品种>`。命中则档案特性记入 `notes`，生育期天数用于 Phase 3 校验；未命中保留原名。
- **作物识别**：
  - 提到"越冬/返青" -> `winter_wheat`
  - 小麦但无越冬/返青 -> `spring_wheat`
  - 提到"育秧/插秧/落谷" -> `rice`

### Phase 2 — 分层追问（最多 5 题/轮）

#### 第 1 轮（基本信息必问）：
- 作物类型（若未确定）、地块（名称/面积）、品种、播种日期。

#### 第 2 轮（田管操作分组追问）：
> 农户明确表示"没施肥/没浇水/没打药"时，对应数组填空列表 `[]`，不可填 `"无"` 或跳过。

| 分组 | 追问内容 |
| :--- | :--- |
| **播种密度** | 播种量；小麦：基本苗；水稻：育秧/移栽日期、每平米穴数与每穴株数 |
| **肥料投入** | 底肥种类+用量、追肥各次日期/品种/用量/方式 |
| **灌溉管理** | 各次灌溉日期/方式/水量（"方"自动折算为 mm） |
| **植保防治** | 各次打药日期/防治对象/药剂名称/施药方式 |
| **土壤与耕作** | 土质、前茬作物、耕作方式；顺带确认"有没有测过土？" |

**土壤推断规则（`geo_soil.py`，只填空缺、永不覆盖农户数据）：**
1. **农户已测土** -> 跳过推断，实测数值留到第 3 轮录入，`soil_data_source=soil_test`。
2. **农户未测土**：
   - 农户口述了土质 -> 质地以口述为准；若有坐标，静默调用 `python tools/geo_soil.py --lon .. --lat ..` 补充有机质/pH/容重，`soil_data_source=farmer`。
   - 农户不知道土质 -> 若有坐标则全字段推断（质地/有机质/pH/容重），`soil_data_source=soilgrids`，`soil_test_available=False`，`notes` 标注"系统推断参考值"；无坐标则全留空。
   - 碱解氮/有效磷/速效钾**一律不推断**。
3. **农事天气事实旁证（可选）**：关键打药/灌溉日可调用 `python tools/weather.py day --lon .. --lat .. --date <日期>`，将当天实况写入该记录备注。

#### 第 3 轮（选填项，标注"不知道可不答"）：
- **测土数据**：仅第 2 轮确认"测过土"时问（有机质/NPK/pH 报告数值）。
- **详细生育期**：出苗/分蘖/拔节/孕穗/抽穗/开花/灌浆等具体日期。
- **成本与收益**：种子/肥料/农药/灌溉/机械/地租每亩成本、售卖价格。
- **产出数据**：收获日期、含水量、实际亩产量（仅作物已收获/快收获时问）。

### Phase 3 — 校验与确认

1. **硬校验**：将当前 JSON 写入 `tmp.json`，运行硬拦截：
   ```bash
   python -c "from schema import FarmerSurveyRecord; FarmerSurveyRecord.model_validate_json(open('tmp.json', encoding='utf-8').read())"
   ```
   - 失败 -> 调用 `collect_validation_errors()` 转化为清晰中文，向农户追问修正。
2. **软校验（业务合理性）**：
   ```python
   from schema import FarmerSurveyRecord, soft_validate
   record = FarmerSurveyRecord.model_validate_json(open('tmp.json', encoding='utf-8').read())
   warnings = soft_validate(record.rice or record.winter_wheat or record.spring_wheat)
   ```
   - 展示"⚠️ 建议确认"区（如产量偏高、大用量、土壤推断值提示等）。
   - **品种生育期旁证**：若已查得品种档案，播种到收获天数与品种标准生育期偏差 >15% 时，追加一条 `advisory` 软警告请农户核实。
3. **最终确认**："以上信息确认无误吗？确认后保存。"

### Phase 4 — 保存与归档

农户确认后写入正式文件：
- **调查记录**：`skill_outputs/{crop}_{地块}_{date}.json`（若无地块名则为 `skill_outputs/{crop}_{date}.json`；同名覆盖更新）。
- **天气实况档案**（有坐标且有播种日时执行，无播种日跳过全周期建档）：
  - 生长期记录 -> `python tools/weather.py update --ref skill_outputs/weather/{crop}_{地块或default}_{播种日}.json --lon .. --lat .. --from <播种日>`
  - 收获终期记录 -> 追加 `finalize --to <收获日>` 封卷。
- **收尾清理**：删除 `tmp.json`。

## Common Mistakes

| 错误操作 | 正确规范 |
| :--- | :--- |
| 生硬追问农户"每亩基本苗多少万株" | 换用农户常用语言"每平米大概多少穴、一穴几苗"或"一亩用了多少盘秧/几斤种"提问，系统自动折算 |
| "第一次追肥"填入 `topdressings[1]` | 数组下标从 0 开始，"第一次" -> `topdressings[0]` |
| 养分描述（"纯氮/氮肥"）直接作肥料名 | 追问具体品种（尿素/碳铵等），见 [terminology_guide.md](terminology_guide.md) |
| 底肥混入 `topdressings` 追肥数组 | 底肥记录自动合并并入 `base_fertilizer_*` 字段 |
| 灌溉量"30方"丢失单位填为 30 | 保留"方"单位，系统自动按 1方 ≈ 1.5mm 折算 |
| 系统推断值覆盖农户真实口述/测土 | 农户口述与实测绝对优先，推断仅填补空缺 |
| 天气档案中写入未来天气预报 | 档案只收录 `observed` 实况数据，不存预报 |