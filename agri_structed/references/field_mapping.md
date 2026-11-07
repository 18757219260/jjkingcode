# 农事口语与字段归类指南

农事口述到 `schema.py` 字段的映射。

## 1. 字段映射表

| 农述内容 / 场景 | 目标字段 | 录入与转换规则 |
|---|---|---|
| 田块名称、管理分区 | `basic_info.plot_name` | 口述地块名；行政区划/物理位置独立记录于 `field_location` |
| 面积 | `basic_info.area_mu` | 面积仅根据明确口述录入，单位为亩 |
| 水稻、小麦及亚类 | `season_info.crop_type` | 记录 `rice` 或 `wheat`；冬麦/春麦记录于 `wheat_type`，未提及时省略亚类 |
| 作季、收获年、品种 | `season_info` | 品种记 `variety_name`，年份记 `crop_year`；作季未明确时保持待归属 |
| 前茬、还田/离田方式 | `tillage_info` | 前茬记 `previous_crop`，处理方式记 `straw_management`，用量记 `straw_quantity` |
| 泡田、旋耕、打浆、平地 | `tillage_info.operations[]` | 同一次整地作业的日期、方式与深度整合在同项记录中 |
| 育秧落谷、大田直播、移栽 | `sowing_info` | 分别对应记录；具体含义或日期模糊时，原述保留于对应日期路径的 `field_meta.raw` |
| 播量、行株距、穴株数 | `sowing_info` | 育秧用种与大田播种面积口径分开记录 |
| 底肥、追肥、分蘖肥、穗肥 | `fertilization_records[]` | 施肥时期、肥料品名、实物用量、施用方式与养分配比分别独立记录 |
| 多种肥料混施 | `fertilization_records[]` | 具备各自用量时分别建项；仅有混施总量时，在实物量中保留品名组合原述 |
| 全季灌溉模式（常规/间歇） | `water_management.irrigation_mode` | 记录全季宏观水管方式；单次灌排操作创建独立记录 |
| 灌水、排水、晒田作业 | `water_management.records[]` | 水深原述、推算水量与持续天数分别记录 |
| 打药、除草、防病治虫 | `plant_protection_records[]` | 药剂品名、防治对象、制剂用量与兑水量分别独立记录 |
| 叶龄、长势、苗情观测 | `scouting_records[]` | 田间巡查记录；作业时附带提及的物候记录于对应作业的 `growth_stage` |
| 关键生育期发生节点 | `phenology_records[]` | 记录实际观测到的生育阶段及对应日期 |
| 收获、测产、分批收割 | `harvest_records[]` | 实物产量、产量基准（亩产/总量）、实收面积与含水量分别记录 |
| 农资采购、机耕机收费 | `economics_info.cost_records[]` | 支出费用统一记录，关联合同或对应作业 `event_id` |
| 粮食售卖、单价、总收入 | `economics_info.sales_records[]` | 售粮数量、单价与销售总额独立记录，保留各自计量单位 |
| 测土数据、空间与气象资料 | `extensions` | 存入对应子项并显式注明数据来源（如测土化验单、系统参考资料） |
| 无法归类的有效事实 | `notes[]` | 保留带有来源的原始表述作为自由备注 |
