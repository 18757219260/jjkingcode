# Web 现代化迁移契约

## 唯一运行路径

`python -m jjkingcode.web` → `web.__main__.main` → `web.asgi.start_server` → 单个 Uvicorn／FastAPI 进程；旧 CLI `--web` 与交互式 `/web` 已退役，不再作为启动入口。正常应用直接构造使用真实地图传输的 `GisService()`。

聊天 WebSocket 为 `/ws`，实时语音为 `/ws/speech`；两者分别校验身份与协议，不按首包内容混用。旧聊天 `/api/events` 不再作为并行传输实现提供。首页和 `/chat` 使用同一预构建 React 应用；不存在旧 HTML 回退。

Agent worker、工具审批、工作文件、输入快照、运行日志、工件登记和领域 Skill 继续复用原生服务。FastAPI 仅适配网络及生命周期，不新增任务调度器、模型调用链、农事草稿状态机或研究算法。

## 通用按需交互增量

- 扩展同一个 `AskUserQuestion`，不增加领域算法或第二套插件/调度框架。普通问题与 `form/form_file` 统一归一化、严格校验并持久化；业务填写不是工具权限审批，也不是农事正式保存确认。
- 新增 `web_user_interactions`，来源 owner/session/run/tool_call/Skill 和工具限制由服务端绑定。创建后原轮次结束，无长期挂起线程；合法回复原子登记交互消费、关联的新 WebRun 和公私用户消息，旧 v1–v3 请求格式不改，交互续接/原回复重试使用 v4。
- 前端仅在 MessageList 的既有交互区域增加通用卡片，使用同源 HTTP 提交与状态读取，沿用 WS/快照通知；不拼成普通 prompt 绕过校验。草稿只在当前身份的内存中，未知接收先核实再以原编号重试，不自动重复副作用，不恢复旧密钥或扩大 Skill 权限。
- 正常应用使用当前配置的真实模型供应商接口，地图与语音沿用各自的真实传输；缺少凭据或连接失败时报告真实错误，不用模拟结果替代。生产部署和功能联调均走 `python -m jjkingcode.web`，开发回归测试不能代替真实服务联调。
- 当前交互源码及生成协议已更新，正式 dist 未更新；升级时保持前后端版本匹配。未重新打包发行、重启现有服务或操作生产数据，既有发行结论和研究范围不变。

## LLM 预算、错误与两个可选网关

- 保留原生 provider／Agent／ToolDef 调用链，增加实际推理尝试的 SQLite 准入、预留与幂等结算；SDK 重试关闭，应用重试及内部兼容补发单独准入。主循环与 fanout 不再重复记账，辅助调用使用同一边界。预算范围仅 LLM，不包含 ASR、地图和其他服务费用。
- 会话用量按 owner/session 隔离、每日额度维持服务总量；旧每日 JSON 只作一次可校验导入且保留原件。默认每任务最多50次实际尝试。未完成／未知 usage 保留预留，历史清理与重启不归零；账本错误失败闭锁。费用估算与供应商账单不同，网关未知价格不能按0放行美元限额。
- HTTP 状态／SDK 错误码优先分类，认证／余额／无效请求不重复，暂时故障有界重试；流开始后中断不自动重播。熔断按供应商、端点和凭据作用域隔离，半开只允许一个探测。内部 `ToolOutcome` 保留执行状态，公开 `execute_tool -> str` 兼容，缓存与裁切不丢失失败语义，普通文件内容不参与控制判断。
- Requesty／Runcrate 复用 OpenAI-compatible adapter，固定端点，保留完整上游模型路径；凭据沿 owner-scoped repository 原子保存／清除。静态 `/api/models` 与显式受保护的 `/api/models/refresh` 区分；在线目录有界、按身份与凭据隔离缓存，能力缺失标未知，不把目录查询当作推理验收。
- 网页只增补现有模型设置、预算提示和工具失败状态，不重做布局，不增加学术检索或专项算法。新增负载已由 `protocol.py`／`export_protocol.py` 统一导出，并通过一致性、类型检查及生产候选构建；正式 dist 尚未替换。真实网关调用仍需自有配置与具体调用授权，不能用开发回归代替。

## 生产组合接线返修

本轮发布前对真实页面补验，不以孤立组件测试或旧候选产物代替当前源码：接回完整上传队列/恢复、相机与录音附件入口；将视觉隐藏的媒体凭据表单改为真实折叠入口，保持独立key且不改聊天模型。地图浮动工具栏保留，但去掉自动Esri授权、代写联网/资格同意与前端直接解析边界文件的旁路，复用已有BasemapControls、MapLocationControls、VectorImportPanel和版本引用。没有选择时不自动引用全部图层，所选范围导出仍保留来源/近似标记。

旧浏览器定位器改用实际会话行、当前农事指引导航、可见上传/队列管理及浮动工具栏；保留隐私、原输入重试、审批、owner/SHA和真实执行断言，不用强制点击隐藏表单或增大超时。无CRS TIFF的测试检查真实元数据与不猜坐标系提示，不再期待已过时的“第6步待接入”文案。最终版本需重新冻结源码、构建候选并完成矩阵后才能提升；之前失败及旧版本通过记录分别保留。

## 本地发行验收契约（第9步）

- 所有现代浏览器场景可通过 `--dist` 指定同一个候选目录；正式dist只在验收后提升，旧目录按release-id完整备份。不恢复独立PTY，`terminal`场景仅是退役边界与聊天命令回归。
- `tests/release_distribution_acceptance.py` 是显式运行的离线CLI，不由普通pytest自动重打包。它使用干净源码快照、现有setuptools backend与已安装依赖，构建wheel/sdist、验证安全成员与RECORD、从sdist离线重建并比较运行载荷，再实际安装两份wheel并通过localhost HTTP验收。包内dist须与候选字节一致，模块来源须在安装目标；不借仓库源码或editable路径通过。
- 分发沿用根名称/版本与研究依赖，不擅自裁剪根依赖。离线 `--no-index --no-deps --no-build-isolation` 不代表全新机器能自动满足依赖；具体依赖版本、包哈希与结果随发行记录保存。
- `dist/releases/<UTC-release-id>` 保存实际发行文件、SHA256与验收清单，`dist/backups/<同一id>/web-dist`保存提升前静态产物。平台专项、完整tests、离线浏览器、安装后烟测分别报告；缺失研究模块造成的全量收集失败不得隐藏或当作平台专项通过。
- 这里约定本地构建交付，不向外部发布、不操作真实数据库或重启现有服务。真实模型/ASR/高德与底图、独立控制点、远程COG/Range、任务聚合内存/输出/tmpfs额度及延期领域Skill仍不由本地发行验收证明。部署与匹配代码/数据回滚步骤见README“候选构建、发行与回滚”。

## 功能与验证对照

| 必须保留的能力 | 单一实现／边界 | 回归入口 |
| --- | --- | --- |
| 注册、登录、退出、Cookie、CSRF、Origin、body 限额 | `routers/auth.py`、`security.py`；保留多个 Set-Cookie、安全头和实际流大小限制 | `test_fastapi_web.py`、`test_agri_web.py`、既有缺陷回归 |
| 会话、文件夹、重命名、搜索、批量删除／导出 | `routers/sessions.py` 与现有 owner-scoped repository | `test_web_session_routes.py` 公共 HTTP 回归及真实浏览器会话切换／历史重载 |
| 模型、权限模式、工具 profile、连接配置 | `routers/chat.py` 与原生会话配置；网页秘密不进入持久浏览器存储 | `SettingsTab.test.tsx`、媒体／配置 Python 回归、农事浏览器场景 |
| 动态 Skill、手选执行及接受后恢复自动 | 原生 loader／executor；canonical metadata 决定领域入口，不导入未知 Skill 代码来发现元数据 | platform／agri 浏览器场景及 native bridge 回归 |
| 附件短显示与模型完整上下文分离 | UI 消息／私有 `model_content`；公共历史、导出、快照不调用模型历史投影 | `test_web_message_contract.py`、contract 浏览器场景（含重启） |
| 原始 prompt、幂等、发送失败草稿与 HTTP 回退 | Zustand outbox、原编号手动重试、只读快照轮询；不自动重放未知副作用 | `useChatStore.test.ts`、contract 浏览器场景 |
| WS 原子快照、游标、缺口、换实例、终态 | `protocol.py`／`asgi_bridge.py`；连接／用户／会话代次分离；迟到 HTTP 快照不能覆盖恢复的 live 实例 | `test_web_protocol.py`、`test_fastapi_web.py`、store／reducer 回归 |
| 审批、拒绝、停止、后台执行和重启边界 | 原生请求身份及 run 身份；断开聊天连接只退订；重启标记中断，不重放 | Python 权限／协议回归；agri／workspace 浏览器场景 |
| 文件查看、新建、SHA 条件保存、草稿保护 | 原生 Workspace；运行／停止未确认只读；显式输入选择与路径安全 | 文件／工作区 Python 回归、`useFileStore.test.ts`、workspace 浏览器场景 |
| 实时 stdout／stderr、脱敏、限额、退出码、取消 | 原生 Bash／RunLog；非零退出为失败，确认停止后才报告取消 | execution／workspace Python 回归及 workspace 浏览器场景 |
| 原始输入快照重试、手动发布、不可变工件 | 新 run／新审批；旧输入不能被后来编辑覆盖；真实 artifact_id 才能预览 | workspace／platform 浏览器场景及 owner／快照 Python 回归 |
| ECharts 5.6.0、数值表、单纵轴、图例、主题、缩放、PNG | npm 固定版本；React mount/update/dispose 与 ResizeObserver；配色跟随系列身份 | 真实 ECharts 引擎 `chartOptions.test.ts`；platform 的实际 Canvas、拖拽、卸载／重挂载及下载 |
| Leaflet 1.9.4、WGS84、属性安全、离线图层、临时选区 | npm 固定版本；remove／事件解绑／invalidateSize；三点多边形必须恰为闭合四点 | platform 的真实地图、无在线 tile、属性字面量、绘制去重、卸载和导出 |
| 安全 Markdown、代码字符、HTML 工件隔离 | React Markdown／GFM 不启用 raw HTML 或外链图片自动请求；HTML 继续后端清洗、CSP、sandbox | `MarkdownContent.test.tsx` 对每个攻击前缀真实渲染；contract／platform 浏览器场景 |
| 附件、显式录音、云端同意、校对、撤销、并发编辑保护 | 原媒体服务与分会话 store；上传不等于同意外发，校对不等于正式保存 | 媒体 Python／React 回归及 agri 浏览器场景 |
| 农事查询、上下文、预览、确认、保存后刷新 | `agri-structed`统一Skill与原SQLite事务／单位／事件ID契约；不强加给其他Skill | agri 浏览器场景（真实本地辅助脚本、斤转 kg、拒绝／确认及 SQLite 读取） |
| 单 Python 进程生产与发行资源完整性 | 预构建 dist、固定版本及许可证检查；Python 打包不运行 npm，不自动发现研究包 | `test_web_distribution.py`、`test_web_entrypoint.py`、离线 wheel／sdist 重建和解包 HTTP 验收 |

四个既有浏览器命令 `browser_agri_acceptance.py`、`browser_platform_acceptance.py`、`browser_workspace_acceptance.py`、`browser_web_contract_acceptance.py` 均保留，转发到现代 UI 的等价场景，而不是继续依赖 `window.app` 或维护另一套网页。

## 退役与保留

- 移除：旧 socket HTTP／WS 帧解析、内嵌终端 HTML、`chat.html`、Marked、15 个 Prototype JS、旧平台 CSS，以及仅旧页面使用的 ECharts／Leaflet 运行副本及图片。
- 保留：Python CLI 薄入口、原 SQLAlchemy／SQLite 内容、附件、Skill 安装、运行目录和已发布工件；ECharts／Leaflet 许可证不作为旧页面代码误删。
- 运行资源就绪只由真实 `dist/build-info.json` 和存在的构建文件判断；旧 vendor 文件即使仍被手工放回，也不能冒充新工作台就绪。
- 旧资源与未知 API／asset 返回404，缺少整个工作台构建返回503，不用 index.html 或旧页面伪装成功。

## 验收与部署边界

浏览器驱动使用真实 Uvicorn、React、原生工具、SQLite、本地 ECharts／Leaflet，仅 provider 和云 ASR 使用离线替身。每个场景记录运行前后源码／构建 SHA-256、请求／错误计数、截图及 `result.json`；来源变化会判为失败。

真实云端计费、语音识别质量、付费模型输出和研究结论不属于这些离线测试的通过声明。第一版仍仅面向本人／可信课题组，本机 Python／Bash 不是不可信多租户沙箱；不接入未经用户审查的预测、模拟或优化试验。

## 语音、上传与会话文件的增量建设

- 实时语音与分块队列已分别进行离线真实浏览器验收：麦克风／PCM／WS／文件字节与数据库真实，应用模型／ASR提供者替身；不把这些结果当真实云连接或识别质量。
- 第3步会话目录、双目录浏览、版本引用及原输入重试已完成离线验收（2026-10-23）：后端定向116项、前端128项、类型／协议及生产构建通过；files15、speech15、uploads16、agri26、platform23、workspace41项浏览器检查通过，更新后的contract连续两次各13项通过。各次源码／构建未变，外部请求／页面／服务端错误均为0；不把定向结果当全量pytest或真实云验收。
- 验收fixture使用临时HOME和临时项目cwd，防止误发现仓库真实Skill；保留原安装和业务断言。手机截图等待动画及弹窗边界稳定。旧contract直接设置隐藏input时一次未出现上传队列，触发根因未证实；当前改走可见按钮／Playwright文件选择器并保存change/input/queue诊断，连续通过不等于生产缺陷根因已修复。全量pytest之前曾因`tests_once.evaluation`缺失而收集失败，本轮未恢复研究文件或跳过该断言。
- 新任务使用 `platform/sessions/{uid}/{sid}/skill_outputs/{run_id}`，输入版本与新工件分列 `skill_inputs`／`artifacts`。`workspace_layout`对旧行默认`legacy`，工件存储版本保存在服务端元数据，公开接口不暴露内部存储名。
- 旧 `platform/workspaces`、平铺工件和原媒体附件不搬移／删改；界面通过逻辑命名空间聚合。新输入使用只读文件权限和SHA-256验证，这不是对可信Bash的OS隔离保证。
- **降级限制**：支持旧布局不代表旧版本能够读新会话布局。降级到不认识`workspace_layout`／新工件存储版本的版本，无法直接读取新创建的结果；需要保留匹配代码与完整数据备份，不靠只还原server.py或移动几个文件修补。没有执行自动降级或数据搬运。
- 仍不新增面积／NDVI／产量等原生算法工具；此类简单计算由Agent在任务中生成代码，专项Skill在平台完成后开发。

## 多标签与声明式可视化的增量建设（第4步）

- 第4步代码与离线验收完成（2026-10-23）：后端定向6文件75项、前端141项、类型／11份生成契约检查、生产构建通过；preview19、platform23、workspace41、files15、contract13、speech15、uploads16、agri26项真实浏览器检查通过。各次204项源码／构建hash未变，外部请求／页面／服务端错误均0；主代理已查看实际地图、图表和手机全屏截图。大chunk告警未消除，不冒称全量pytest、真实联网或科学算法已验收。
- 沿用`openArtifact`、`PublishArtifact`、工作文件条件发布和原工件下载；增加最多10个资产预览标签、类型分发及数据资产授权预览。工件REST预览保留旧`artifact`投影，增加统一`asset`；旧chart可选标签省略语义保留。新schema由Python生成，不维护手写漂移副本。
- 增量表`web_artifact_resources`存放`.viz`依赖元数据，资源字节与所属会话工件并列，owner通过父工件/run/session校验；`Artifact.resources`使用ORM删除级联，不依赖本项目未启用的SQLite外键级联。旧工件、旧布局和原附件不搬移、不重写，也没有批量物理清理用户旧文件。
- `.viz`原字节/SHA不变，单独记录依赖包摘要与内部编译清单；依赖变化产生新工件ID，完整父/子记录事务登记。资源不作为顶级结果占用50项名额；失败/迟到取消仅清本次新文件。预览/资源接口不暴露内部路径，不接任意URL或递归引用。
- PDF只提供按页文字（不是原始视觉版式或OCR），XLSX本地只读表格/公式字面量；复用现有受限worker，每服务进程最多2个。解析缺依赖/加密/超限/繁忙时明确下载降级，不安装解析库或上传云端。
- `.viz`渲染复用ECharts/Leaflet，标签切换释放实例/请求并保留有界展示状态。在线provider与TIFF切片尚未接入，相关控件禁用并提示第5/6步；目前`.viz`聊天引用只传原声明，不隐式外发依赖，不改变既有文件引用/run request契约。
- 浏览器fixture显式展开默认折叠要素表后检查文字；手机全屏检查完成后恢复桌面并等待原会话侧栏，再做owner隔离，不删除授权断言、不调大超时。原第3步contract直接隐藏input偶发未排队的未证实根因记录仍保留，不把本轮通过称作该生产根因修复。
- **降级限制**：第3步版本可读取其认识的原文件，但不支持新`.viz`viewer、依赖清单/资源路由；更旧版本还不认识会话布局。回滚必须保留匹配的代码、dist、数据库和全部资源备份，不单独拼回旧页面或丢弃资源表。

## 地图输入与矢量导入的增量建设（第5步，进行中）

- 独立“地图”入口复用Leaflet，按身份/会话保存有界内存草稿；WGS84坐标定位、绘制、显式要素选择及地图引用不依赖在线provider，不自动发给Agent。
- 新增`web_map_packets`索引（ORM名`MapPacket`）及现有资料资产承载的两份只读输入；packet/AOI资产与索引同事务登记，request_key幂等。旧会话/任务/工件不搬移或重写，没有执行物理清理旧文件。
- prompt增加可选map_context并进入HTTP/WS/outbox；有地图为v3 run请求，无地图维持v1/v2原样。原输入重试恢复原地图版本，旧审批与密钥不恢复。旧版本不认识v3地图请求，降级不能承诺可重试它们，须保留配套代码/dist/数据库/输入资产备份。
- 公共工具事件与历史对托管输入的Read/Grep/Glob采用静态投影，私有模型历史保持真实；普通run工作文件行为保留。此措施不是通用数据防泄漏或执行沙箱，可信Bash/Agent仍可能主动输出信息。
- 矢量导入只接受本人资产ID+SHA，复用双目录浏览器选择，与聊天引用独立；可信有界worker解析GeoJSON/KML/GPX/SHP，ZIP与CRS/拓扑均有额度和拒绝策略。结果只加入本地显示图层，不默认全选、不创建任务；原件保留，旧bbox/CRS和扩展成员不沿用。
- 前一批（2026-10-24）最小GIS可选依赖尚未安装：官方PyPI连接重置，未下载/安装包。真实SHP/UTM转换用例因此跳过且当时未验收；缺库的转换/多边形引用不可跳过校验。XML点与GeoJSON点线可以使用已有运行依赖独立验收，不用它们代替全部GIS通过。2026-10-25用户安装后的状态见本节后续记录。
- 本轮分开运行的后端定向结果为21通过/1依赖跳过（vector）、17通过（map/private views）、56通过（session/message/protocol）、16通过（FastAPI）；前端23文件161项、类型检查、15份生成契约检查及生产构建通过。首轮独立地图测试暴露fixture未显式导入，已补齐；新增测试中的422预期按既有全局验证错误400契约校正并精确校验错误类型。未以这些定向结果称全量pytest通过；先前组合长跑超时根因仍未证实。
- maps17、preview19、files15、platform23项真实浏览器检查通过，各次源码/构建hash未变，外部请求/页面/服务端错误均0；已查看真实桌面Leaflet画布与390px手机截图。坐标定位由renderer应用后按revision确认，迟到确认不清新请求，返回会话保留后续平移视口。拖拽新增断言最初未触发位移；改为空白区域起拖、等待真实可交互并记录down/move/up及pane从(0,0)到(63,42)的位移后通过，未弱化视口变化/跨会话恢复断言、不提高超时。原触发中断位置尚未完整确定，不把测试触发调整宣称为一般地图拖拽产品缺陷的根因修复。大chunk与useUploadStore动态/静态导入并存告警仍在。
- 在线增量（2026-10-24）：新增`gis_providers`单一registry及会话内存配置；天地图矢量/影像、OSM、Esri接入Leaflet受限瓦片通道，官方高德SDK仍明确待接入，不走无Key裸瓦片。未增加GIS凭据表、环境Key自动继承或第二套Agent配置库；GIS Key不混入原模型/语音凭据。`/api/map-providers`只报告状态，默认不联网；启用须网络与资格双确认，每次配置换revision，授权一小时，退出/删除/批量删除/关闭清除。
- 专用HTTPS worker仅从registry构造host/path/参数：公共IP检查、sockaddr固定、原域名TLS/SNI、拒绝重定向/压缩响应/环境代理，最多4并发、12秒墙钟/5秒CPU/192MiB。受管单文件原子缓存默认64MiB/4096项，预留后出站，owner/凭据revision隔离；遵守缓存头，OSM无头保留7天，不挤掉新鲜条目以绕过预算。条件重新验证尚未实现，OSM遇到需要no-cache/零有效期等情形会明确暂停，不称支持ETag。前端底图/注记合计2并发，无自动重试或换源；切源/关闭释放请求和对象URL。
- 控件默认折叠，地图画布优先；保存配置不启用来源。`.viz`只声明期望底图，仍需用户在同一控件明确授权，不因打开文件自动外发视口；WMS/XYZ自定义provider仍未开放。普通Read/Bash/工件执行及所有地图包请求语义不变。Key仍只在所属会话服务端内存，不宣称内存安全擦除或OS沙箱；原已交付字节不能收回。
- 本轮前端25文件173项、typecheck、17份生成契约及生产build通过；新增GIS后端27项通过（含真实受限worker在DNS前拒绝未知目标），相关回归分开运行85通过/1依赖跳过。GIS13、maps17、preview19、files15项真实浏览器检查通过，各次源码/构建hash未变，外部请求/页面/服务端错误均0。仅GIS上游换为明确的合成网格PNG，真实Leaflet/blob解码/授权/缓存/限流/owner隔离均实际运行，**不是实际OSM/天地图/Esri已连通**。队列测试曾错误复用同一Response导致body重复消费，已改每请求独立Response；原生details在jsdom不反映浏览器布局，单测验证open状态，隐藏/展开可见性移交真实浏览器，不删除该断言。构建大chunk/混合导入告警与先前组合长跑超时未证实根因记录均保留。
- 搜索/定位增量（2026-10-25）：新增同源`GET/POST /api/map-search/{sid}`，元数据不出站，每次搜索必须显式提交/双确认/联系信息；只向管理员注册的Nominatim兼容域名发送地名，不附带视口/设备坐标，不混用地图或模型密钥。管理员可通过`JJKINGCODE_GEOCODER_HOST`关闭/切换域名并重启，无需更新软件；客户端不能自报任意URL。共享原受限HTTPS worker，JSON最多64KiB/5结果，未知/非法坐标整次拒绝；应用级单路、完成后至少再间隔1秒，429共享冷却，不自动补全/重试。私有会话内存缓存最多256项，遵守缓存头/最长24小时，退出/删除/关闭清除并使处理中结果失效。
- 设备位置仅显式同意/点击后向浏览器请求，先核对坐标/报告accuracy再使用；权限拒绝/不可用/超时不重试。取消/换身份/会话/卸载后丢弃迟到回调，不保证撤回已发请求或权限弹窗。最近来源仅在会话内存草稿保存；同中心的明确视口引用可标注近似/设备精度，不向绘制几何套用精度，也未变更v3地图包和原快照重试。搜索/定位不创建图层、任务或消息；已启用底图时移动视口仍会经代理共享瓦片坐标。
- 本批前端26文件184项、typecheck、19份生成契约与生产build通过；搜索/GIS后端53项、兼容回归85通过/1真实SHP/UTM依赖跳过。GIS18、maps17、preview19、files15项真实浏览器检查通过（69项/553请求），各次源码/构建hash未变，外部/页面/服务端错误均0；已查看桌面来源/精度核对与390px手机控件截图。仅瓦片/地名上游及浏览器设备坐标用离线替身，实际UI/地图/授权/缓存/原生流程真实，不是实际搜索服务连通或定位精度验收。新单测多余的Testing Library `exact`类型选项导致一次typecheck失败，移除后保留精确名称匹配并通过；截图仅增加控件滚动以避免拍到快照区，未改断言/超时。大chunk告警和早先未证实的长跑超时记录仍保留，不称全量pytest通过。
- 高德适配增量（2026-10-25）：接入官方JSAPI2 renderer、单独公开Web Key授权、owner/revision校验的launch与只读安全密钥代理。代理仅固定`v3/log/init`/`v4/map/styles`两个目标，使用原受限HTTPS worker；不开放通用WebService/裸瓦片，客户端不能传jscode或任意目标。上游只收128KiB以内有界JSON，检查秘密回显和鉴权失败后重建受限JSONP/JSON，不执行上游脚本。Key/会话/授权修订不能安全热切换时要求先保存草稿再手动刷新，不自动刷新或混用Key。SDK在当前页面执行，其自行资源请求不受Leaflet瓦片并发/缓存队列控制；销毁实例不等于卸载第三方全局脚本或撤回公开Key。
- 两个renderer共享WGS84绘制语义；GCJ02只近似显示/点击反变换，不改变原件或v3协议。数值参考来自公开实现README，不是独立控制点。切回本地后近似标记丢失已由单测先FAIL复现并修复：未完成点、完成几何、保存图层、导出及声明重导入保留标记，不能仅按当前底图推断精度。浏览器首跑已通过模拟SDK/JSONP/绘制导出/不可变地图包链路，但整体因新增引用主动切到对话后手机未切回工作台而FAIL；测试现用真实导航返回工作台，保留原断言/超时，最终结果另记，不宣称原失败是地图产品根因。
- 隔离修正：发现自定义`_load_dotenv_safe`未遵守禁用开关，现`PYTHON_DOTENV_DISABLED`为真时在任何路径探测之前返回，force不能绕过。初次测试是否实际读到.env未确认，未为核对而查看真实.env；该次结果不作为隔离验收。后续已在env -i、Python -I、新空cwd、临时HOME/USERPROFILE/XDG、禁dotenv/插件条件重跑后端168通过/1真实SHP依赖跳过；最新前端29文件210项与类型检查通过。权限被拒的一次build未执行、未绕过；用户重新授权后本地构建通过。最终真实应用浏览器GIS22、maps17、preview19、files15项通过（73项/561请求），各次source/dist前后hash未变，外部/页面/服务端错误均0；已查看桌面适配器与390px手机截图。高德SDK接口/画布为自写离线替身，瓦片/搜索也是合成响应，不称真实官方SDK验证或独立控制点套合；近似标记跨底图和新不可变引用的实际UI回归已通过。颜色校验发现原高亮橙深色亮度越界，最小调整到`#ea6734`后与蓝色在明暗surface全部PASS；属性表和虚线辅助仍保留。
- 真实工程核查（2026-10-25）：用户要求后续高德验收不用离线mock代替真实服务。已确认正常ASGI入口默认`GisService()`→`fetch_amap`，官方SDK加载在生产前端，替身仅由`tests/`启动器显式注入；不需要关闭mock的生产开关。按官方事件文档移除无公开接口保证的`map.resize()`调用，使用`resizeEnable`/`resize`事件；`setBounds`改用公开三参数，新增`complete`资源加载状态，实例构造不再被当作资源已可用。真实Key尚未配置，因此不宣称本次已完成官方SDK联调；先前73项浏览器结果仍只是当时的离线回归记录。同步修正已退役CLI残留启动命令为`python -m jjkingcode.web`。三项GIS依赖已由用户自行安装，元数据为pyshp 2.4.2、pyproj 3.7.1、shapely 2.1.2；首次真实SHP补验/typecheck/build委派被工具权限分类器阻止，未执行、未绕过。用户切回手动后原跳过用例已真实补跑1 passed、0 skipped（SHP点/PRJ/UTM→WGS84/GBK及缺失CRS拒绝）；最新typecheck与生产build通过，dist已更新，仍有上传store混合导入及大chunk告警。本轮未运行高德mock、未调用真实地图服务；不能沿用旧离线结果宣称本次官方SDK已联通。未扩大到研究依赖或领域算法。
- **未完成项保留**：官方高德SDK真实联网/自有凭据联调与GCJ02独立控制点套合，其他真实底图/搜索/设备精度及天地图/Esri资格/额度核验；自定义XYZ/WMS未接入；SHP/非WGS84/多边形所需三项依赖已安装，真实SHP点/UTM/GBK用例已补验，其他实际数据与多边形/更多CRS兼容仍需覆盖。用户允许高德专用公开Web Key仅是单独例外，安全密钥/模型/语音秘密不通过地图接口交付SDK。第6至9步及后续领域Skill未删改，不新增面积/NDVI原生算法工具。

## 第6步：通用GeoTIFF元数据、瓦片与像元查询（代码已接入）

- 本地已发布工件、不可变`.viz`资源及上传资料都可按owner和SHA查询GeoTIFF真实元数据；元数据在受限临时进程中由Rasterio读取，未启用依赖时明确返回不可用，不用文件签名/声明伪造空间信息。
- `/api/{artifacts|data-assets}/{id}/raster-info`及工件资源子路由提供尺寸、波段、dtype、色彩解释、单位、scale/offset、NoData、原生CRS/bounds/transform及可转换时的WGS84 bounds。瓦片路由为`raster-tiles/{z}/{x}/{y}.png`，点查路由为`raster-point?longitude=&latitude=`；三类资产均逐次核对owner和sha256，资源同时核对父工件。
- Rasterio worker仅处理本地GTiff，不接受VRT、远程协议或客户端路径；限制源文件512MiB、250M像元、64波段，子进程最多1GiB虚拟内存、15秒CPU/20秒墙钟、最多2个并发GIS worker。瓦片为256×256 EPSG:3857 XYZ，使用nearest重采样；singleband使用明确range及viridis/RdYlGn/terrain/hot/gray；RGB整数波段按数据类型全范围显示，不对浮点RGB臆造拉伸。点查从WGS84转换至栅格CRS，返回每波段原始值及scale/offset物理值，NoData与范围外明确区分。
- 512MiB owner/asset/revision隔离的只读输入缓存、64MiB瓦片缓存仅驻留临时目录，应用退出时清理；缓存响应不替代资产owner/SHA检查。无CRS的文件可查看元数据，但不会猜坐标系或提供瓦片/像元结果。
- 普通TIFF预览和`.viz`栅格图层可在Leaflet中显示瓦片、设置透明度/图层可见性并查询像元；高德SDK当前仍只显示元数据，不叠加栅格瓦片。Rasterio为`agent-web-raster`可选依赖，不随普通聊天安装。
- 定向验证：`tests/test_raster.py` 4项通过、0跳过（真实Rasterio GeoTIFF执行）；前端RasterInfoPanel/RasterAssetViewer 6项通过，TypeScript检查通过。2026-10-25真实浏览器Raster场景另有7项通过、63个同源请求、外部/页面/服务端错误均为0，源码/构建哈希不变；用临时合成GeoTIFF实际执行Leaflet瓦片与像元查询。没有启用在线底图或真实云服务；不代表任意生产影像、CRS或Bubblewrap隔离都已验收。

## 第8步：Bubblewrap执行隔离（本机运行场景已验证，安全评估未完成）

- 默认`JJKINGCODE_EXECUTION_MODE=trusted`，维持现有本机Python/Bash执行并明确不是OS沙箱。管理员可设置`JJKINGCODE_EXECUTION_MODE=bwrap`；需本地Bubblewrap、`prlimit`和可用的非root user namespace。未配置或user namespace受限时明确失败，不回退宿主执行，不自动安装任何软件。
- Bubblewrap通过user/PID/IPC/UTS/network namespaces、`--die-with-parent`和新session运行命令；只挂载只读系统运行时及批准的输入/Skill根、当前run工作区可写，`inputs/`只读，清空继承环境变量并把HOME限制到run目录。执行进程看不到宿主home的未授权文件；这是一人/可信课题组的轻量本机边界，不声称抵抗宿主内核漏洞或多租户攻击。
- 默认`--unshare-net`无外网；通过`prlimit`限制每进程CPU/地址空间、单文件大小、打开文件数与用户进程数，**不是整个任务的总内存/输出配额**。tmpfs未设置应用级总容量上限；本机bwrap不支持`--size`，没有添加无效参数或自动修改系统权限。任务聚合资源限制仍须管理员委派cgroup等系统能力，尚未实现。取消杀Bubblewrap进程组并依赖PID namespace与die-with-parent清理后代；停止未确认仍记录`termination_confirmed=false`。依赖runtime来自主机的只读挂载，不下载镜像、不传递服务端密钥。
- 通用shell输出/取消生命周期、本机trusted模式、HTML iframe sandbox与GIS解析worker保留；Bubblewrap为唯一可选代码执行namespace适配器。当前环境已安装bwrap并实际运行`tests/test_bwrap_runner.py`：8项通过，其中2项真实调用bwrap验证工作区写入/输入只读、宿主临时路径不可见、网络namespace不同及取消回收；外部网络请求为0。这不是沙箱逃逸、多租户隔离或所有宿主环境的安全认证。

## 第9步：回归与交付状态（尚未全部完成）

- 最新协议生成`--check`通过；定向Rasterio真实GeoTIFF后端4项通过/0跳过（真实Rasterio worker执行），Bubblewrap边界测试8项通过（6 fake argv/状态，2项真实bwrap），宿主platform执行6项、Workspace运行时11项通过。前端RasterInfoPanel/RasterAssetViewer/SettingsTab定向测试通过、Vitest全套34文件/230项通过，TypeScript类型检查通过。
- 临时输出目录生产构建通过，最新Bubblewrap前端产物写至`/tmp/jjkingcode-bwrap-final.UHEm9W`，没有覆盖已有被`.gitignore`忽略的`jjkingcode/web/dist`；该临时产物不是当前部署dist的更新。
- `pytest tests/ -W error::pytest.PytestUnhandledThreadExceptionWarning`未能通过收集：报告852个收集项和1个`tests/test_skill_evaluation.py`收集错误，根因是缺失`tests_once`。没有恢复研究目录、删除断言或跳过该测试，因此不能称全量后端回归通过。
- 栅格真实浏览器端到端验收脚本：`.venv/bin/python tests/browser_modern_acceptance.py --scenario raster`。2026-10-25用户运行结果PASS：7项检查，63个同源请求，外部请求/页面错误/服务端错误均为0，验收期间源码与dist哈希未变；使用临时合成GeoTIFF，真实React/Leaflet/SQLite/Rasterio worker执行创建发布、PNG瓦片读取及点查原值7/物理值15。没有启用在线底图或外部服务；不代表任意生产影像、CRS或Bubblewrap隔离都已验收。

## 审核返修（2026-10-26）

- Bubblewrap同时映射`/workspace`和当前run原绝对路径，以兼容原生文件工具与Agent生成的绝对脚本路径；两个入口的`inputs/`都只读，不做shell文本替换、不额外挂载宿主Home。
- 上传TIFF预览从文档8MiB预算中分离，只读签名来决定viewer类型；真实元数据仍由独立Rasterio worker核验，PDF等格式继续保留原8MiB预算，owner/SHA与无效签名拒绝不变。
- 纯栅格`.viz`首次显示等待可见源的真实WGS84范围，合并有效范围后定位；保存中心、声明center/bounds优先，绘制草稿不遮蔽声明视野，失败/未知范围不猜测。显式刷新重新安装当前瓦片层，并使用客户端`reload`请求标识避免同URL复用；资产SHA、渲染参数、后端瓦片缓存键和视口不变，同时释放旧点查请求并清理栅格加载错误。
- 删除无调用点的`run_raster_info_worker`及无用入口，统一GTiff尺寸/波段/像元预算校验；主栅格worker继续复用原并发/超时/owner/版本边界。
- 资源限制的未完成项保留：`prlimit`不是进程树聚合内存/输出配额，tmpfs总容量未受应用级约束。本机bwrap没有`--size`，没有加无效选项或修改系统权限来伪装实现；API提示与README已明确该边界。
- 定向验证：真实Bubblewrap路径/隔离回归9项通过；预览HTTP回归14项通过（含大TIFF、错误SHA、跨用户、无效TIFF和大PDF预算）；发布/冻结与原生执行回归36项通过。新定位与刷新组件用例均先复现失败再通过，实际浏览器验证与最新构建结果另记。

## 升级与回滚

部署时先停止旧 Web 进程，再备份用户的 Web SQLite、农事 SQLite、附件与运行目录，整套更换匹配的 Python 发行包和预构建 dist。不要同时运行两个版本并指向相同生产数据。

切换不删除用户数据、不破坏性清理旧表，也不自动重放未结束任务。回滚应使用匹配的完整代码／前端发行版本，并核对数据兼容性；不要仅把旧 `server.py` 或一页旧 HTML 拼回新版本。该源码不再提供旧网络栈的生产兼容开关。
