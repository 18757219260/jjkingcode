# 标准术语 -> JSON 字段速查（Field Mapping）

> **用途**：标准农学术语与 schema.py 字段的对应关系。Phase 1 提取、Phase 2 追问时查本表。

---

## 1. 基础信息

| 标准术语 | JSON 属性 | 适用作物 | 说明 |
| :--- | :--- | :--- | :--- |
| 作物类型 | `crop_type` | 所有 | 枚举：`winter_wheat` / `spring_wheat` / `rice` |
| 地块位置 | `field_location` | 所有 | 顶层字段（口述地名或行政区） |
| 地块名称 | `field_block.name` | 所有 | 平台地块名称；无则直接记录口述名 |
| GIS 地块引用 | `field_block.geojson_ref` | 所有 | 平台 GeoJSON 引用路径；无则填 null |
| 要素索引 | `field_block.feature_index` | 所有 | 平台图层中的要素序号（默认 0） |
| 中心经纬度 | `field_block.center_lon` / `center_lat` | 所有 | 坐标数据（用于气象/土壤推断） |
| 地块面积 | `area_mu` | 所有 | 种植面积（亩） |
| 作物品种 | `variety` | 所有 | 种子品种名称 |

---

## 2. 生育期日期

| 标准术语 | JSON 属性 | 适用作物 | 备注 |
| :--- | :--- | :--- | :--- |
| 播种期 | `planting_date` | 所有 | 起始基准日期 |
| 出苗期 | `emergence_date` | 所有 | 苗齐/露头 |
| 越冬期 | `overwintering_date` | 仅冬小麦 | 入冬停长阶段 |
| 返青期 | `greening_date` | 仅冬小麦 | 春季回温转绿阶段 |
| 分蘖期 | `tillering_date` | 所有 | 分枝发棵阶段 |
| 育秧期 | `seedling_date` | 仅水稻 | 落谷育苗开始日期 |
| 移栽期 | `transplanting_date` | 仅水稻 | 插秧/抛秧日期 |
| 拔节期 | `jointing_date` | 所有 | 茎秆快速拔高 |
| 孕穗期 | `booting_date` | 所有 | 幼穗发育（大肚子/打苞） |
| 抽穗期 | `heading_date` | 所有 | 稻穗/麦穗抽出（破口/齐穗） |
| 开花期 | `flowering_date` | 所有 | 扬花散粉阶段 |
| 灌浆期 | `filling_date` | 所有 | 籽粒灌浆充实阶段 |
| 成熟期 | `maturity_stage` | 所有 | 生理完熟阶段 |
| 收获日期 | `harvest_date` | 所有 | 实际收割日期 |

---

## 3. 密度指标

| 标准术语 | JSON 属性 | 适用作物 | 换算与说明 |
| :--- | :--- | :--- | :--- |
| 播种量 | `seeding_rate_jin_per_mu` | 所有 | 单位：斤/亩 |
| 基本苗 | `base_seedlings_wan_per_mu` | 所有 | 单位：万株/亩 |
| 水稻每平米穴数 / 每穴苗数 | 换算为 `base_seedlings_wan_per_mu` | 水稻 | 公式：`每平米穴数 × 666.7 × 每穴株数 ÷ 10000 = 基本苗（万株/亩）`；常规机插默认 24 穴/㎡（约1.6万穴/亩） |

---

## 4. 施肥

| 标准术语 | JSON 属性 | 适用作物 | 规则 |
| :--- | :--- | :--- | :--- |
| 底肥种类 | `base_fertilizer_name` | 所有 | 复合肥、二铵、有机肥等 |
| 底肥用量 | `base_fertilizer_amount_jin_per_mu` | 所有 | 斤/亩（公斤自动 × 2） |
| 追肥记录（第N次） | `topdressings[N-1]` | 所有 | 数组从 0 开始计数 |

**`topdressings[]`（FertilizationRecord）子字段：**

| 子字段 | 标准术语 | 说明 |
| :--- | :--- | :--- |
| `date` | 施肥日期 | 必须落在播种到收获区间内 |
| `fertilizer_type` | 施肥类型 | 默认“追肥”（底肥自动归并入 `base_fertilizer_*`） |
| `fertilizer_name` | 肥料名称 | 具体商品名（尿素、氯化钾、复合肥等） |
| `npk_ratio` | NPK 配比 | 如 `"15-15-15"` |
| `amount_jin_per_mu` | 亩用量 | 斤/亩 |
| `method` | 施用方式 | 枚举：`撒施` / `无人机` / `水肥一体` |
| `growth_stage` | 对应生育期 | 按施肥日期自动关联生育期 |

---

## 5. 灌溉

| 标准术语 | JSON 属性 | 适用作物 |
| :--- | :--- | :--- |
| 灌溉记录（第N次） | `irrigations[N-1]` | 所有 |

**`irrigations[]`（IrrigationRecord）子字段：**

| 子字段 | 标准术语 | 说明 |
| :--- | :--- | :--- |
| `date` | 灌溉日期 | 必须落在播种到收获区间内 |
| `amount_mm` | 灌溉水量 | 单位 mm；口述“方/立方”自动 × 1.5 折算 |
| `method` | 灌溉方式 | 枚举：`小白龙` / `软管灌溉` / `喷灌` / `微喷灌` / `滴灌` / `畦灌` / `河灌` / `地下水灌` |
| `growth_stage` | 对应生育期 | 按灌溉日期自动关联生育期 |

---

## 6. 植保防治

| 标准术语 | JSON 属性 | 适用作物 |
| :--- | :--- | :--- |
| 植保记录（第N次） | `protections[N-1]` | 所有 |

**`protections[]`（ProtectionRecord）子字段：**

| 子字段 | 标准术语 | 说明 |
| :--- | :--- | :--- |
| `date` | 施药日期 | 必须落在播种到收获区间内 |
| `target` | 防治对象 | 病害、虫害或杂草（如“纹枯病、稻飞虱”） |
| `chemical_name` | 药剂名称 | 农药通用名或商品名（如“苯甲·嘧菌酯”） |
| `amount_per_mu` | 亩用药量 | 自由文本（如“20克/亩”或“一瓶打3亩”） |
| `method` | 施药方式 | 枚举：`喷雾器` / `无人机` / `撒施` |
| `growth_stage` | 对应生育期 | 按施药日期自动关联生育期 |

---

## 7. 土壤与耕作

| 标准术语 | JSON 属性 | 适用作物 | 取值与说明 |
| :--- | :--- | :--- | :--- |
| 土壤质地 | `soil_texture` | 所有 | 枚举：`砂土` / `壤土` / `黏土` / `砂壤土` / `黏壤土` |
| 是否测过土 | `soil_test_available` | 所有 | `None`=未问 / `True`=有测土报告 / `False`=没测过 |
| 有机质含量 | `soil_organic_matter` | 所有 | 单位：g/kg |
| 碱解氮 | `soil_available_n` | 所有 | 单位：mg/kg（实测值，不推断） |
| 有效磷 | `soil_available_p` | 所有 | 单位：mg/kg（实测值，不推断） |
| 速效钾 | `soil_available_k` | 所有 | 单位：mg/kg（实测值，不推断） |
| 土壤 pH | `soil_ph` | 所有 | 范围：0 ~ 14 |
| 土壤数据来源 | `soil_data_source` | 所有 | `farmer`=农户口述 / `soil_test`=实测 / `soilgrids`=系统区域推断 |
| 土壤容重 | `soil_bulk_density` | 所有 | 单位：g/cm³（区域推断参考） |
| 前茬作物 | `previous_crop` | 所有 | 枚举：小麦/水稻/玉米/大豆/油菜/休闲/甘薯等 |
| 耕作方式 | `tillage_methods` | 所有 | 数组，枚举：秸秆全量还田/深耕翻/深松/旋耕/免耕 |

---

## 8. 收获与成本效益

| 标准术语 | JSON 属性 | 适用作物 | 说明 |
| :--- | :--- | :--- | :--- |
| 实际亩产量 | `yield_jin_per_mu` | 所有 | 单位：斤/亩（仅收获后提供） |
| 收获含水量 | `moisture_content` | 所有 | 单位：%（收获时籽粒水分） |
| 种子成本 | `seed_cost_per_mu` | 所有 | 元/亩 |
| 肥料成本 | `fertilizer_cost_per_mu` | 所有 | 元/亩 |
| 农药成本 | `pesticide_cost_per_mu` | 所有 | 元/亩 |
| 灌溉成本 | `irrigation_cost_per_mu` | 所有 | 元/亩 |
| 机械作业成本 | `machinery_cost_per_mu` | 所有 | 元/亩（耕、种、防、收） |
| 土地租金 | `land_rent_per_mu` | 所有 | 元/亩 |
| 粮食售卖单价 | `selling_price_per_mu` | 所有 | 元/斤 或 元/亩收益 |

---

## 9. 备注与系统内部字段

| 标准术语 | JSON 属性 | 适用作物 | 说明 |
| :--- | :--- | :--- | :--- |
| 自由文本备注 | `notes` | 所有 | 记录晒田、苗情、天气事实等杂项，不参与数值校验 |
| 记录唯一 ID | `id` | 所有 | UUID 自动生成 |
| 软警告持久化 | `validation_warnings` | 所有 | 保存时记录被农户确认保留的异常提示 |
| 天气实况指针 | `weather_ref` | 所有 | 关联的天气档案相对路径（`skill_outputs/weather/...`） |

---

## 使用规范

1. **两步映射**：口语/方言先查 [terminology_guide.md](terminology_guide.md) 转化为本表左侧的**标准术语**，再由本表定位到对应的 **JSON 字段**。
2. **一致性保证**：本表字段与 [schema.py](schema.py) 保持严格的 1:1 映射。