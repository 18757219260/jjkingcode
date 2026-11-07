---
name: agri-structed
description: Use when extracting wheat or rice farming records (field logs, oral descriptions), appending/correcting operations, or looking up requested soil and historical-weather references for a plot season.
allowed-tools: [AgriRead, AgriPreview, Read, Bash]
---

# 农事事实结构化提取与核对

将农户口述、日志或转写文本中的水稻与小麦农事事实整理为标准结构，生成核对预览与可选追问。支持信息残缺保存和待归属记录。

## 1. 明确本次意图与上下文

调用 `AgriRead(action="context")` 和 `AgriRead(action="pending")`；若有附件，调用 `AgriRead(action="sources")` 读取已核对文本。

根据用户本轮输入确定操作模式：
- **新增**（`intent="add"`，默认）：录入新发生的农事；同日同类作业分别创建独立事件。
- **补充**（`intent="supplement"`）：补全已有操作的未知字段；已知值冲突时核实是否属于纠错。
- **纠错**（`intent="correct"`）：修改指定的错误值，清空字段传 `null`。

补充或纠错先用 `AgriRead` 查询候选记录；“刚才那次”等指代存在多个匹配时，追问明确目标，再传入 `target_event_id`。

上下文处理：明确的地块作季直接沿用，归属不清或存在多个候选时设为待归属；完善已保存的待归属记录传 `record_id`；默认继承未保存预览，另起独立记录传 `start_new=true`。

完成条件：本次意图与归属状态已确定；补充或纠错已取得目标 `event_id`。

## 2. 提取已有事实

结构与字段语义以 `$SKILL_DIR/references/schema.md` 为准；口语归类查阅 `$SKILL_DIR/references/field_mapping.md` 和 `$SKILL_DIR/references/terminology_guide.md`。

- **作物与作季**：`crop_type` 使用 `rice/wheat`，冬春麦亚类记入 `wheat_type`；`crop_year` 表示收获年。
- **播种移栽**：育秧落谷、大田直播、移栽独立记录；建植日期原述记入对应路径的 `field_meta.raw`，通用事件日期原述使用 `date_raw`。
- **时间参照**：相对时间依据宿主本地参照基准换算，并在元数据注明依据；基准不明时保留原话。
- **用量与规格**：采用结构文档中的 `Measurement`，区分亩用量与总量；包装规格未知时保留袋、瓶等原始单位。近似候选在对应 `field_meta` 标注 `precision="approximate"`。
- **分项独立**：药剂与配水、商品肥与纯养分分别记录；全季水管模式存入 `water_management.irrigation_mode`，单次作业创建灌排事件。
- **物候观测**：按作物词表记录标准阶段；无法标准化时保留 `stage=null`，将原述记入对应路径的 `field_meta.raw` 并标记未知。
- **辅助资料**：品种参考按需调用 `$SKILL_DIR/tools/variety.py`；用户要求土壤或历史天气参考时，按 `$SKILL_DIR/references/auxiliary_tools.md` 调用既有脚本并使用返回载荷，参考信息注明来源，用户口述优先。

完成条件：仅依据明确事实提取，未提及的选填项保持缺省或按结构设为 `null`；各项事实已映射至字段或备注。

## 3. 预览与可选追问

按 `$SKILL_DIR/references/schema.md` 的载荷与字段路径约定，将 `{record, events, field_meta, sources}` 中所需内容组成 `data`，原话传入 `raw_inputs`，连同已确认上下文调用 `AgriPreview`。

按 `$SKILL_DIR/references/questioning_policy.md` 的策略，完整展示返回的核对表、`save_mode`、校验警告、疑似重复提示和最多两个可选问题。

完成条件：已获取 `preview_id`，提取事实与核对信息均已呈现。

## 4. 交付外层确认并终止

输出核对表与可选问题，提示用户可确认保存或继续补充修改；将预览交给外层会话处理确认与保存，结束当前运行。

完成条件：预览与确认提示已交付，本轮运行结束。
