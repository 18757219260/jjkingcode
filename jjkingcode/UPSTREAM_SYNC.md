# slim-core 与农业应用的差异及选择性同步

> 以下为历史同步记录，不是当前CLI兼容承诺。2026-10-24的Web-only裁剪已退役CLI／REPL／终端UI／独立PTY和服务器本机录音；后续同步不重新引入这些产品入口。原生Agent、工具审批、Skill、后台runner及Web能力保留，当前边界见[Web迁移契约](web/MIGRATION.md)。历史案例和迁入依据仍保留在下文。

## 比较基线

- 来源仓库：`/home/joe/vscode/post_graduate/jjkingcode`，`slim-core`，`5686b2c`（2026-10-14）。
- 目标仓库：`/home/joe/vscode/post_graduate/agri_sturctred_note`，`master`，`097a5af`。
- 来源本地分支工作树干净，但没有 upstream 或本地 `origin/slim-core` 引用。本次以已有提交为准，未 fetch，也未重新验证远端状态。
- 比较对象是两边的 `jjkingcode/` 包。排除缓存、日志、凭据、媒体及数据库后，共同不同文件 24 个，仅目标有 12 个，仅来源有 0 个。

这是功能级移植，不是跨仓库 merge，也不是用来源目录覆盖目标目录。源仓库不修改；测试从目标包导入，不使用旁边仓库的已安装包。

## 本轮迁入项

| 功能 | 目标文件 | 迁入内容 |
|---|---|---|
| 包内兼容导出 | `__init__.py` | 从当前包的 `cli` 导出兼容命令，不依赖旧 `Agent/` 路径。 |
| Skill 输入容错 | `skill/tools.py` | 检查 name 类型；接受字符串、null、单字符串字段对象、字符串列表和数值参数；歧义输入返回明确错误。保留原中文参数及既有宏规则。 |
| Skill 输出收敛 | `skill/tools.py` | 优先返回最后一个 assistant 回答，而非整段执行转录；流式回退只收集 TextChunk，不返回 ThinkingChunk。 |
| 自定义模型上下文缓存 | `providers.py` | 兼容裸 ID、`custom/` 前缀和含厂商路径的 ID；分别缓存真实限额、成功但没有限额的结果和短期网络失败，避免每轮重复查询 `/models`。 |
| 工具结果长度 | `tool_registry.py` | 把会话配置传给已有 `get_context_limit()`，遵循用户设置的 context_window 和自定义模型限额。 |
| 无 ripgrep 搜索 | `tools/shell.py` | GNU grep 使用自身支持的递归/正则/二进制过滤参数；`-e` 保护以短横线开头的模式；区分没有匹配和执行错误。 |
| 延迟加载 | `optional/proactive.py`、`daemon/proactive_methods.py`、`daemon/server.py` | 可选调度和部分后台方法在实际使用时加载；保留既有开关、权限及注册行为。 |

`providers.py` 仅迁入上下文缓存相关代码。没有覆盖整个模型目录、Key 读取或路由实现。

## 保留与暂缓项

| 功能差异 | 处理与原因 |
|---|---|
| 本地 GLM 模型、成本/上下文条目、裸 provider 兼容、配置文件 Key 回退 | 保留目标行为，避免更新后现有模型连接失效。本轮不声称已联网核实模型可用性、价格或上下文规格。 |
| 来源新增 Requesty 网关 | 暂不迁入：当前农业流程没有接入需求，源网页也未完整配置该网关的 Key。新增注册不等于真实连接验收。 |
| WSL Windows 剪贴板 | 保留目标的 `/image` 兼容，不迁入来源删除该兼容层的改动。 |
| 通用 STT 的大小/时长限制及 local_files_only | 保留目标，不能因同步而恢复隐式云端转写或模型下载。农业网页仍使用独立的 Qwen ASR。 |
| 农事路由、附件、校对、草稿、追问、增量合并、确认及查询 | 保留目标完整闭环，来源不具有这些扩展。 |
| 聊天停止、并发提交保护、部分回答保留、会话切换保护 | 保留目标，不回退到来源的通用聊天行为。 |
| 中文农户界面、业务入口、输入法保护、Markdown 安全渲染 | 保留目标，不用通用编程助手首页及菜单替换。 |
| 来源的侧栏拖拽、主题切换 | 暂缓，不作为正确性修复混入当前农户界面。 |
| 网页 Key 持久化策略 | 有差异，本轮不修改既有聊天 Key 配置语义；DashScope 网页 Key 继续仅当前会话有效，不落盘。多用户部署应另行审查聊天凭据隔离。 |
| 根目录项目配置与依赖 | 保留农业项目和 uv workspace；不复制来源 setuptools 项目配置或全部可选依赖。本轮无新增运行依赖。 |
| 确认保存阶段事件 ID 变化 | 上游同步时保留，后续已单独修复前端 ID 透传，见本文末尾的闭环修复记录。 |

## 完整差异文件清单

下列路径相对于包目录；“迁入”仍指上述指定代码块，不代表整文件复制。

| 路径 | 处理 |
|---|---|
| `__init__.py` | 迁入包内导出修复 |
| `commands/config_cmd.py` | 保留本地 provider 用法与兼容；暂不加 Requesty 用法 |
| `commands/core.py` | 保留 WSL 剪贴板 |
| `daemon/methods.py` | 保留；差异仅 import 排版 |
| `daemon/proactive_methods.py` | 迁入延迟加载 |
| `daemon/server.py` | 迁入延迟加载 |
| `optional/proactive.py` | 迁入延迟加载 |
| `providers.py` | 仅迁入 custom 上下文缓存 |
| `skill/tools.py` | 迁入输入容错与最终回答 |
| `tool_registry.py` | 迁入上下文配置传递 |
| `tools/shell.py` | 迁入 grep 修复 |
| `voice/stt.py` | 保留目标有界、可禁止联网的 STT |
| `web/api.py` | 保留目标聊天/凭据/停止逻辑 |
| `web/chat.html` | 保留中文农业页面 |
| `web/server.py` | 保留农业路由、请求边界、首页与停止端点 |
| `web/static/js/approval.js` | 保留中文授权提示 |
| `web/static/js/auth.js` | 保留中文认证及依赖失败提示 |
| `web/static/js/chat.js` | 保留停止、发送与会话保护 |
| `web/static/js/init.js` | 保留输入法保护与农业初始化 |
| `web/static/js/settings.js` | 保留农业连接设置及独立 Qwen Key |
| `web/static/js/sidebar.js` | 保留草稿恢复与会话保护 |
| `web/static/js/tools.js` | 保留中文状态、安全构建与停止展示 |
| `web/static/js/util.js` | 保留中文时间及 Markdown 安全渲染 |
| `web/static/js/welcome.js` | 保留农户欢迎页 |

仅目标存在的 12 个文件：

- `agri/__init__.py`
- `agri/cloud_media.py`
- `agri/documents.py`
- `agri/extractor.py`
- `agri/media.py`
- `agri/models.py`
- `agri/service.py`
- `agri/store.py`
- `web/README.md`
- `web/agri_routes.py`
- `web/static/js/agri.js`
- `web/static/js/media.js`

这些农业代码保留不覆盖；`web/README.md` 仅增加此维护说明的链接。

## 测试与验收

测试精选并改编自来源的 Skill、custom 缓存、Grep 和工具上下文回归，不复制整个来源测试套件。新增测试使用目标包的公开调用边界、隔离文件/数据库以及模拟 provider 响应；来源旧 mock 中的通用 `.text` 对象改为实际事件类型，不放宽思考内容过滤。

- 同步前基线：原有 `tests/` 中 140 项测试全部通过，0 failed、0 skipped。
- 迁入过程：每组先用公开调用复现失败，再迁入对应修复并复跑；新增测试不把私有辅助函数当作主要验收边界。
- 最终定向回归：`tests/test_jjkingcode_upstream_*.py`，**48 passed、0 failed、9 skipped**。
- 最终完整套件：`.venv/bin/pytest tests/ -q`，**188 passed、0 failed、9 skipped**。原有 140 项全部通过，新增已执行回归 48 项；9 个跳过项均为 `rg is unavailable` 的 ripgrep 专用场景，当前环境的 GNU grep fallback 场景已通过，没有为验收联网安装工具。
- 测试使用独立临时 HOME/数据目录、`PYTHON_DOTENV_DISABLED=1` 并屏蔽真实 API 环境变量，实际导入目标包；模型 SDK 和 `/models` 元数据使用模拟响应。
- 真实 localhost 浏览器验收通过：实际注册/CSRF、聊天发送/停止、Markdown 危险链接与 HTML 防护、Qwen 独立密钥脱敏及会话隔离、取消云端同意不发送识别请求、同意后调用一次本地 ASR mock、校对保存、提交补充回答并重新解析、原事件合并、正式保存和新会话查询。
- 补充前后均为一个事件，补充阶段原 ID 不变，`2斤/亩` 换算为 `1 kg/亩`，用量追问消失；正式记录经查询 API 与临时 SQLite 核对一致。确认阶段既有 ID 问题不在此次修复范围内。
- `git diff --check`、改动范围及变更文件凭据扫描通过。8 个核心文件之外的农业代码、网页业务与安全逻辑、WSL 剪贴板、有界 STT 和根依赖配置未被覆盖；来源仓库仍为 `5686b2c` 且工作树干净。
- 浏览器证据：`/tmp/agri-browser-acceptance-i_hgn7qt/evidence/result.json` 及同目录 10 张截图；临时驱动 `/tmp/agri-browser-acceptance-20261014/acceptance.py`，服务已停止。临时文件不保证重启后保留，可用 `/run-skill-generator` 将已验收的启动/操作步骤固化为项目 Skill，此次未执行该扩展。
- 已查看关键截图。Linux 验收环境没有中文字体，截图中文呈方框；中文 DOM 标签和功能断言通过，但未完成正常中文字形的视觉验收。未修改产品字体或联网安装字体。

**边界：**本次不调用真实云端 API，不声称真实模型/ASR 连接、计费或识别质量已验证；不自动提交或推送。

## 2026-10-16：后续农事闭环修复

这部分是农业应用自身的后续改进，不是复制来源仓库的功能：

- `web/static/js/agri.js` 将服务端事件 ID 保存在对应卡片上，收集表单时在空事件过滤之后附回。重排、删除其他卡片或编辑当前事件不会丢 ID；新卡片不编造 ID，旧 ID 本身不算有意义的农事数据。
- 仅保留 ID，不把旧派生用量拷回表单。后端继续根据原始用量重算；已有 API 客户端如需保持事件身份，也应在编辑时传回现有 ID。
- Node DOM 回归覆盖 ID 收集、重排、删除后保存、空卡片、新事件及养分合并；服务回归覆盖施肥/灌溉编辑日期与用量后重算、确认及查询时 ID 保持。
- 将可复跑驱动保存为 `tests/browser_agri_acceptance.py`，不再依赖已消失的 `/tmp` 脚本；运行方法见 `web/README.md`。测试专用 child server 与外部模型模拟均在该脚本内，生产服务不增加测试入口。
- 最新完整测试：**192 passed、9 skipped**。真实本地浏览器通过 10 项检查，67 个请求，外部请求 0；同一事件从草稿、补充、人工编辑贯穿正式保存，API 与 SQLite 均核对 ID 和 `1 kg/亩` 一致，新会话可查历史。
- 本次浏览器证据：`/tmp/agri-browser-acceptance-20261016-rerun/result.json`、`01-supplement.png`、`02-confirmed.png`。已查看关键截图；系统仍缺少中文字体，未将字形视觉验收标为完成。
- 原有上游迁入改动和另行存在的 `compaction.py` 修改均保留；本轮不改独立仓库、不提交、不合并、不推送，不调用真实云端服务。
