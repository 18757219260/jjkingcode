# 标准术语 → JSON 字段速查（Field Mapping）

> **用途**：标准农学术语与 schema.py 字段的对应关系。Phase 1 提取、Phase 2 追问时查本表。


## 1. 基础信息

| 标准术语 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 作物类型 | `crop_type` | 所有 | 枚举 `winter_wheat`/`spring_wheat`/`rice`；判定见 SKILL.md Phase 1 |
| 地块位置 | `field_location` | 所有 | 顶层字段 |
| 地块名称 | `field_block.name` | 所有 | 平台有则匹配，无则询问 |
| GIS 地块引用 | `field_block.geojson_ref` | 所有 | 平台数据；无平台地块填 null |
| 要素索引/中心经纬度 | `field_block.feature_index` / `center_lon` / `center_lat` | 所有 | 平台数据，自动填 |
| 面积 | `area_mu` | 所有 | 平台有 `field_block.area_mu` 则同步填 |
| 品种 | `variety` | 所有 | |

## 2. 生育期日期

| 标准术语 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 播种期 | `planting_date` | 所有 |
| 出苗期 | `emergence_date` | 所有 |
| 越冬期 | `overwintering_date` | 仅冬小麦 |
| 返青期 | `greening_date` | 仅冬小麦 |
| 分蘖期 | `tillering_date` | 所有 |
| 育秧期 | `seedling_date` | 仅水稻 |
| 移栽期 | `transplanting_date` | 仅水稻 |
| 拔节期 | `jointing_date` | 所有 |
| 孕穗期 | `booting_date` | 所有 |
| 抽穗期 | `heading_date` | 所有 |
| 开花期 | `flowering_date` | 所有 |
| 灌浆期 | `filling_date` | 所有 |
| 成熟期 | `maturity_stage` | 所有 |
| 收获日期 | `harvest_date` | 所有；仅收获后可得 |

## 3. 密度指标

| 标准术语 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 播种量 | `seeding_rate_jin_per_mu` | 所有 | 斤/亩 |
| 基本苗 | `base_seedlings_wan_per_mu` | 所有 | 万株/亩 |
| 穴数/每穴株数 | 换算为 `base_seedlings_wan_per_mu` | 水稻 | 穴数×每穴株数≈基本苗（万株/亩） |

## 4. 施肥

| 标准术语 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 底肥种类 | `base_fertilizer_name` | 所有 |
| 底肥用量 | `base_fertilizer_amount_jin_per_mu` | 所有 |
| 追肥记录（第N次） | `topdressings[N-1]` | 所有 |

**topdressings[]（FertilizationRecord）子字段：**

| 子字段 | 标准术语 | 说明 |
|--------|------|------|
| `date` | 日期 | 必须落在播种-收获区间 |
| `fertilizer_type` | 施肥类型 | 默认"追肥"；底肥自动合并进 `base_fertilizer_*` |
| `fertilizer_name` | 肥料名称 | 养分描述类说法（如"纯氮"）见 terminology_guide.md §2 |
| `npk_ratio` | NPK 配比 | 如 `"15-15-15"`（"三个15"说法见 terminology_guide.md §1） |
| `amount_jin_per_mu` | 亩用量 | 斤/亩；公斤自动×2 |
| `method` | 方式 | 枚举：撒施/无人机/水肥一体 |
| `growth_stage` | 生育期 | 按日期对应 |

## 5. 灌溉

| 标准术语 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 灌溉记录（第N次） | `irrigations[N-1]` | 所有 |

**irrigations[]（IrrigationRecord）子字段：**

| 子字段 | 标准术语 | 说明 |
|--------|------|------|
| `date` | 日期 | 必须落在播种-收获区间 |
| `amount_mm` | 灌水量 | 带"方/立方"单位自动×1.5 折算为 mm（1方/亩≈1.5mm） |
| `method` | 方式 | 枚举：小白龙/软管灌溉/喷灌/微喷灌/滴灌/畦灌/河灌/地下水灌 |
| `growth_stage` | 生育期 | 按日期对应 |

## 6. 植保

| 标准术语 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 植保记录（第N次） | `protections[N-1]` | 所有 |

**protections[]（ProtectionRecord）子字段：**

| 子字段 | 标准术语 | 说明 |
|--------|------|------|
| `date` | 日期 | 必须落在播种-收获区间 |
| `target` | 防治对象 | 如"纹枯病、卷叶螟" |
| `chemical_name` | 药剂名称 | |
| `amount_per_mu` | 亩用药量 | 自由文本（如"苯醚甲环唑15克+甲维盐20克"）；兑水量等细节进 `notes` |
| `method` | 方式 | 枚举：撒施/无人机/喷雾器 |
| `growth_stage` | 生育期 | 按日期对应 |

## 7. 土壤与轮作

| 标准术语 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 土壤质地 | `soil_texture` | 所有 | 枚举：砂土/壤土/黏土/砂壤土/黏壤土 |
| 是否测过土 | `soil_test_available` | 所有 | None=未问 / True=有数据 / False=没测过 |
| 有机质 | `soil_organic_matter` | 所有 | g/kg |
| 碱解氮 | `soil_available_n` | 所有 | mg/kg |
| 有效磷 | `soil_available_p` | 所有 | mg/kg |
| 速效钾 | `soil_available_k` | 所有 | mg/kg |
| 土壤 pH | `soil_ph` | 所有 | |
| 前茬作物 | `previous_crop` | 所有 | 枚举 |
| 耕作方式 | `tillage_methods` | 所有 | 数组，枚举 |

## 8. 收获与成本

| 标准术语 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 亩产量 | `yield_jin_per_mu` | 所有 | 斤/亩；仅收获后可得 |
| 含水量 | `moisture_content` | 所有 | %，收获时水分 |
| 种子成本 | `seed_cost_per_mu` | 所有 | 元/亩 |
| 肥料成本 | `fertilizer_cost_per_mu` | 所有 | 元/亩 |
| 农药成本 | `pesticide_cost_per_mu` | 所有 | 元/亩 |
| 灌溉成本 | `irrigation_cost_per_mu` | 所有 | 元/亩 |
| 机械成本 | `machinery_cost_per_mu` | 所有 | 元/亩 |
| 土地租金 | `land_rent_per_mu` | 所有 | 元/亩 |
| 售卖价格 | `selling_price_per_mu` | 所有 | 元/亩 |

## 9. 备注与内部字段

| 标准术语 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 自由文本备注 | `notes` | 所有 | 逐条存，不入硬/软校验 |
| 记录 ID | `id` | 所有 | uuid 自动生成 |
| 软警告清单 | `validation_warnings` | 所有 | 内部持久化 |

## 使用说明

1. 本表字段与 schema.py 一一对应；schema 变更时同步本表。
2. 农户口语先经 terminology_guide.md 标准化为本表左列术语，再定位字段；不确定直接问农户。
