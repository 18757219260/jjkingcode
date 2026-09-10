# 农事口语结构化标准字段映射表 (Field Mapping Guide)

本文档定义农业口语一次性提取的**标准字段名**、**JSON 结构归属**与**数据类型规范**。所有从口语中提取的数据必须严格映射至本表对应的 JSON 属性。

---

## 1. 基本信息 (`basic_info`)

| 标准术语 | JSON 属性 | 数据类型 | 说明与规范 |
| :--- | :--- | :--- | :--- |
| 管理分区/田块 | `management_zone` | str | 口述田块名（如 `"圩田二号"`、`"高产示范方"`），未提及缺省为 `"default_zone"` |
| 作物品种 | `variety_name` | str | 品种名称（如 `"南粳9108"`、`"扬麦23"`、`"济麦22"`） |
| 作物大类 | `crop_type` | str | 枚举：`rice` (水稻) / `winter_wheat` (冬小麦) / `spring_wheat` (春小麦) |
| 地块位置 | `field_location` | str | 口述行政区划或地块位置（如 `"江苏盐城亭湖区"`） |
| 种植面积 | `area_mu` | float | 面积（亩） |
| 生产年份 | `crop_year` | int | 生产年份（如 2026） |

---

## 2. 耕作与整地信息 (`tillage_info`)

| 标准术语 | JSON 属性 | 数据类型 | 说明与单位折算 |
| :--- | :--- | :--- | :--- |
| 前茬作物 | `previous_crop` | str | 枚举：小麦 / 油菜 / 水稻 / 玉米 / 大豆 / 休闲等 |
| 秸秆处理 | `straw_management` | str | 全量还田 / 旋耕还田 / 离田 / 粉碎还田等 |
| 泡田日期 | `field_soaking_date` | str | 泡田/浸田开始日期 (YYYY-MM-DD) |
| 耕地日期 | `tillage_date` | str | 机械下地耕翻日期 (YYYY-MM-DD) |
| 耕地方式 | `tillage_method` | str | 旋耕 / 犁耕 / 深耕翻 / 免耕 |
| 耕地深度 | `tillage_depth_cm` | float | 厘米(cm)，“20公分” -> 20.0，寸自动折算 |
| 打浆日期 | `puddling_date` | str | 打浆整平日期 (YYYY-MM-DD) |
| 平地日期 | `land_leveling_date` | str | 田面精平日期 (YYYY-MM-DD) |
| 平地方式 | `land_leveling_method` | str | 耙平 / 整平 / 激光平地 / 人工拉板 |
| 耕作工序列表 | `tillage_methods` | List[str] | 综合工序记录 |

---

## 3. 播种与移栽信息 (`sowing_info`)

| 标准术语 | JSON 属性 | 数据类型 | 说明与单位折算 |
| :--- | :--- | :--- | :--- |
| 种植方式 | `planting_method` | str | 旱直播 / 水直播 / 机插秧 / 人工移栽 / 抛秧 |
| 播种日期 | `sowing_date` | str | 落谷/播种日期 (YYYY-MM-DD) |
| 播种量 | `seed_rate_kg_per_mu` | float | **千克/亩**（1斤 = 0.5kg，30斤 -> 15.0） |
| 播种深度 | `sowing_depth_cm` | float | 厘米(cm) |
| 育秧日期 | `seedling_date` | str | 育秧落谷日期 (YYYY-MM-DD，水稻适用) |
| 移栽日期 | `transplanting_date` | str | 插秧/抛秧日期 (YYYY-MM-DD，水稻适用) |
| 行距 | `row_spacing_cm` | float | 厘米(cm) |
| 株距 | `plant_spacing_cm` | float | 厘米(cm) |
| 每穴株数 | `plants_per_hill` | int | 个/穴 (整数) |
| 基本苗 | `base_seedlings_wan_per_mu` | float | 万株/亩（可由行株距与穴数折算） |

---

## 4. 施肥管理 (`fertilization_records`, 动态列表)

列表项对象 `FertilizationItem`：

| 子字段 | 标准术语 | 数据类型 | 说明与单位折算 |
| :--- | :--- | :--- | :--- |
| `period` | 施肥类型 | str | 底肥 / 追肥 |
| `fertilizer_type` | 肥料类型 | str | 尿素 / 15-15-15复合肥 / 磷酸二铵 / 有机肥 / 氯化钾 / 叶面肥等 |
| `amount_kg_per_mu`| 亩施肥量 | float | 千克/亩（50斤复合肥 -> 25.0 kg/亩） |
| `application_method` | 施肥方式 | str | 撒施 / 无人机飞施 / 水肥一体 / 开沟条施 |
| `date` | 施肥日期 | str | 可选公历日期 (YYYY-MM-DD) |

---

## 5. 灌溉与排水管理 (`irrigation_records`, 动态列表)

列表项对象 `IrrigationItem`（包含灌水、排水与晒田）：

| 子字段 | 标准术语 | 数据类型 | 说明与单位折算 |
| :--- | :--- | :--- | :--- |
| `operation_type` | 灌排类型 | str | 枚举：`灌水` / `排水` / `晒田` / `烤田` / `跑马水` |
| `date` | 操作日期 | str | 公历日期 (YYYY-MM-DD) |
| `water_depth` | 灌水深度/水层 | str | 如 `"3-5cm浅水层"`、`"护苗活棵水"` |
| `drainage_depth` | 排水深度/状态 | str | 如 `"排干晒田"`、`"烤田开微裂"` |
| `amount_mm` | 灌溉水量 | float | 毫米(mm)；口述“方/立方”自动 $\times 1.5$ 折算 |
| `method` | 灌水方式 | str | 小白龙 / 软管 / 喷灌 / 滴灌 / 畦灌 / 漫灌 / 地下水灌 |
| `growth_stage` | 对应生育期 | str | 对应农艺阶段 |

---

## 6. 植保防治 (`plant_protection_records`, 动态列表)

列表项对象 `PlantProtectionItem`：

| 子字段 | 标准术语 | 数据类型 | 说明与单位折算 |
| :--- | :--- | :--- | :--- |
| `date` | 喷药日期 | str | 公历日期 (YYYY-MM-DD) |
| `target` | 防治对象 | str | 封闭除草 / 草害 / 二化螟 / 稻飞虱 / 纹枯病 / 稻瘟病 / 赤霉病 |
| `pesticide_name` | 药剂名称 | str | 丙草胺 / 吡虫啉 / 苯醚甲环唑 / 氯虫苯甲酰胺 / 戊唑醇 |
| `dosage` | 用量原始描述 | str | 如 `"50克/亩"`、`"100ml/亩"`、`"1.5两/亩"` |
| `dosage_kg_per_mu`| 折算用量 | float | 千克/亩（50克 -> 0.05 kg/亩） |
| `application_method` | 施药方式 | str | 无人机飞防 / 人工喷雾器 / 自走式喷杆机 |
| `growth_stage` | 对应生育期 | str | 对应农艺阶段 |

---

## 7. 巡田与生育期 (`scouting_and_phenology`)

### 7.1 巡田见闻列表 (`scouting_records`，动态列表)
| 子字段 | 标准术语 | 说明 |
| :--- | :--- | :--- |
| `date` | 巡田日期 | YYYY-MM-DD |
| `growth_stage_or_leaf_age`| 叶龄或生育期 | 如 `"4叶1心"`、`"分蘖盛期"`、`"拔节期"`、`"齐穗"` |
| `observation_notes` | 巡田见闻记录 | 田间长势、苗情苗色、病虫害初现记录 |

### 7.2 关键生理生育期独立标记（用于生理积温校验）
`emergence_date` (出苗期), `overwintering_date` (越冬期), `greening_date` (返青期), `tillering_date` (分蘖期), `jointing_date` (拔节期), `booting_date` (孕穗期), `heading_date` (抽穗期), `flowering_date` (开花期), `filling_date` (灌浆期), `maturity_stage` (成熟期)。

---

## 8. 收获信息 (`harvest_info`)

| 标准术语 | JSON 属性 | 数据类型 | 说明与单位折算 |
| :--- | :--- | :--- | :--- |
| 收获日期 | `harvest_date` | str | 实际收割日期 (YYYY-MM-DD) |
| 实际亩产量 | `yield_kg_per_mu` | float | **千克/亩**（1300斤 -> 650.0 kg/亩） |
| 收获含水量 | `moisture_content_pct` | float | 百分比 %（“20个水” -> 20.0%） |

---

## 9. 扩展模块：土壤与测土养分 (`soil_and_nutrients`, 配置项 `enable_soil` 开启)

| 标准术语 | JSON 属性 | 数据类型 | 取值与说明 |
| :--- | :--- | :--- | :--- |
| 土壤质地 | `soil_texture` | str | 枚举：`砂土` / `壤土` / `黏土` / `砂壤土` / `黏壤土` |
| 是否测过土 | `soil_test_available` | bool | `True`=有化验单 / `False`=没测过 |
| 有机质含量 | `soil_organic_matter` | float | 单位：g/kg |
| 碱解氮 | `soil_available_n` | float | 单位：mg/kg |
| 有效磷 | `soil_available_p` | float | 单位：mg/kg |
| 速效钾 | `soil_available_k` | float | 单位：mg/kg |
| 土壤 pH | `soil_ph` | float | 范围：0 ~ 14 |
| 土壤容重 | `soil_bulk_density` | float | 单位：g/cm³ |
| 土壤数据源 | `soil_data_source` | str | `farmer` (口述) / `soil_test` (实测) / `soilgrids` (系统推断) |

---

## 10. 扩展模块：成本与经济效益 (`cost_and_economics`, 配置项 `enable_costs` 开启)

| 标准术语 | JSON 属性 | 数据类型 | 说明 |
| :--- | :--- | :--- | :--- |
| 种子成本 | `seed_cost_per_mu` | float | 元/亩 |
| 肥料成本 | `fertilizer_cost_per_mu` | float | 元/亩 |
| 农药成本 | `pesticide_cost_per_mu` | float | 元/亩 |
| 灌溉成本 | `irrigation_cost_per_mu` | float | 元/亩 |
| 机械作业成本 | `machinery_cost_per_mu` | float | 元/亩 (耕/种/防/收) |
| 土地租金 | `land_rent_per_mu` | float | 元/亩 |
| 粮食售卖价格/收益 | `selling_price_per_mu` | float | 元/亩 |

---

## 11. 杂项与系统上下文 (`miscellaneous_and_context`)

| 标准术语 | JSON 属性 | 说明 |
| :--- | :--- | :--- |
| GIS 地块引用 | `gis_info` (`FieldBlock`) | 包含 `geojson_ref`, `feature_index`, `center_lon`, `center_lat` (配置项 `enable_gis` 开启) |
| 气象档案关联 | `weather_ref` | 历史气象实况 JSON 路径 (配置项 `enable_weather` 开启) |
| 自由文本见闻列表 | `notes` | 字符串数组 (`List[str]`)，记录零散见闻、特殊农事事实（按轮次追加去重） |
| 软校验警示列表 | `validation_warnings` | 数组 (`List[Dict]`)，系统农艺超限提示 |
| 原始口述记录列表 | `raw_input` | 字符串数组 (`List[str]`)，农户多次口述原话备份（按轮次追加） |
