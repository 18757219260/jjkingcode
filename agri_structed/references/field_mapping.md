# 口语与字段归类

按用户实际描述将事实放入 `schema.py` 定义的字段；名称不明确时保留原述，不为填空推定日期、用量或配比。

| 描述 | 字段与规则 |
|---|---|
| 田块、管理分区 | `basic_info.plot_name`；行政位置记 `field_location`，不替代地块标识 |
| 面积 | `basic_info.area_mu`，单位亩；不从用量反推面积 |
| 水稻、小麦及冬麦/春麦 | `season_info.crop_type` 与 `wheat_type`；亚类未知可省略 |
| 作季、收获年、品种 | `season_info`；作季名称不清时不猜归属 |
| 前茬、还田/离田 | `tillage_info.previous_crop`、`straw_management`；处理数量另记 `straw_quantity` |
| 泡田、旋耕、打浆、平地 | `tillage_info.operations[]`；同一次作业的日期、方式和深度放在同一项 |
| 育秧落谷、大田直播、移栽 | `sowing_info` 中对应的三类日期；含义不清时保留原述 |
| 播量、行株距、每穴株数 | `sowing_info`；育秧用种与大田面积口径分开 |
| 底肥、分蘖肥、穗肥及其他施肥 | `fertilization_records[]`；时期、产品名、实物量、方式和明确配比分别记录 |
| 多种肥料混施 | 有各自用量时分别记录；只有混合总量时保留产品组合原述，不猜分量 |
| 常规灌溉、间歇灌溉 | 全季模式记 `water_management.irrigation_mode`，不虚构单次灌水事件 |
| 灌水、排水、晒田 | `water_management.records[]`；水深描述、实际水量和持续时间分开 |
| 打药、除草、病虫防治 | `plant_protection_records[]`；药剂量与配药水量分开 |
| 叶龄、苗情、田间问题 | `scouting_records[]`；作业时的生育期另记该作业的 `growth_stage` |
| 实际观测到的生育阶段 | `phenology_records[]`；一个阶段的作业不自动生成该阶段的观测日期 |
| 收获、亩产、分批收获 | `harvest_records[]`；保留总量/每亩基准、实际收获面积和含水量 |
| 机收费、种子费等支出 | `economics_info.cost_records[]`，金额不混作销售单价 |
| 销售数量、单价、报告收入 | `economics_info.sales_records[]`，各自保留单位与基准 |
| 土壤检测及空间、天气资料 | `extensions`；注明来源，不冒充农户实测事实 |
| 无法明确归类的有效事实 | 有来源的备注，不丢失原述 |

肥料名称不用于推定养分配比、产品安全用量或施用风险。用量按事实保留并做确定的单位换算；没有可靠依据时不自动给出农艺结论。

## 事件意图

- 新增 `add`：独立作业，同一天同种肥料也不直接合并。
- 补充 `supplement`：传 `target_event_id`，仅补未知项；与已知值冲突时提示纠错。
- 纠错 `correct`：传 `target_event_id`，只修改用户明确指出的字段；明确清空时传 `null`。

含糊的“刚才那次”先用 `AgriRead` 读取目标，无法唯一确定时询问是哪条，不猜着覆盖。

## 字段状态

事件字段状态绑定 `event_id`，例如 `events["施肥.1"].quantity`。输入中的 `events[0].quantity` 只表示本轮独立 `events` 数组的第一项，接收后即绑定事件标识；不用于定位已保存事件。通过业务列表输入时，可使用该列表的字段路径，例如 `fertilization_records[0].quantity`。

用户已明确不知道的字段随同一事件继承，不需要每轮重复发送。用户补充事实后更新该字段状态；不把某次作业的“不记得”套到另一事件。
