# 结构规范、口语映射与追问策略

`schema.py` 为类型与约束的代码依据。记录按归属是否明晰存入地块作季档案（`assigned`）或待归属记录（`assignment_state="unassigned"`），缺省选填项不阻塞保存。

- **标记**：`【必】` 正式归档必需（可沿用上下文）；`【选】` 仅用户明确提及时记录，否则省略或 `null`；`【条必】` 创建该事件必填字段；`【自】` 系统内部管理；`【算】` `calculated` 只读计算视图。

## 1. 核心档案结构 (`AgriRecord`) 与公用子结构

```text
AgriRecord
├─ basic_info: plot_id【自】, plot_name【必】, field_location【选】, area_mu【选，亩】
├─ season_info: season_id【自】, season_label【选】, crop_type(rice/wheat)【必】, wheat_type(winter/spring)【选】, crop_year【选，收获年】, season_role【选】, cropping_system【选】, variety_name【选】, parent_season_id【选】
├─ tillage_info【选】: previous_crop, straw_management, straw_quantity(M), operations[]{EventCommon + operation【条必】, method, depth_cm}
├─ sowing_info【选】: planting_method, nursery_method, nursery_sowing_date, field_sowing_date, transplanting_date, seed_quantity(M), seed_quantity_scope(nursery/main_field/unknown), sowing_depth_cm, transplanting_depth_cm, row_spacing_cm, plant_spacing_cm, hills_per_sqm, plants_per_hill, base_seedlings_wan_per_mu
├─ fertilization_records[]【选】: EventCommon + period, fertilizer_name, quantity(M), application_method, npk_ratio(N-P₂O₅-K₂O百分数, 合计≤100)
├─ water_management【选】: irrigation_mode, management_notes, records[]{EventCommon + operation【条必】, method, water_depth_description, water_layer_after_cm, water_quantity(M), duration_days}
├─ plant_protection_records[]【选】: EventCommon + purpose, target, pesticide_name, dosage(M), application_method, spray_water_quantity(M)
├─ scouting_records[]【选】: EventCommon + leaf_age, observation, issue_type
├─ phenology_records[]【选】: EventCommon + stage
├─ harvest_records[]【选】: EventCommon + harvest_method, quantity(M), harvested_area_mu, moisture_content_pct
├─ economics_info【选】: cost_records[]{EventCommon + category, amount(M), related_event_id}, sales_records[]{EventCommon + quantity(M), unit_price(M), reported_revenue(M)}
├─ extensions【选】: soil_info(texture, soil_test_available, organic_matter_g_per_kg, available_n_mg_per_kg, available_p_mg_per_kg, available_k_mg_per_kg, ph, bulk_density_g_per_cm3, data_source), gis_ref, weather_ref
├─ notes[]【选】: 无法归类的有效事实
└─ metadata【自】: record_id, schema_version, user_id, created_at, updated_at, version, assignment_state, completeness, field_meta, sources[]
```

- **`EventCommon`**：`event_id`【自】、`date`（`YYYY-MM-DD`）、`date_raw`（时间原述）、`end_date`、`growth_stage`、`notes`、`source_ids[]`【自】。
  - 建植日期原述存入对应路径的 `field_meta.raw`（如 `field_meta["sowing_info.nursery_sowing_date"].raw`）；作业事件时间原述存入 `date_raw`。
- **`Measurement (M)`**：`raw`、`value`、`unit`、`basis`（`per_mu` 每亩 / `total` 总量 / `unknown` 未知）。

## 2. 口语映射与术语归一

| 口语/场景 | 目标字段与规则 |
|---|---|
| 田块名 / 行政位置 / 面积 | `basic_info.plot_name` / `field_location` / `area_mu`（明确才录，单位亩） |
| 水稻/小麦及冬春亚类、品种、收获年 | `season_info`：`crop_type`（`rice`/`wheat`）、`wheat_type`（`winter`/`spring`，未提省略）、`variety_name`、`crop_year` |
| 前茬、秸秆还田/离田及数量 | `tillage_info.previous_crop`（直录原述）、`straw_management`、`straw_quantity` |
| 泡田、旋耕、打浆/搅浆、平地 | `tillage_info.operations[]`（打浆与旋耕、平地分别建项） |
| 落谷、大田直播、机插/手插/抛秧、行株距 | `sowing_info`：育秧落谷记 `nursery_sowing_date`，直播/移栽独立；`planting_method`；按实际明确口径设 `seed_quantity_scope` |
| 底肥/打底肥、蘖肥、穗肥/促花肥/保花肥、三个15、尿素/二铵 | `fertilization_records[]`：底肥→`period=基肥`；混施各有独立量分项，仅有总量时在 `quantity.raw` 留组合；明确三元配比记 `15-15-15`，单质或泛称复合肥留 `npk_ratio=null` |
| 常规/间歇水管模式、跑马水、烤田/搁田/晒田 | 全季模式记 `water_management.irrigation_mode`；单次灌排建 `water_management.records[]`（轻重与天数分开录） |
| 打草/封闭/茎叶除草、破口药、飞防、一喷三防 | `plant_protection_records[]`：用途记 `purpose`，方式记 `application_method`，药剂与配药水分别记 `dosage` 与 `spray_water_quantity` |
| 三叶一心/四叶半、巡田见闻 | `scouting_records[]`（叶龄原述记 `leaf_age`）；作业伴随物候记该事件 `growth_stage` |
| 生育阶段标准词表（`phenology_records[].stage`） | **水稻**：出苗、三叶、移栽返青、分蘖、拔节、孕穗、破口、始穗、齐穗、扬花、灌浆、成熟；**小麦**：出苗、三叶、分蘖、越冬、返青、起身、拔节、孕穗、抽穗、扬花、灌浆、成熟。模糊或超表时设 `stage=null` 并把原话存入 `field_meta.raw` |
| 收获、测产、含水量 | `harvest_records[]`（区分 `harvested_area_mu`、产量及基准） |
| 机收费/育秧费/插秧费/飞防费；售价/卖价 | `economics_info`：`cost_records[]`（仅填总额，`related_event_id` 关联作业）；`sales_records[]`（`unit_price` 存单价，`reported_revenue` 存总收入，严禁混填） |
| 计量换算保留规则 | `斤/市斤=0.5kg`，`两=0.05kg`，`公分/厘米=cm`，`一市寸=10/3cm`，`方=m³`；`袋/瓶/包` 原样保留在 `Measurement`；含“约/大概/左右”标注 `field_meta.precision="approximate"`；仅由 `calculated` 生成折算视图，不改原值 |

## 3. 增量载荷、路径定位与追问策略

- **载荷结构**：`{record, events, field_meta, sources}`、`raw_inputs` 与可选 `assignment_hint`（`{recommended_action, candidate_plot_ids, reason}`），其中 `events[]` 含 `category` 与 `intent`（`add` / `supplement` / `correct`）。
- **作季与作物缺省规则**：明确地块归属但农户未提具体作季名称时，可落入 `season_label="未分作季"`（`crop_type` 在已有明确归属时可选）；严禁未经确认直接 `Bash` 改库，档案增删改与批量归属统一走 `AgriManage` 经用户审批确认后执行。
- **路径定位**：当次新增事件使用 `events[i].字段`，持久化或修改定位使用 `events["event_id"].字段`；已有有效值冲突时先核实，明确清空传 `null`。
- **顶层备注与面积核对**：顶层 `record.notes[]` 省略时保留原备注，显式传入新数组（含 `[]`）可整体修订或清空原备注（变更会进入核对警告，无需追加“作废声明”）；记录中提及的 `area_mu` 与已确认地块档案面积不同时，系统会沿用地块档案面积并产出核对警告而不阻断预览，确需修改地块面积时通过 `AgriManage(action="update_plot")` 经审批更新。
- **追问与静默策略（单轮合并不超过 2 问，均不阻塞保存）**：
  1. **归属未定**：缺地块名时提示可存为 `unassigned`，后续在对话或农事台账中批量归属至新建/已有地块；
  2. **关键缺失**：仅当施肥缺品名、植保缺药剂、或有用量缺单位/`basis=unknown` 时生成可选追问；其余未提及字段（面积、日期、品种、行株距、水深、费用等）静默留空；
  3. **已明确未知与异常隔离**：用户自述未知标记 `field_meta.state="unknown"` 继承静默；非法日期/负值/超限百分比自动隔离至 `field_meta.issue` 告警并保留 `raw`。
