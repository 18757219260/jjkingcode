---
name: agri-structed
description: 农事与空间田块结构化：从水稻和小麦的口述、录音、图片、文档等提取农事记录，管理不可变空间田块版本与外部 GIS 三轨文件交换，或核查土壤、历史气象与品种资料。
when_to_use: 用户要记录、补充或纠正水稻和小麦农事，查询已有记录或四口径面积对账，体检/导入/编辑/导出田块矢量（GPKG/GeoJSON/SHP/GeoParquet），或核查土壤、历史气象和品种资料时使用。
allowed-tools: [AgriRead, AgriPreview, AgriManage, ParcelInspect, ParcelImportPreview, ParcelEditPreview, ParcelCommit, ParcelExport, AskUserQuestion, Read, Bash]
triggers: [/agri-structed, /agri]
---

# 农事事实提取、不可变田块空间治理与两阶段提交

提取或修改农事记录前，先用 `Read` 查 `$SKILL_DIR/references/schema_and_mapping.md`。用户请求土壤、历史气象或品种参考时，查 `$SKILL_DIR/references/auxiliary_tools.md`。

## 八条空间与农事防崩塌铁律（必须严格遵守）

1. **生产库零直连**：严禁通过 `Bash` 或脚本直接读写、查询、修改 `~/.jjkingcode/agri/` 下的 `agri.sqlite3`、`review_drafts.sqlite3` 及热备（内核沙盒已挂载只读屏蔽）。严禁用 Python 手拼导出空间文件，空间导出必须走 `ParcelExport`。
2. **空间四步门禁**：外部矢量（`.gpkg`/`.geojson`/`.shp`/`.parquet` 或大底图 `tile_id`）入库与田块状态/几何编辑，必须走 `ParcelInspect` 体检 -> `ParcelImportPreview` / `ParcelEditPreview` 预演 -> 向用户汇报面积/碎面/重叠/血缘摘要 -> 用户明确同意后调用 `ParcelCommit(plan_id, expected_digest)` 触发宿主确认。
3. **1 块物理田 = 1 个 Simple Polygon (`parcel_uid`)**：严禁将多块田合并成匿名 `MultiPolygon`，严禁只取 `features[0]` 丢块。`<10 m²` 碎面自动标为 `sliver_quarantined` 隔离（禁止设为 `confirmed` 实种）；同季 `confirmed` 实种田块间任意交叠 `>1.0 m²` 硬阻断提交。
4. **零农场面积广播**：每块田仅保存自身 WGS-84 椭球测地净面积 `geom_area_mu`，严禁将农场总面积 `ledger_area_mu` 广播写入单块田属性或导出文件；三轨导出严格区分 `editable_checkout`（可回导）、`readonly_thematic`（带 `_jjk_ro=1` 禁回导）、`archive_geoparquet`（封存季科研归档）。
5. **四口径面积对账与 `ledger_first`**：作季面积默认 `ledger_first`（优先作季独立 `ledger_area_mu`，无台账才回退 `confirmed_geom_area_mu`，**`candidate` 候选池面积永不参与任何农事折算**）；台账与实种面积偏差 `>5%` 必须提示用户核对。
6. **农事范围默认 `unknown`，严禁盲乘整场面积**：农户未明确说明“全部田块都施了”时，`parcel_scope` **必须保持 `'unknown'`**（绝不能默认填 `'whole_season'` 把单次局部施肥乘上全农场 1000 亩！）。明确全季填 `'whole_season'`；明确具体田块填 `'selected_parcels'` + `parcel_uids`；明确局部亩数但未指明田块填 `'partial_area'` + `covered_area_mu`（若已知具体田块且仅作业其中一部分，可同时填 `selected_parcels` + `parcel_uids` + `covered_area_mu`）。
7. **极简差异化与分档农事**：不同田块不同用量直接拆为同批次多条事件（共享同一 `operation_group` 供前端卡片合并展示）；无边界分档作业记入 `rate_tiers`（保留原始单位与产品名，后端自动作为唯一计算源汇总）；无人机处方图与作业日志直接走附件证据（区分 `prescription_file` 与 `application_log`，单凭处方图不自动认定已施用）。
8. **历史不可变与显式结季封存**：严禁物理级联删库（`AgriManage` 仅允许软归档 `mode="archive"`）。已结季封存（`locked`）的作季禁止任何农事或空间绑定写入；确需修订须先调用 `AgriManage(action="unlock_season", reason=...)` 留存审计解封记录。
   - **环境参考数据治理边界**：外部历史气象（`season_weather_sync`/`season_weather_daily`）与 5 层土壤剖面（`season_soil_sync`/`season_soil_layers`）属于宿主托管的派生参考数据，在作季起止日期与田块质心齐备后由宿主自动同步写库、不进入农事草稿，但仍严格受铁律 1（沙盒零直连）与铁律 8（`locked` 后数据库触发器禁止任何写入）约束；农户实测测土仍记录在 `extensions.soil_info`，两者完全隔离。

## 1. 对齐上下文和意图

- **读取录音文件**：遇到 `.m4a`/`.mp3`/`.wav`/`.flac`/`.ogg`/`.webm`，**必须**直接调用 `Read(file_path=...)` 走已配置的语音转写与热词校对；**禁止**用 `Bash` 自行调 `xasr` / `sensevoice`。
- **读取已有档案与田块**：用 `AgriRead`（支持 `context`、`parcels`、`parcel_history`、`season_reconciliation`、`season_environment`、`season_weather`、`season_soil`、`plot_geometry`、`records`、`record`、`unassigned`、`pending`、`sources`）。
- **新建与智能归属判断**：调用 `AgriPreview` 前，先用 `AgriRead(action="context")` 获取已有 `plots` 与 `seasons`，一次性完成语义判断并传入 `assignment_hint`（`use_existing` / `create_new` / `unassigned`）。若用户提及作季起止时间，在 `season_info.start_date` / `end_date` 或 `AgriManage(create_season/update_season)` 中填入 `YYYY-MM-DD`。
- **空间矢量体检、入库与回导**：
  1. 先调 `ParcelInspect` 检查坐标系、有效图斑数、WGS-84 测地面积（原始总和 vs 去重覆盖 vs 候选池 vs 隔离碎面）及交叠对；
  2. 再调 `ParcelImportPreview`（新数据源默认 `default_status="candidate"`，`sync_mode="upsert_only"`；外部 GIS 签出回导可自动识别 `checkout_token` 并对齐拆分/合并血缘）；
  3. 将预演摘要与 `plan_id` 呈现给用户确认，用户同意后再调 `ParcelCommit`。

## 2. 提取并预览农事

1. 结合上下文解释口语、指代和数字，按映射文档直接给出结构化值。原话保留在 `raw_inputs` 或附件证据中；区分购买、计划、实际作业和销售。只有明确发生的作业才进入作业记录，缺失信息留空。
   - 访谈中只采纳农户回答或明确认可的复述。提问、推测、未回答的数字不作为事实；数字、单位或作业方式听不清时保留原句，不凭常识补齐。逐项对照地块面积、品种、播种、整地、各次投入与收获，区分作季和受访者。
   - 证据限本轮用户指定材料、当前草稿和对应档案。录音关键字段在 `field_meta` 引用回答原句；历史文件、源码和其他访谈不能用于推断本次事实。
2. 同一作季续录时只传本轮变化。先用 `AgriRead(action="pending", fields=["id","events"])` 或已有记录核对目标，新增用 `add`，补充和更正用 `supplement` / `correct` 加 `target_event_id`。已有草稿会继承，不重发整份历史。
3. 调用 `AgriPreview`。字段格式错误时，对照原述只修正格式或映射并重试一次；保留农户数值、冲突和不确定性。只有用户才能消解的事实歧义才追问。遇到 `attachment_changed` 立即停止本轮并请用户核对最新转写，不循环重试或搜索工作区。
4. `AgriPreview` 完成后，由用户在「待确认农事记录」卡核对并保存。
