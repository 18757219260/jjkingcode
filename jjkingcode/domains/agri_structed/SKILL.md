---
name: agri-structed
description: 农事结构化：从水稻和小麦的口述、录音、图片、文档等提取农事记录，查询、补充或纠正已有记录，或核查地块作季的土壤、历史气象与品种资料。
when_to_use: 用户要记录、补充或纠正水稻和小麦农事，查询已有记录，或核查指定地块作季的土壤、历史气象和品种资料时使用。
allowed-tools: [AgriRead, AgriPreview, AgriCommit, AgriManage, AskUserQuestion, Read, Bash]
triggers: [/agri-structed, /agri]
---

# 农事事实结构化提取与两阶段记录

提取或修改记录时，先用 `Read` 查 `$SKILL_DIR/references/schema_and_mapping.md`。用户请求土壤、历史气象或品种参考时，查 `$SKILL_DIR/references/auxiliary_tools.md`。从技能资产目录读取资料，在当前项目目录保留任务输出。

## 1. 对齐上下文和意图

- **读取录音文件**：遇到工作区或 `@` 引用的录音文件（如 `.m4a`/`.mp3`/`.wav`/`.flac`/`.ogg`/`.webm`），**必须**直接调用 `Read(file_path=...)` 走用户已配置的语音转写引擎与农业热词（及多模态原声校对）；**禁止**通过 `Bash` 自行编写脚本调用本地 `xasr` / `sensevoice` 绕过配置。
- **读取已有记录**：统一用 `AgriRead` 查询；**禁止**通过 `Bash` 直接读写、查询或修改 `agri.sqlite3` / `review_drafts.sqlite3`。`Bash` 仅用于允许的本地辅助脚本（如 `$SKILL_DIR/tools/variety.py`）。
- **新建与智能归属判断**：调用 `AgriPreview` 前，先用 `AgriRead(action="context")` 获取已有 `plots` 与 `seasons`，由你一次性完成语义判断并传入 `assignment_hint`：
  - **精确命中已有地块**：直接携带 `plot_id`（有对应作季则带 `season_id`；地块明确但未提作季时可在确认地块后用 `season_label="未分作季"` 或先向用户确认）；`assignment_hint.recommended_action="use_existing"`。
  - **语义近似既有地块**（例如用户说“秦武兵地块”，库中已有“秦”）：`recommended_action="use_existing"`，将候选项填入 `candidate_plot_ids` 并在 `reason` 中说明理由；关键歧义可用 `AskUserQuestion` 请农户选择“合并到既有地块”或“另建新地块”。
  - **明确为新地块**：`recommended_action="create_new"`；未提地块名或暂无法判断则设为 `unassigned` 暂存，等待用户后续归档。
- **修改、补充或管理档案**：
  - 记录内事实补充/纠错用 `AgriRead` 定位 `record_id`/`event_id` 后走 `AgriPreview`（传 `intent="supplement"|"correct"`）+ `AgriCommit`。
  - 地块与作季的创建/改名/删除、待归属记录（`pending`）批量归入或清理、单条农事事件删除，必须调用受控工具 `AgriManage`（触发宿主审批确认），严禁绕过工具直接操作数据库。
- 关键歧义可用 `AskUserQuestion` 澄清；品种歧义先用 `$SKILL_DIR/tools/variety.py` 查本地候选。表单或选项发出后结束本轮，等待用户补充。

## 2. 提取并预览

仅按用户陈述及已核对来源填录事实，未提及的字段留空或省略。新建、修订或纳入参考资料时，调用 `AgriPreview` 取得当前 `preview_id`、核对内容、折算视图和校验结果。纯参考查询展示结果即可；用户要纳入记录时才生成对应草稿。

## 3. 邀请核对后结束本轮

告诉用户草稿尚未保存，引导在网页「待确认农事记录」卡核对原文、警告和重复项。用户可以在卡片上确认当前版本，或在对话中补充修订；更改事实后重新预览，等待核对新版。

## 4. 明确确认后保存

- **草稿卡**：点击「确认保存」后由网页直接保存当前版本，不再调用 `AgriCommit`。可用 `AgriRead` 查回执或记录。
- **对话**：用户核对后明确要求保存时，以当前 `preview_id` 调用 `AgriCommit`，等待宿主对这次调用的单独审批。`acknowledge_warnings` 或 `allow_duplicate` 仅在用户明确同意对应提示时设置。以保存回执为准；未收到回执时，先查询保存状态，再决定是否重试。
