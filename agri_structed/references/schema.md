# 数据结构与必填规则

`schema.py` 是类型定义的唯一来源；本页解释字段语义与录入要求。

- 【必】正式归档需明确，可沿用已确认上下文。
- 【选】非必填，说到才记录；分组可以省略，列表可以为空。
- 【条必】创建该类明细时需指明的类别，不要求用户创建整套明细。
- 【自】系统维护，不向农户追问。
- 【算】从事实计算的只读视图，不是另一份可独立修改的事实。

地块、作物、作季归属不明确时，仍能确认保存为独立待归属记录；通过 `record_id` 继续完善后归档。任何缺失都不能靠“明确未知地块/作季”虚构正式关联。

```text
AgriRecord
├─ basic_info
│  ├─ plot_id【自】
│  ├─ plot_name 管理分区/地块【必】
│  ├─ field_location 行政位置/口述地点【选】
│  └─ area_mu 面积，亩【选】
├─ season_info
│  ├─ season_id【自，正式归档需明确关联】
│  ├─ season_label 作季名称【选，归属需明确】
│  ├─ crop_type rice/wheat【必】
│  ├─ wheat_type winter/spring【选】
│  ├─ crop_year 收获年【选】
│  ├─ season_role 早稻/中稻/晚稻等【选】
│  ├─ cropping_system 单季稻/双季稻/稻麦轮作等【选】
│  ├─ variety_name 品种【选】
│  └─ parent_season_id 关联前季，如再生稻头季【选】
├─ tillage_info【选】
│  ├─ previous_crop 前茬【选】
│  ├─ straw_management 秸秆处理【选】
│  ├─ straw_quantity 秸秆数量，Measurement【选】
│  └─ operations[]【选，继承EventCommon】
│     ├─ operation 泡田/耕地/打浆/平地/其他【条必】
│     ├─ method 旋耕/犁耕/耙平/激光平地等【选】
│     └─ depth_cm 深度，cm【选】
├─ sowing_info【选】
│  ├─ planting_method 旱直播/水直播/机插/手插/抛秧等【选】
│  ├─ nursery_method 育秧方式【选】
│  ├─ nursery_sowing_date 育秧落谷日【选】
│  ├─ field_sowing_date 大田直播日【选】
│  ├─ transplanting_date 移栽日【选】
│  ├─ seed_quantity 播种用量，Measurement【选】
│  ├─ seed_quantity_scope nursery/main_field/unknown【选】
│  ├─ sowing_depth_cm 播深【选】
│  ├─ transplanting_depth_cm 插秧深度【选】
│  ├─ row_spacing_cm 行距【选】
│  ├─ plant_spacing_cm 株距/穴距【选】
│  ├─ hills_per_sqm 穴/平方米【选】
│  ├─ plants_per_hill 株/穴【选】
│  └─ base_seedlings_wan_per_mu 基本苗，万株/亩【选】
├─ fertilization_records[]【选，继承EventCommon】
│  ├─ period 施肥时期/用途【选】
│  ├─ fertilizer_name 肥料名称【选，缺失可优先提示】
│  ├─ quantity 实物用量，Measurement【选】
│  ├─ application_method 施肥方式【选】
│  └─ npk_ratio N-P₂O₅-K₂O百分比【选】
├─ water_management【选】
│  ├─ irrigation_mode 全季模式【选】
│  ├─ management_notes 全季描述【选】
│  └─ records[]【选，继承EventCommon】
│     ├─ operation 灌水/排水/晒田/复水/其他【条必】
│     ├─ method 灌排方式【选】
│     ├─ water_depth_description 水深/排水原述【选】
│     ├─ water_layer_after_cm 操作后田面水层【选】
│     ├─ water_quantity 灌排水量，Measurement【选】
│     └─ duration_days 持续天数【选】
├─ plant_protection_records[]【选，继承EventCommon】
│  ├─ purpose 防治用途【选】
│  ├─ target 防治对象【选】
│  ├─ pesticide_name 药剂【选】
│  ├─ dosage 药剂用量，Measurement【选】
│  ├─ application_method 施药方式【选】
│  └─ spray_water_quantity 配药水量，Measurement【选】
├─ scouting_records[]【选，继承EventCommon】
│  ├─ leaf_age 叶龄原述【选】
│  ├─ observation 巡田见闻【选】
│  └─ issue_type 问题类别【选】
├─ phenology_records[]【选，继承EventCommon】
│  └─ stage 生育阶段【条必】
├─ harvest_records[]【选，继承EventCommon，支持分批收获】
│  ├─ harvest_method 收获方式【选】
│  ├─ quantity 收获总量或亩产，Measurement【选】
│  ├─ harvested_area_mu 本次收获面积【选】
│  └─ moisture_content_pct 含水量%【选】
├─ economics_info【选，始终接收用户提供的事实】
│  ├─ cost_records[]【选，继承EventCommon】
│  │  ├─ category 费用类别【选，可待分类】
│  │  ├─ amount 金额，Measurement【选】
│  │  └─ related_event_id 对应作业【选】
│  └─ sales_records[]【选，继承EventCommon】
│     ├─ quantity 销售数量，Measurement【选】
│     ├─ unit_price 单价，Measurement【选，单位可为元/斤或元/kg】
│     └─ reported_revenue 报告收入，Measurement【选】
├─ extensions【选】
│  ├─ soil_info【选】
│  │  ├─ texture 土质【选】
│  │  ├─ soil_test_available 是否测土【选】
│  │  ├─ organic_matter_g_per_kg 有机质【选】
│  │  ├─ available_n_mg_per_kg 碱解氮【选】
│  │  ├─ available_p_mg_per_kg 有效磷【选】
│  │  ├─ available_k_mg_per_kg 速效钾【选】
│  │  ├─ ph【选】
│  │  ├─ bulk_density_g_per_cm3 容重【选】
│  │  └─ data_source 来源【选】
│  ├─ gis_ref 空间资料引用【选】
│  └─ weather_ref 天气资料引用【选】
├─ notes[] 其他事实【选】
└─ metadata【自】
   ├─ record_id/schema_version/user_id/created_at/updated_at/version
   ├─ assignment_state assigned/unassigned
   ├─ completeness complete/incomplete（本次记录，不代表全季已调查完）
   ├─ field_meta 字段状态、原述、精度、推导依据
   └─ sources[] 文本、转写、附件、结构化来源
      ├─ id/kind/raw
      ├─ field/attachment_id
      ├─ page/sheet/cell_range/start_seconds/end_seconds
      └─ processor/reviewed
```

## 共用结构

```text
EventCommon
├─ event_id【自】稳定事件标识
├─ date【选】明确的YYYY-MM-DD
├─ date_raw【选】时间原述
├─ end_date【选】持续操作的结束日
├─ growth_stage【选】报告的作业时生育期
├─ notes【选】
└─ source_ids[]【自】

Measurement
├─ raw【自/选】原始表达
├─ value【选】能确认的数值
├─ unit【选】kg/斤/g/mL/L/袋/元/元每斤等
└─ basis【选】per_mu/total/unknown
```

标准化量与N-P₂O₅-K₂O折纯量位于预览的 `calculated` 只读视图。原始用量与基准是唯一事实，面积或配比更新后重新计算。仅体积剂量没有密度时不转质量；田面水层高度不等同于灌水投入量。育秧用种按苗床面积还是对应大田面积不明时，保留 `seed_quantity_scope=unknown`。

通过 `record` 的业务列表录入时直接使用上述字段。通过独立 `events` 数组提交增量时，额外使用 `category=tillage|fertilization|irrigation|protection|observation|phenology|harvest|cost|sale`、`intent=add|supplement|correct` 与可选 `target_event_id`。费用增量用 `cost_category` 表示“机收/种子”等费用类别，避免与传输字段 `category=cost` 冲突；保存到 `cost_records[]` 时仍为业务字段 `category`，不是两份事实。

## 输入与字段状态

`data` 可以是业务记录对象，也可以是包含 `record`、`events`、`field_meta`、`sources`、`raw_inputs` 的载荷；各项按需提供，`record` 省略时视为空对象。类型不符或未知字段会被拒绝，不会静默删除。

`field_meta` 的每项包含 `state=known|unknown|unrecorded|not_implemented`，可附 `raw`、`precision`、`source`、`reference_date`、`value`、`basis`。记录字段使用其业务路径；事件字段的持久路径为 `events["事件标识"].字段`，事件标识按 JSON 字符串转义，例如 `events["施肥.1"].quantity`。

输入 `events[0].quantity` 仅指本轮独立 `events` 数组的第一项；通过业务列表提交时，使用如 `fertilization_records[0].quantity` 的路径。输入位置在事件去重或合并前绑定到 `event_id`。追问返回稳定 `field` 与 `event_id`，后续补充据此指向同一事件。

同一作季、待归属记录和未保存预览会继承字段状态；本轮明确更新覆盖对应字段，已知事实补齐后更新为 known，明确清空后为 unknown。状态不依赖展示顺序，也不因其他事件被过滤而转移。

肥料名称、实物量、时期和来源均按事实保存，不用名称关键词推断品类或安全剂量。预览中的核对提示来自可核验的冲突或转换依据；没有提示不代表已经作出农艺安全评估。

## 生育期词表

- 水稻：出苗、三叶、移栽返青、分蘖、拔节、孕穗、破口、始穗、齐穗、扬花、灌浆、成熟。
- 小麦：出苗、三叶、分蘖、越冬、返青、起身、拔节、孕穗、抽穗、扬花、灌浆、成熟。

允许保留更细的原述阶段。播种、移栽和收获已有对应事实字段，不再重复填阶段日期。生育期观测只保存实测/报告内容，模型预测不是农户事实。
