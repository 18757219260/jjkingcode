# 结构规范、空间范围语义与口语映射

`schema.py` 与 `db.py`（v7 范式关系模型 + 不可变田块版本）为类型与约束的代码依据。记录按归属是否明晰存入地块作季档案（`assigned`）或待归属记录（`assignment_state="unassigned"`），缺省选填项不阻塞保存。

- **标记**：`【必】` 正式归档必需（可沿用上下文）；`【选】` 仅用户明确提及时记录，否则省略或 `null`；`【条必】` 创建该事件必填字段；`【自】` 系统内部管理；`【算】` `calculated` 只读计算视图。

## 1. 核心档案聚合结构 (`AgriRecord`) 与公用子结构

```text
AgriRecord (由 seasons + season_profiles + agri_events + event_parcels + event_sources 动态无损组装)
├─ basic_info: plot_id【自】, plot_name【必】, field_location【选】, area_mu【选，作季有效面积口径，亩】
├─ season_info: season_id【自】, season_label【选】, crop_type(rice/wheat)【必】, wheat_type(winter/spring)【选】, crop_year【选，收获年】, season_role【选】, cropping_system【选】, variety_name【选】, parent_season_id【选】, start_date【选，YYYY-MM-DD】, end_date【选，YYYY-MM-DD】
├─ tillage_info【选】: previous_crop, straw_management, straw_quantity(M), operations[]{EventCommon + operation【条必】, method, depth_cm}
├─ sowing_info【选】: planting_method, nursery_method, nursery_sowing_date, field_sowing_date, transplanting_date, seed_quantity(M), seed_quantity_scope(nursery/main_field/unknown), sowing_depth_cm, transplanting_depth_cm, row_spacing_cm, plant_spacing_cm, hills_per_sqm, plants_per_hill, base_seedlings_wan_per_mu
├─ fertilization_records[]【选】: EventCommon + period, fertilizer_name, quantity(M), application_method, npk_ratio(N-P₂O₅-K₂O百分数, 合计≤100)
├─ water_management【选】: irrigation_mode, management_notes, records[]{EventCommon + operation【条必】, method, water_depth_description, water_layer_after_cm, water_quantity(M), duration_days}
├─ plant_protection_records[]【选】: EventCommon + purpose, target, pesticide_name, dosage(M), application_method, spray_water_quantity(M)
├─ scouting_records[]【选】: EventCommon + leaf_age, observation, issue_type
├─ phenology_records[]【选】: EventCommon + stage
├─ harvest_records[]【选】: EventCommon + harvest_method, quantity(M), harvested_area_mu, moisture_content_pct
├─ economics_info【选】: cost_records[]{EventCommon + category, amount(M), unit_price(M), related_event_id}, sales_records[]{EventCommon + quantity(M), unit_price(M), reported_revenue(M)}
├─ extensions【选】: soil_info(texture, soil_test_available, organic_matter_g_per_kg, available_n_mg_per_kg, available_p_mg_per_kg, available_k_mg_per_kg, ph, bulk_density_g_per_cm3, data_source), sampling_location{parcel_uid, lon, lat, crs, source}
├─ notes[]【选】: 无法归类的有效事实
└─ metadata【自】: record_id, schema_version, created_at, updated_at, version, assignment_state, completeness, field_meta, sources[]
```

### `EventCommon` 通用字段（含空间作业范围与局部/分档投入）
- 基础时间与证据：`event_id`【自】、`date`（`YYYY-MM-DD`）、`date_raw`（时间原述）、`end_date`、`growth_stage`、`notes`、`source_ids[]`【自】。
- **四态空间作业范围 `parcel_scope`**（默认 `'unknown'`，**`AgriPreview` 传入 `'whole_season'` 时后端一律先降级为 `'unknown'` 并记入 `suggested_scopes`，仅在用户在网页草稿卡显式确认后才按整季面积折算**）：
  - `'whole_season'`：经用户明确确认整季全部田块统一作业；
  - `'selected_parcels'`：明确指定了若干已确认实种田块 `parcel_uids: ["pcl_..."]`（若仅在选中田块的部分面积作业，可同时填写 `covered_area_mu`）；
  - `'partial_area'`：明确是局部补施/局部防治/局部受灾/局部收获并给出 `covered_area_mu`（如“东边 80 亩弱苗补追 5 kg/亩”），但未绑定具体田块；
  - `'unknown'`：未指明作业范围或仅记得购买/施用总量（如“撒了 20 袋尿素，具体几亩记不清”）。系统只统计已知总量，**绝不乘整场面积**。
- **`covered_area_mu`【选】**：通用实际作业/受灾/收获覆盖亩数（9 类农事事件通用，正数）。
- **`operation_group`【选】**：同次差异化作业分组标识（如“1、2 号田施 20 kg/亩，3、4、5 号田施 15 kg/亩”拆为两条 `selected_parcels` 事件并赋予相同 `operation_group`，底层独立核算、前端合并为单张台账卡展示）。
- **`rate_tiers`【选】**：无空间边界分档作业明细 `[{area_mu, product?, quantity: {value, unit, basis, raw?}}]`（如“300 亩每亩 20 kg，700 亩每亩 12 kg”）。当同品名且单位可换算时，`rate_tiers` 作为唯一权威计算源自动汇总父事件总量与加权亩均；不同肥料产品应优先拆为多条事件。
- **`Measurement (M)`**：`raw`、`unit`、`basis`（`per_mu` 每亩 / `total` 总量 / `unknown` 未知）。单值填 `value`，区间填 `bounds: [下限, 上限]`，数值不明时二者均省略。区间不参与单值总量和养分折算。

## 2. 总投入量与双亩均严格折算矩阵

| 已知条件 | 总投入量计算 | 亩均指标输出 |
|---|---|---|
| `basis == 'total'`（已知总量） | 直接使用总量 | 有明确作业面积出 `rate_per_covered_mu`；有目标田块/整季有效面积同时出 `rate_per_target_mu`（摊薄亩均） |
| `basis == 'per_mu'` + `covered_area_mu > 0` | `亩均 × covered_area_mu` | `rate_per_covered_mu = 亩均`；若关联田块或整季面积已知，同时出摊薄 `rate_per_target_mu` |
| `basis == 'per_mu'` + `selected_parcels`（无 `covered_area_mu`） | `亩均 × 关联实种田块冻结面积之和` | `rate_per_covered_mu = rate_per_target_mu = 亩均` |
| `basis == 'per_mu'` + `whole_season`（无 `covered_area_mu`） | `亩均 × 作季有效面积（ledger_first，绝不用候选池）` | `rate_per_covered_mu = rate_per_target_mu = 亩均` |
| `basis == 'per_mu'` + `partial_area`（面积未知）或 `parcel_scope == 'unknown'` | **暂不计算总量（严禁盲乘全农场面积！）** | 仅保留已知 `rate_per_covered_mu = 亩均` |

## 3. 口语映射与术语归一

| 口语/场景 | 目标字段与规则 |
|---|---|
| 农场/管理单元名、行政位置、作季台账面积 | `basic_info.plot_name` / `field_location` / `area_mu`（明确才录，单位亩） |
| 水稻/小麦及冬春亚类、品种、收获年 | `season_info`：`crop_type`（`rice`/`wheat`）、`wheat_type`（`winter`/`spring`，未提省略，跨年日期在亚类不明时保留 `date_raw` 待核，不盲猜年份）、`variety_name`、`crop_year` |
| 前茬、秸秆还田/离田及数量 | `tillage_info.previous_crop`、`straw_management`、`straw_quantity` |
| 泡田、旋耕、打浆/搅浆、平地 | `tillage_info.operations[]`（分别建项） |
| 落谷、大田直播、机插/手插/抛秧、行株距 | `sowing_info`：育秧落谷记 `nursery_sowing_date`，直播/移栽独立；按明确口径设 `seed_quantity_scope` |
| 底肥、蘖肥、拔节肥、穗肥、三个15、尿素/二铵 | `fertilization_records[]`：底肥→`period=基肥`；明确三元配比记 `15-15-15`，单质或泛称复合肥留 `npk_ratio=null` |
| 常规/间歇水管模式、跑马水、烤田/搁田/晒田 | 全季模式记 `water_management.irrigation_mode`；单次灌排建 `water_management.records[]` |
| 打草/封闭/茎叶除草、破口药、飞防、一喷三防 | `plant_protection_records[]`：区分 `dosage` 与 `spray_water_quantity`；局部病虫害点片防治填 `parcel_scope="partial_area"` + `covered_area_mu` |
| 无人机处方图 vs 实际作业日志 | 通过附件引用：计划处方标记 `prescription_file`，实际飞行/施用记录标记 `application_log`；单凭处方文件不自动生成已施用事件 |
| 生育阶段标准词表（`phenology_records[].stage`） | **水稻**：出苗、三叶、移栽返青、分蘖、拔节、孕穗、破口、始穗、齐穗、扬花、灌浆、成熟；**小麦**：出苗、三叶、分蘖、越冬、返青、起身、拔节、孕穗、抽穗、扬花、灌浆、成熟 |
| 收获、测产、含水量 | `harvest_records[]`（局部实收面积可填 `harvested_area_mu` / `covered_area_mu`） |
| 机收费/育秧费/插秧费/飞防费；售价/卖价 | `economics_info`：`cost_records[]`（`amount` 为支出，`unit_price` 为采购或服务单价，`related_event_id` 关联作业）；`sales_records[]`（`unit_price` 与 `reported_revenue` 严禁混填） |
| 计量换算保留规则 | `斤/市斤=0.5kg`，`两=0.05kg`，`公分/厘米=cm`，`一市寸=10/3cm`，`方=m³`；`袋/瓶/包` 原样保留；含“约/大概/左右”标 `field_meta.precision="approximate"`。灌水水深（`cm`/`mm`/`寸`）天然为面平均强度量，无需口述“每亩”；`event_metrics` 与导出 Parquet 区分 `total_unit`（`kg`/`L`/`元`/`m³`）与 `rate_unit`（`kg/亩`/`L/亩`/`元/亩`/`mm`，按 `1 m³/亩 = 1.5 mm` 双向换算） |

### 口述到事实

- 结合语境把中文和混写数字归一为阿拉伯数字，保留品种名、农艺术语和原始证据。确定公历日才填 `date`；“六月五号左右”用 `date_raw="约6月5日"`，“六月初”用 `date_raw="6月上旬"`，年月、区间、相对日期缺依据时同理。原句留在 `raw_inputs` 或附件；播种等没有 `date_raw` 的字段用 `field_meta` 保留原述和精度。月初不等于农历。
- 明确计量给 `value`、`unit`、`basis` 和对应短语 `raw`，折算交给系统。明确的数量区间用 `{"raw":"每亩七八公斤","bounds":[7,8],"unit":"公斤","basis":"per_mu"}`，省略 `value`，不取中点；只有上下文能确定两个端点时才填 `bounds`。物候无法对应标准词时用 `growth_stage` 保存农户表述，省略 `stage`。采样深度目前保留在备注与证据中。
- 一句话可能同时包含作业和费用。明确“六月五号左右机收，九十块钱每亩”时，同时提取 `{"category":"harvest","harvest_method":"机收","date_raw":"约6月5日"}` 和费用事件；只询价或报价时不推断作业已发生。
- `events[]` 中 `category="cost"` 的费用类别用 `cost_category`。上例的费用事件为：`{"category":"cost","cost_category":"机收","unit_price":{"value":90,"unit":"元","basis":"per_mu","raw":"九十块钱每亩"}}`。采购价可用 `元/袋`，卖粮“一块八五一斤”对应 `{"category":"sale","unit_price":{"value":1.85,"unit":"元/斤","raw":"一块八五一斤"}}`。未报总额就省略 `amount` 或 `reported_revenue`，不推算包装重量或全季支出。

## 4. 增量载荷、档案管理与追问策略

传给 `AgriPreview` 的完整参数示例（事件索引从 0 开始）：

```json
{"data":{"record":{"season_info":{"crop_type":"rice"}},"events":[{"category":"fertilization","fertilizer_name":"尿素","parcel_scope":"whole_season","quantity":{"value":30,"unit":"斤","basis":"per_mu"}}]},"raw_inputs":["全部田都撒了尿素，每亩三十斤"],"field_meta":{"events[0].parcel_scope":{"raw":"全部田都撒了尿素"},"events[0].quantity":{"raw":"每亩三十斤"}}}
```

- 全田建议可附 `field_meta.events[i].parcel_scope.raw` 引用本轮原话供用户在草稿卡核对，但 `AgriPreview` 不会自动按整季面积乘算；切目标地块/作季须显式传 `retarget=true`（仅迁移未保存增量）或 `start_new=true`（放弃旧草稿）。
- 转写材料用外层 `attachment_ids`，`field_meta` 引用未经改写的连续回答，给出足以区分同名作业的上下文。标准值与原话分存，例如 `"sowing_info.field_sowing_date":{"raw":"十一月十五号左右","precision":"approximate"}`。完整日期有明确年份时填 `date`，不能确定到日时保留 `date_raw`，回复只依据预览结果。
- 更正只传变化字段：`{"data":{"events":[{"category":"cost","intent":"correct","target_event_id":"替换为实际事件ID","unit_price":{"value":85,"unit":"元/亩"}}]}}`。从 `AgriRead(action="pending", fields=["id","events"])` 的 `preview.events` 或已保存事件取 ID，不用预览编号代替。明确清空已有档案字段传 `null`。


- **载荷结构**：`data={record, events, field_meta, sources}`，另传 `raw_inputs` 与可选 `assignment_hint`。`events[]` 每条都是扁平事件，业务字段与 `category`、`intent`（`add` / `supplement` / `correct`）同级。`category` 只取 `tillage`、`fertilization`、`irrigation`、`protection`、`observation`、`phenology`、`harvest`、`cost`、`sale`；同一事件只传一次。
- **受控管理与空间变更**：农场/作季创建、改名、软归档、结季封存（`lock_season`）与审计解封（`unlock_season`）统一走 `AgriManage`；田块矢量体检、入库、状态切换（`candidate`/`confirmed`/`excluded`）、改名、拆并及三轨导出统一走 `ParcelInspect` / `ParcelImportPreview` / `ParcelEditPreview` / `ParcelCommit` / `ParcelExport`。
- **复核异常**：量级和月份提醒用于排查转写错误，不是农学结论。先核对对应原句、单位和作业口径；若原述一致则保留，等用户确认，不用经验值替换。只给出计量原话而没有明确数值、区间或基准时，不声称已通过量级检查。
- **追问与静默策略（单轮合并不超过 2 问，均不阻塞保存）**：仅在归属未定、施肥缺品名、植保缺药剂、或有用量缺单位/范围基准时生成简短可选追问；其余未提及字段静默留空。
