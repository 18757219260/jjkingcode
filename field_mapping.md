# 口语 → JSON 字段速查（Field Mapping）

> **用途**：农户口语表达与 schema.py 字段的对应关系。Phase 1 提取、Phase 2 追问时查本表。


## 1. 基础信息

| 农户常用表达 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 作物类型/种的什么 | `crop_type` | 所有 | 枚举 `winter_wheat`/`spring_wheat`/`rice`；判定表见 SKILL.md Phase 1 |
| 地块位置/哪块地 | `field_location` | 所有 | 顶层字段 |
| 地块名称 | `field_block.name` | 所有 | 平台有则匹配，无则询问 |
| GIS 地块引用 | `field_block.geojson_ref` | 所有 | 平台数据；无平台地块填 null |
| 要素索引/中心经纬度 | `field_block.feature_index` / `center_lon` / `center_lat` | 所有 | 平台数据，自动填，不追问 |
| 面积/几亩地 | `area_mu` | 所有 | 平台有 `field_block.area_mu` 则同步填 |
| 品种/什么种 | `variety` | 所有 | |

## 2. 生育期日期

| 农户常用表达 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 播种/下种 | `planting_date` | 所有 |
| 出苗/出了/露头 | `emergence_date` | 所有 |
| 越冬/过冬/冬前 | `overwintering_date` | 仅冬小麦 |
| 返青/回青/绿了 | `greening_date` | 仅冬小麦 |
| 分蘖/发棵/发叉 | `tillering_date` | 所有 |
| 育秧/落谷/下秧 | `seedling_date` | 仅水稻 |
| 移栽/插秧/栽秧 | `transplanting_date` | 仅水稻 |
| 拔节/起身/窜杆 | `jointing_date` | 所有 |
| 孕穗/打包/鼓肚 | `booting_date` | 所有 |
| 抽穗/出穗/露穗 | `heading_date` | 所有 |
| 开花/扬花/见花 | `flowering_date` | 所有 |
| 灌浆/上粮/长粒 | `filling_date` | 所有 |
| 成熟/熟了/黄了 | `maturity_stage` | 所有 |
| 收获/收/割/机收 | `harvest_date` | 所有；仅收获后可得，未收获不追问 |

## 3. 密度指标

| 农户常用表达 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 播种量/一亩撒几斤种 | `seeding_rate_jin_per_mu` | 所有 | 斤/亩 |
| 基本苗 | `base_seedlings_wan_per_mu` | 所有 | 万株/亩 |
| 穴数、每穴株数 | 换算为 `base_seedlings_wan_per_mu` | 水稻 | 穴数×每穴株数≈基本苗（万株/亩） |

## 4. 施肥

| 农户常用表达 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 底肥种类/施的什么底肥 | `base_fertilizer_name` | 所有 |
| 底施/底肥/基肥用量 | `base_fertilizer_amount_jin_per_mu` | 所有 |
| 追肥第N次 | `topdressings[N-1]` | 所有 |

**topdressings[]（FertilizationRecord）子字段：**

| 子字段 | 口语 | 说明 |
|--------|------|------|
| `date` | 哪天施的 | 必须落在播种-收获区间 |
| `fertilizer_type` | 底肥/追肥 | 默认"追肥"；底肥会被自动合并进 `base_fertilizer_*`，不进此数组 |
| `fertilizer_name` | 肥料品种 | "纯氮"是养分描述不是肥料名，追问具体品种 |
| `npk_ratio` | 几个15 | "三个15" → `"15-15-15"` |
| `amount_jin_per_mu` | 斤/亩 | 公斤自动×2 |
| `method` | 撒施/无人机/水肥一体 | 枚举 |
| `growth_stage` | 拔节肥/孕穗肥 | 按日期对应生育期 |

## 5. 灌溉

| 农户常用表达 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 浇水/灌溉第N次 | `irrigations[N-1]` | 所有 |

**irrigations[]（IrrigationRecord）子字段：**

| 子字段 | 口语 | 说明 |
|--------|------|------|
| `date` | 哪天浇的 | 必须落在播种-收获区间 |
| `amount_mm` | 多少方/多少毫米 | "方"自动×1.5 折算为 mm（1方/亩≈1.5mm） |
| `method` | 小白龙/喷灌/滴灌/畦灌等 | 枚举 |
| `growth_stage` | 返青水/拔节水 | 按日期对应生育期 |

## 6. 植保

| 农户常用表达 | JSON 属性 | 适用作物 |
|-------------|----------|---------|
| 打药/防虫/治病/除草第N次 | `protections[N-1]` | 所有 |

**protections[]（ProtectionRecord）子字段：**

| 子字段 | 口语 | 说明 |
|--------|------|------|
| `date` | 哪天打的 | 必须落在播种-收获区间 |
| `target` | 防什么 | 防治对象（如"纹枯病、卷叶螟"） |
| `chemical_name` | 打的什么药 | 药剂名称 |
| `amount_per_mu` | 药量 | 自由文本（如"苯醚甲环唑15克+甲维盐20克"）；兑水量等细节进 `notes` |
| `method` | 撒施/无人机/喷雾器 | 枚举 |
| `growth_stage` | 孕穗期打的 | 按日期对应生育期 |

## 7. 土壤与轮作

| 农户常用表达 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 土质/土壤/地 | `soil_texture` | 所有 | 枚举：砂土/壤土/黏土/砂壤土/黏壤土 |
| 有测土报告吗？ | `soil_test_available` | 所有 | None=未问 / True=有数据 / False=没测过 |
| 有机质 | `soil_organic_matter` | 所有 | g/kg |
| 碱解氮/速效氮 | `soil_available_n` | 所有 | mg/kg |
| 有效磷/速效磷 | `soil_available_p` | 所有 | mg/kg |
| 速效钾 | `soil_available_k` | 所有 | mg/kg |
| pH/酸碱度 | `soil_ph` | 所有 | |
| 前茬/上茬/上一季种了 | `previous_crop` | 所有 | 枚举 |
| 秸秆还田/深耕/旋耕/深松/免耕 | `tillage_methods` | 所有 | 数组，枚举 |

## 8. 收获与成本

| 农户常用表达 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 产量 | `yield_jin_per_mu` | 所有 | 斤/亩；仅收获后可得 |
| 含水量 | `moisture_content` | 所有 | %，收获时水分 |
| 种子成本/种子花了 | `seed_cost_per_mu` | 所有 | 元/亩 |
| 肥料成本/肥料花了 | `fertilizer_cost_per_mu` | 所有 | 元/亩 |
| 农药支出/打药花了 | `pesticide_cost_per_mu` | 所有 | 元/亩 |
| 灌溉支出/浇水花了 | `irrigation_cost_per_mu` | 所有 | 元/亩 |
| 机器支出/机械花了 | `machinery_cost_per_mu` | 所有 | 元/亩 |
| 土地租金/地租 | `land_rent_per_mu` | 所有 | 元/亩 |
| 售卖价格/卖价 | `selling_price_per_mu` | 所有 | 元/亩 |

## 9. 备注与内部字段

| 农户常用表达 | JSON 属性 | 适用作物 | 说明 |
|-------------|----------|---------|------|
| 备注/注意事项/苗情等杂项 | `notes` | 所有 | 逐条存，不入硬/软校验 |
| 记录 id | `id` | 所有 | uuid 自动生成，不追问 |
| 软警告清单 | `validation_warnings` | 所有 | 内部持久化，不追问 |

## 使用说明

1. 本表字段与 schema.py 一一对应；schema 变更时同步本表。
2. 农户表述与字段的对应由上下文综合判断；不确定直接问农户，不要臆断。
