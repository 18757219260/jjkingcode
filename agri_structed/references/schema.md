# 数据结构与必填规则

`schema.py` 是类型定义的唯一代码依据；本文档说明字段语义、必填属性与录入规范。

## 标记说明
- **【必】**：正式归档必填字段；可沿用已确认的上下文。
- **【选】**：可选录入字段；仅在用户明确提及时记录，未提及则缺省为 null 或空数组。
- **【条必】**：创建该项事件时必须指明的作业类型。
- **【自】**：系统维护的唯一标识与元数据，**禁止向用户追问**。
- **【算】**：从事实计算得出的只读视图，仅供核对展示。

地块、作物、作季归属不明确时，统一保存为独立待归属记录（`assignment_state="unassigned"`），后续补齐信息后再行归档。

---

## 1. 核心档案结构 (AgriRecord)

```text
AgriRecord
├─ basic_info
│  ├─ plot_id【自】
│  ├─ plot_name 管理分区/地块【必】
│  ├─ field_location 行政位置/口述地点【选】
│  └─ area_mu 面积，亩【选】
├─ season_info
│  ├─ season_id【自】
│  ├─ season_label 作季名称【选】
│  ├─ crop_type rice/wheat【必】
│  ├─ wheat_type winter/spring【选】
│  ├─ crop_year 收获年【选】
│  ├─ season_role 早稻/中稻/晚稻等【选】
│  ├─ cropping_system 单季稻/双季稻/稻麦轮作等【选】
│  ├─ variety_name 品种【选】
│  └─ parent_season_id 关联前季【选】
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
│  ├─ fertilizer_name 肥料名称【选】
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
│  └─ stage 标准生育阶段【选】
├─ harvest_records[]【选，继承EventCommon】
│  ├─ harvest_method 收获方式【选】
│  ├─ quantity 收获总量或亩产，Measurement【选】
│  ├─ harvested_area_mu 本次收获面积【选】
│  └─ moisture_content_pct 含水量%【选】
├─ economics_info【选】
│  ├─ cost_records[]【选，继承EventCommon】
│  │  ├─ category 费用类别【选】
│  │  ├─ amount 金额，Measurement【选】
│  │  └─ related_event_id 对应作业【选】
│  └─ sales_records[]【选，继承EventCommon】
│     ├─ quantity 销售数量，Measurement【选】
│     ├─ unit_price 单价，Measurement【选】
│     └─ reported_revenue 报告收入，Measurement【选】
├─ extensions【选】
│  ├─ soil_info 土壤测土数据【选】
│  ├─ gis_ref 空间数据引用【选】
│  └─ weather_ref 气象数据引用【选】
├─ notes[] 其他事实备注【选】
└─ metadata【自】
   ├─ record_id / created_at / updated_at / version
   ├─ assignment_state assigned/unassigned
   ├─ field_meta 字段状态与元数据字典
   └─ sources[] 数据来源追溯
```

---

## 2. 通用子结构定义

### EventCommon（事件公用字段）
```text
EventCommon
├─ event_id【自】稳定事件标识
├─ date【选】公历日期 (YYYY-MM-DD)
├─ date_raw【选】时间原述（如“前天傍晚”）
├─ end_date【选】持续作业结束日
├─ growth_stage【选】作业时伴随的物候阶段
├─ notes【选】备注
└─ source_ids[]【自】关联数据源
```

### 日期原述规范
- **建植节点**：育秧落谷、大田直播、移栽日期原述保存在对应路径的 `field_meta.raw`（如 `field_meta["sowing_info.nursery_sowing_date"].raw="5月中旬"`）；公历转换在精度明确时填入，不明确时标准日期保持 `null`。
- **作业事件**：时间原述统一存入其 `date_raw`。

### Measurement（度量计量结构）
```text
Measurement
├─ raw【选】原始口述文本（如“40斤”、“两瓶半”）
├─ value【选】解析出的数值（如 40.0）
├─ unit【选】计量单位（kg/斤/g/mL/L/袋/瓶/元等）
└─ basis【选】口径基准（per_mu 每亩 / total 总量 / unknown 未知）
```

---

## 3. 核心护栏与提交规范

### 度量护栏
- **原话优先**：度量字段以用户的原始陈述为权威依据；亩用量换算与养分折纯仅在预览的 `calculated` 只读视图中生成。
- **单位保持**：液体药剂保留实物单位（如 mL/L）；育秧面积口径明确时标为 `seed_quantity_scope="nursery"`，大田直播标为 `"main_field"`，其余保持 `"unknown"`。
- **单价隔离**：费用金额（`cost_records.amount`）与销售总收入（`sales_records.reported_revenue`）仅记录总额，**严禁填入元/斤等单价**。
- **近似标识**：原述含“约/大概/左右”时，候选数值填入 `value`，并在对应路径标注 `field_meta.precision="approximate"`。

### 增量提交载荷 (Data Payload)
提交给 `AgriPreview` 的载荷由以下部分按需组合：
- `record`：地块与作季基本信息；
- `events`：增量事件数组，包含 `category` 与 `intent`（`add`/`supplement`/`correct`）；
- `raw_inputs`：农户原始发言文本列表。

### 字段路径定位
- **新增项**：使用当前数组下标（如 `events[0].quantity`）。
- **已有项**：使用稳定持久化标识（如 `events["施肥.1"].quantity`）。
- **状态留存**：用户声明遗忘或不确定时标记 `state="unknown"`，后续会话继承该状态。

---

## 4. 生育阶段词表 (phenology_records.stage)

物候记录仅采集田间巡查见闻；**播种、移栽、收获已由专有字段承载，不在此重复建项**：
- **水稻**：出苗、三叶、移栽返青、分蘖、拔节、孕穗、破口、始穗、齐穗、扬花、灌浆、成熟。
- **小麦**：出苗、三叶、分蘖、越冬、返青、起身、拔节、孕穗、抽穗、扬花、灌浆、成熟。

**硬护栏**：`stage` 仅录入与上述词表完全一致的标准节点；表述模糊或超出词表时，标准值设为 `stage=null`，原话完整存入 `field_meta.raw`，**严禁猜测为近似阶段**。