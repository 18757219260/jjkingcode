---
name: agri-structed
description: 农事结构化：从水稻和小麦的口述、田间日志或附件提取农事记录，查询、补充或纠正已有记录，或核查地块作季的土壤、历史气象与品种资料。
when_to_use: 用户要记录、补充或纠正水稻和小麦农事，查询已有记录，或核查指定地块作季的土壤、历史气象和品种资料时使用。
allowed-tools: [AgriRead, AgriPreview, AgriCommit, AskUserQuestion, Read, Bash]
triggers: [/agri-structed, /agri]
---

# 农事事实结构化提取与两阶段记录

提取或修改记录时，先用 `Read` 查 `$SKILL_DIR/references/schema_and_mapping.md`。用户请求土壤、历史气象或品种参考时，查 `$SKILL_DIR/references/auxiliary_tools.md`。从技能资产目录读取资料，在当前项目目录保留任务输出。

## 1. 对齐上下文和意图

- **读取已有记录**：用 `AgriRead` 查询并回答；只读请求到此结束。
- **新建**：地块作季明确时直接提取；模糊时用 `AgriRead(action="context")` 查现有选项。不明归属可以暂存，按参考文档处理。
- **修改或补充**：用 `AgriRead(action="pending"|"records"|"record")` 定位草稿、`record_id` 或 `event_id`。补充传 `intent="supplement"`，纠错传 `intent="correct"`。
- 关键歧义可用 `AskUserQuestion` 澄清；品种歧义先用 `$SKILL_DIR/tools/variety.py` 查本地候选。表单或选项发出后结束本轮，等待用户补充。

## 2. 提取并预览

仅按用户陈述及已核对来源填录事实，未提及的字段留空或省略。新建、修订或纳入参考资料时，调用 `AgriPreview` 取得当前 `preview_id`、核对内容、折算视图和校验结果。纯参考查询展示结果即可；用户要纳入记录时才生成对应草稿。

## 3. 邀请核对后结束本轮

告诉用户草稿尚未保存，引导在网页「待确认农事记录」卡核对原文、警告和重复项。用户可以在卡片上确认当前版本，或在对话中补充修订；更改事实后重新预览，等待核对新版。

## 4. 明确确认后保存

- **草稿卡**：点击「确认保存」后由网页直接保存当前版本，不再调用 `AgriCommit`。可用 `AgriRead` 查回执或记录。
- **对话**：用户核对后明确要求保存时，以当前 `preview_id` 调用 `AgriCommit`，等待宿主对这次调用的单独审批。`acknowledge_warnings` 或 `allow_duplicate` 仅在用户明确同意对应提示时设置。以保存回执为准；未收到回执时，先查询保存状态，再决定是否重试。
