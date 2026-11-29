# 农业科研 Agent 工作台

## 通用按需交互

扩展原生 `AskUserQuestion`，不增加领域算法工具或第二套任务调度。正常应用通过当前配置的真实模型供应商 API 推理，由模型按需调用工具；缺少凭据、接口不可达或服务调用失败时报告错误，不返回模拟结果。

使用 `python -m jjkingcode.web` 启动，在网页连接设置中选择实际供应商、模型及相应凭据。地图和语音使用各自的配置与授权；配置聊天模型密钥不会自动开启云语音。部署前运行协议检查和生产构建，保持前后端版本匹配。构建会把协议指纹写入 `dist/build-info.json`；首页与 `/chat` 对照当前后端协议，缺少或不匹配时返回503并提示重新构建，不静默提供旧页面。

- 是否提问由模型根据当前事实与 Skill 规范决定；信息齐全时直接执行，普通回复不自动创建表单。提问不等于授权执行或确认业务记录。
- 保留 `question/options/allow_freetext`；可使用 version=1 的 `form`，或当前 run 内相对路径 `form_file`（UTF-8 JSON，直接为 form 或 `{ "form": ... }`）。不接受宿主绝对路径、链接、任意 URL 或可执行 HTML/JS。
- 通用字段为 text、textarea、number、date、select、radio、checkbox、multiselect；服务端验证类型、必填、枚举、数值/长度范围和声明式日期跨度。布尔值必须为真实 boolean，不能用字符串 `"false"`。声明最多32字段/200选项/64KiB，回复最多32KiB。
- `multiselect` 使用 `options[{label,value}]`，回复为稳定 value 的字符串数组，保留选择顺序；`min_selected`／`max_selected` 声明选择数量，`required` 将有效下限提高到至少1。前端反馈数量边界，服务端验证候选值、重复值与数量，校验通过后才接受关联运行。
- `form.submit_label` 可定制提交文案，省略时保留“提交参数并继续”。参数编辑、单选决策和多选共用现有交互；确认意向可用只读 `description` 加 `radio` 表达，后续执行沿用平台权限策略。
- 创建交互后工具立即返回真实 interaction_id 收据，运行时结束本轮。后续未执行工具有明确结果，不能继续产生副作用；没有常驻等待输入的执行线程。
- `GET /api/interactions/{id}` 仅所属用户可读；`POST /api/interactions/{id}/responses` 接受 action=submit/cancel、version=1、原 schema_sha256、request_key 与 values。身份、来源 run/Skill 与执行权限由服务端绑定，不能由模型或浏览器自报。
- 合法提交与回复快照、新原生 WebRun、用户消息公私投影原子接受。相同编号/输入重放相同回执，冲突409；取消不调用模型。响应丢失时先查询 status、response_request_key 和 response_run_id，再决定是否以原编号核实重试。
- 回复启动关联来源的新轮次，不是补写原 tool_call 的答案或恢复旧脚本程序计数器。使用冻结的声明、已确认参数与原受管输入；重试版本4不再次消费表单。来源 Skill 定义变化、过期、取消或被新任务替代的交互不能继续提交。
- 页面刷新依赖服务器交互记录/快照，服务重启不自动重放旧执行线程；来源已中断的交互失效，来源正常结束的待答交互可继续处理。公开会话历史保留摘要，完整回复只进入私有模型正文和 owner 可读详情。

以下为工具参数示例：

```json
{
  "question": "请补充尚未确定的检查参数。",
  "form": {
    "version": 1,
    "title": "检查参数",
    "fields": [
      {"name": "scope", "label": "检查范围", "type": "select", "required": true,
       "options": [{"label": "全部行", "value": "all"}, {"label": "前100行", "value": "first_100"}]},
      {"name": "report", "label": "生成报告", "type": "checkbox", "default": false}
    ]
  }
}
```

多选声明示例：

```json
{
  "question": "请选择本次处理的演示样例。",
  "form": {
    "version": 1,
    "title": "演示选择",
    "submit_label": "确认所选样例",
    "fields": [
      {"name": "samples", "label": "样例", "type": "multiselect", "required": true,
       "min_selected": 1, "max_selected": 2,
       "options": [{"label": "样例 A", "value": "sample_a"},
                   {"label": "样例 B", "value": "sample_b"},
                   {"label": "样例 C", "value": "sample_c"}]}
    ]
  }
}
```

例如选择 B、A，提交的 `values` 为 `{"samples":["sample_b","sample_a"]}`；显示文案与实际值分别承担阅读和执行参数职责。

## 成果发布与分组

原生 `PublishArtifact` 保留单文件 `{file_path,title?}`，也可一次提交1至20项 `items`。每项代表任务工作区内已经写好的文件，模型选择业务标题、分组、顺序和展示动作：

```json
{
  "title": "分析成果",
  "items": [
    {"file_path": "map.viz", "title": "结果地图", "group": "可视化", "actions": ["preview"]},
    {"file_path": "selection.csv", "title": "选择结果", "group": "数据", "actions": ["preview", "download"]},
    {"file_path": "summary.md", "title": "分析说明", "group": "报告", "actions": ["download"]}
  ]
}
```

- 所有条目先校验声明，再逐项复用当前运行的安全发布流程。文件内容、类型、依赖与摘要由平台核验和登记，身份及任务由服务端提供。
- 批量返回 version=1、status=published/partial/error，以及 `artifacts[{index,id,actions}]`、`errors[{index,code}]`。`index` 是原 `items` 中从0开始的序号；成功项使用真实工件ID，失败项可独立修正后重试。任务停止后，剩余条目标记 `not_executed`，已登记工件保留。
- 工具原始入参已保存标题、组名与顺序，回执只传递发布事实，适配现有模型上下文和网页工具结果长度上限。聊天历史与快照依靠同一组入参／回执恢复成果卡。
- 分组标题只承担内容组织；预览／下载动作属于成功发布的文件。平台按实际预览能力约束动作，当前格式仅提供下载时，界面展示原文件下载和说明。
- 地图、栅格、图表、MD、CSV和标签状态复用当前工作台；原文件下载继续经过所属用户校验。HTML沿用安全静态报告策略，交互脚本报告属于独立后续能力。
- 文件发布负责交付成果，业务记录保存继续由对应插件及平台权限策略承接。

## 模型网关与运行预算

- Requesty 使用固定 `https://router.requesty.ai/v1`，部署凭据为 `REQUESTY_API_KEY`；Runcrate 使用固定 `https://api.runcrate.ai/v1`，部署凭据为 `RUNCRATE_API_KEY`。也可在既有网页模型设置中添加、更新或清除自己的密钥；GET 只返回配置状态。清除网页凭据不吊销供应商 Key，不删除管理员配置的环境密钥，也不撤回已经发出的请求。
- 网关模型使用 `requesty/<完整上游模型ID>` 或 `runcrate/<完整上游模型ID>`。只剥最外层网关前缀，保留供应商路径、大小写和 Requesty 的 `@eu`。模型 ID 应由自己账户的实际目录提供，不把静态候选当作在线验证。
- `GET /api/models` 仍为静态候选。编辑网关后点击“刷新网关模型与能力”，才通过同源鉴权／CSRF 的 `POST /api/models/refresh` 请求固定网关的 `/models`；不接受任意 URL、不跟随重定向。目录最多2MiB／5000模型，按用户、网关、端点及密钥修订隔离缓存5分钟，失败短暂冷却；退出或换 Key 会失效。目录可达不等于推理成功，缺失的上下文／输出字段显示未知；未提供能力时使用未验证的保守默认值。
- “模型运行预算”可设置 `session_token_budget`、`session_cost_budget` 和 `max_model_requests_per_run`。前两项为空／0表示不限；请求上限默认50次，范围1–500，包含应用重试、Skill／子任务、压缩及其他辅助 LLM 调用。每日服务总量限制只由管理员配置，网页不允许修改。语音、地图和任意第三方工具费用不在此 LLM 账本内。
- 账本位于原配置目录的 `quota/usage.sqlite3`。发送前以短 SQLite 事务检查并预留输入／输出，网络期间不持写锁；真实 usage 按票据幂等结算。会话统计按用户与会话隔离，每日统计保留服务总量口径。旧每日 JSON 按日一次导入且保留原件，不猜历史会话归属。清空聊天历史、重启或原输入重试不会清零累计用量。
- 费用是应用侧估算，不是供应商账单硬上限。网关不会套用同名直连模型价格；可以为当前**完整模型 ID**填写 `model_pricing` 的输入／输出美元单价（每百万 Token）及 `model_limits` 的上下文／输出限制，来源为用户声明。改模型不继承另一 ID 的报价。设置美元限额但价格未知时，在发请求前停止；历史价格未知也不能按免费处理，可先保留 Token／次数限制并人工核实。应用目前不提供供应商余额查询或自动对账。
- 断流、取消、崩溃或缺失 usage 时保留待核实预留，不算免费，不自动重播已经开始的响应。认证、余额、模型不存在及无效参数不会盲目重试；429／传输故障和可恢复5xx有界重试。预算停止显示为失败任务，调整后可通过现有原输入重试开始新任务；无法读取／保存账本时停止新请求，不以零用量继续。
- 工具结果使用内部执行状态区分失败、拒绝与成功，公开字符串接口兼容；读取内容里的 `Error` 或 JSON `status:error` 不会变成执行控制信号。

预算／网关负载由统一协议导出和构建前一致性检查管理；部署时使用匹配的生产构建。开发回归与本地构建不能代替用户自有配置下的真实网关推理验收。

## 生产入口与构建

新实现位于 `web/asgi.py`、`web/protocol.py`、`web/asgi_bridge.py` 和 `web/frontend/`。React 19／TypeScript／Vite、Tailwind／官方 shadcn 组件、Zustand 与弹性三栏负责呈现；业务仍复用原生 ChatSession、Workspace、工具审批及 SQLAlchemy／SQLite，不是第二套 Agent 调度器。

正常应用通过 `python -m jjkingcode.web` 直接启动单个 Uvicorn／FastAPI 进程托管前端。缺少构建产物时返回503。以下命令从仓库根目录执行：

```bash
# 构建机需要项目 Python 和 Node；生产运行不需要 Node 常驻。
.venv/bin/python -m jjkingcode.web.export_protocol
npm --prefix jjkingcode/web/frontend ci
npm --prefix jjkingcode/web/frontend run typecheck
npm --prefix jjkingcode/web/frontend test
npm --prefix jjkingcode/web/frontend run build

# 单进程生产启动；不常驻 Vite 或 Node。
.venv/bin/python -m jjkingcode.web --host 127.0.0.1 --port 8080
# wheel 安装后使用安装环境的 Python 调用同一模块：python -m jjkingcode.web

# 也可显式调用同一 ASGI 应用，不要同时操作同一生产数据库。
.venv/bin/uvicorn jjkingcode.web.asgi:app --host 127.0.0.1 --port 8080 --workers 1 --ws-max-size 262144
```

Vite 输出到 `web/dist/`，其中包含本地 JS/CSS、构建元数据与 ECharts／Leaflet 许可证。部署时必须一起分发这个目录；不要在生产服务启动时运行 npm/npx。构建前会校验 Python 所有的协议生成产物是否最新，此目录只存当前最新生成契约。前端不加载项目 `.env`，也没有客户端模型密钥环境变量。

地图由统一入口按需加载 Leaflet／高德实现，图表只注册当前契约支持的 ECharts 类型及交互，Vite 分离框架、UI、Markdown、校验和可视化依赖。录音处的上传store动态导入用于打断媒体／上传循环依赖，不承诺独立拆包；不能为消除警告改成未经核验的同步循环。协议指纹防止契约错配，不代表真实云服务或任意前端源码变更已经验收。

Python 发行包只收集明确列出的 `jjkingcode` 代码、提示词、模板和运行资源，不自动发现研究目录或打包 `node_modules`。先完成上述前端构建，再在构建机执行：

```bash
.venv/bin/python -m pip wheel --no-index --no-deps --no-build-isolation --wheel-dir dist .
```

打包钩子检查已有工作台产物的完整性、固定库版本及协议指纹；有前端源码时同时核对生成契约指纹。缺少 HTML、bundle、manifest、许可证或有效指纹时明确失败，不在 Python 打包／安装过程中下载依赖或暗中调用 npm。wheel 包含构建好的工作台，sdist 另外包含前端源码及 lockfile，生产服务不启动 Vite 或 Node。农事 Skill 仍按下文明确安装，不因构建框架 wheel 而修改任何已安装 Skill。

### 生产页面的恢复与授权入口

- 输入区保留精简上传进度，并提供默认折叠的“上传队列与恢复”：核实未知结果、重试、重选原文件、取消和刷新恢复都复用原上传 store；不会自动重传、发消息或正式保存农事。“拍照上传”复用相机选择器，语音只保留一个麦克风入口。
- “语音识别设置”独立管理引擎与凭据，不切换聊天模型。选用云语音后，只有当前实际目标经确认才会外发音频。
- 独立地图保留浮动工具栏：底图与搜索复用现有显式授权控件，打开地图不自动启用Esri或代勾联网/资格同意。边界上传只进入资料队列，再经“地图输入与引用”中的双目录选择和受限worker导入；不在浏览器直接解析为受信图层。引用只采用明确选择的要素/视口，不因没有选择而自动发送全部图层；绘制后保存为本地图层的要素可显式引用/导出，GCJ02近似来源继续保留。

### 候选构建、发行与回滚

最终交付采用同一候选前端，不先清空正在部署的 `web/dist`。已有本地依赖时，可用 Vite 的 positional root 和绝对 `--outDir` 构建到新临时目录；仍须先运行协议 `--check`、typecheck 与完整前端测试。12个浏览器场景均支持 `--dist /absolute/candidate`，其中 `terminal` 检查聊天 `/help`，不提供独立交互终端。

独立发行验收命令（从仓库根执行，输出目录必须不存在）：

```bash
.venv/bin/python -I tests/release_distribution_acceptance.py \
  --candidate /absolute/candidate \
  --output /absolute/new-release-check
```

该命令只复制明确的运行源、资源和前端源码到临时快照，使用已安装的 setuptools PEP517 backend 生成 wheel/sdist；检查归档路径、禁止项、wheel RECORD、前端与运行资源哈希，再安全解包 sdist 离线重建 wheel。两份 wheel 分别安装到新 `--target` 目录，从空 cwd 启动真实 Uvicorn，检查模块来源、HTTP静态资源、注册登录、会话配置及原生 `/help`。日志与 `result.json` 保存在输出目录；它不替代平台回归或真实云验收，也不修改共享 Python 环境。

**依赖边界**：发行名和版本沿用根 `pyproject.toml` 的 `agri-sturctred-note==0.1.0`；根默认依赖包含研究库，未因平台打包删除。上述离线验收使用当前 Python 已安装的第三方依赖，不下载、不证明全新机器依赖解析成功。`--no-deps` 安装仅适用于已单独准备并核验运行依赖的环境；新部署需要管理员提前准备根依赖与所需 `agent-web`／GIS／raster／media 可选组，不应在生产启动时自动安装。

正式交付记录位于 `dist/releases/<UTC-release-id>/`：实际 wheel、sdist、`SHA256SUMS`、源码/构建清单与分层验收结果。只有候选、平台专项、浏览器和发行烟测通过后才提升正式 `jjkingcode/web/dist`，旧目录完整备份到 `dist/backups/<同一release-id>/web-dist`；失败不提升。完整 `pytest tests/` 的研究收集失败必须单列，不能把平台专项通过写成完整测试通过。

升级前由部署者备份真实数据库、附件、输入、工件和配置，本地发行任务不读取或操作这些数据，不自动重启真实服务。服务更新应在维护窗口停止后，由部署者恢复匹配的 Python 包、dist 和数据备份。当前单进程要求、可信课题组部署边界、Bubblewrap非任务聚合额度及真实模型/ASR/地图未验收限制继续有效。

- 聊天 WebSocket：`/ws`；实时语音：`/ws/speech`。两者认证上下文、首包及协议分别校验，不混用。
- 同源 Cookie JWT + 写请求 CSRF；WS 还校验 Origin、首包 CSRF、session/run/request 身份。用户身份和 cwd 仍由服务端绑定。
- 本机同源可直接使用；反向代理的公开来源须明确配置 `JJKINGCODE_WEB_ALLOWED_ORIGINS`。开发 Vite 默认5173代理到8080，仅开发时加入对应来源，不开放生产通配 CORS。
- **只能一个 Uvicorn worker，不使用生产 reload。** 现有后台执行是进程内线程，关浏览器不停止聊天任务；服务重启不保证继续执行，不自动重放副作用。
- CLI 未指定端口时先尝试8080，占用时由系统分配空闲端口并打印实际地址；显式指定端口时占用即报错，不擅自换端口。退出或启动失败会释放监听器与递归启动标记。
- 空闲会话清理现在仅释放运行实例，保留持久历史；只有明确删除会话或清空命令才删除相应历史。旧连接不能向被回收实例继续发起任务。
- Markdown 不启用 raw HTML 插件、不过度转义代码；HTML 工件继续使用后端清洗、CSP和空 sandbox iframe。
- 用户/会话/连接代次、实时游标、终态、请求幂等与一次性审批分别管理；不能用一个 busy 布尔值替代恢复协议。
- WebSocket 不可用时，HTTP 接受后的状态通过当前会话只读快照定期恢复；连接恢复或切换会话／用户会取消旧轮询。备用连接不会自动重发接收状态未知的任务。

新的黑盒浏览器验收不依赖 `window.app`，使用真实 FastAPI／Uvicorn／React／原生工具／SQLite及本地库，仅 provider 为离线替身：

```bash
.venv/bin/python tests/browser_modern_acceptance.py --scenario platform
.venv/bin/python tests/browser_modern_acceptance.py --scenario agri
.venv/bin/python tests/browser_modern_acceptance.py --scenario workspace
.venv/bin/python tests/browser_modern_acceptance.py --scenario contract
# 实时语音：真实 AudioWorklet/PCM/独立WS/可终止进程，仅云识别替换成离线provider。
.venv/bin/python tests/browser_modern_acceptance.py --scenario speech
# 上传：真实分块、字节进度、取消/响应丢失、刷新重新选文件续传及私有下载。
.venv/bin/python tests/browser_modern_acceptance.py --scenario uploads
# 第3步：双目录、版本文件引用、真实生成脚本读输入、导入与原执行器运行。
.venv/bin/python tests/browser_modern_acceptance.py --scenario files
# 第4步：真实NativeBash生成.viz及依赖、冻结、文档类型、标签状态/限额/全屏和owner隔离。
.venv/bin/python tests/browser_modern_acceptance.py --scenario preview
# 第5步本地链路：真实上传/矢量导入/绘制/冻结地图、原生工具/审批/发布、原快照重试与会话视口恢复。
.venv/bin/python tests/browser_modern_acceptance.py --scenario maps
# 第5步底图通道：真实授权/配置/Leaflet/缓存/限流；仅上游替换为明确的合成网格PNG，无真实地图调用。
.venv/bin/python tests/browser_modern_acceptance.py --scenario gis
# 第6步：本地合成GeoTIFF经真实Rasterio worker和Leaflet加载，验证PNG瓦片与像元查询，不访问在线底图。
.venv/bin/python tests/browser_modern_acceptance.py --scenario raster
```

父测试进程需能找到已有 Chromium 缓存；只有应用 fixture 子进程使用全新 HOME／数据库。不得让新旧服务并行操作同一生产 DB，也不要将这些离线验收结果当作真实云模型或语音质量验收。

## 平台定位

这是可持续增加 Skill 的 Agent 工作台，不是只能运行两套农事 Skill 的专用网页。农事结构化是首个领域场景；后续模型评估、生长预测、遥感等通过原生 Skill/工具执行与统一工件 Interface 接入，不要求采用农事业务 schema 或 SQLite 保存方式。未接入的算法不在页面伪装成可用能力。

- **技能中心**：来自原生 loader 的实际安装结果，支持搜索、查看工具需求与本次手选执行；未启用或缺少声明工具时明确提示。发现列表不会自动执行 Skill 的 Python。
- **任务中心**：普通对话和手选 Skill 共用原生 Agent worker，记录运行、工具身份、审批、停止、失败和历史；不公开没有 Web owner 的 daemon jobs。
- **结果工作区**：Skill 使用 `PublishArtifact` 发布已完成文件后，才出现真实工件编号，可从工具卡打开、回到所属任务、预览或下载。
- **可视化**：本地 ECharts 5.6.0 提供图表、数值表、图例筛选、缩放、主题和 PNG 导出；本地 Leaflet 1.9.4 提供 GeoJSON 矢量查看、要素属性、临时选区绘制与导出。绘制选区不等于保存农事记录，也不表示已执行遥感算法。
- **GeoTIFF**：可选Rasterio worker读取真实空间元数据，发布结果或资料资产可经本地Leaflet按需加载单波段/RGB XYZ瓦片，并在点击时查询原始像元及scale/offset物理值。`agent-web-raster`为可选依赖；无CRS、依赖缺失或不受支持的渲染参数会明确报错，不猜坐标系、不从颜色估值。栅格缓存仅在私有临时目录短期保留，进程关闭时清理；高德SDK renderer当前不叠加栅格。
- **执行隔离**：默认可信本机模式不是OS沙箱。管理员可显式配置Bubblewrap，在独立user/PID/network namespace中运行；不自动安装，未配置时bwrap模式失败关闭。只读挂载系统运行时和批准的输入/Skill根，宿主Home不整体挂入，当前run工作区可写并禁用外网；本模式仍仅适用于本人/可信课题组，不承诺抵抗宿主内核漏洞或多租户攻击。
- **资源限额**：Bubblewrap当前通过`prlimit`限制每进程地址空间/CPU、单文件大小、打开文件数和用户进程数；这不是整个任务进程树的总内存配额。tmpfs也没有应用设置的总容量上限，需要任务总额保护的部署应先配置管理员委派的cgroup等系统限制；当前实现不会自动改系统权限或声称已提供该能力。
- **首版部署**：仅面向本人／可信课题组。本机 Python/Bash 不是操作系统沙箱；业务鉴权和私有目录不等于不可信多租户执行隔离。不要把沿用的 Web 注册入口直接暴露给不可信用户后允许任意代码执行。

## 任务与工件契约

Web user/session/run 的身份和目录由服务端绑定，不能通过模型参数、HTTP body 或网页设置伪造。每次运行分配私有 cwd；文件工具写入限定工作目录，读取另允许已安装 Skill 的只读资产。Bash 使用自己的子进程 cwd，不修改全局进程工作目录，但仍具有宿主进程权限，因此可信部署前提不可省略。

平台运行/工件元数据使用现有 `web.db` 的新增表；领域记录仍由对应 Skill 自己保存。工件存为校验过的不可变快照，查询和下载逐次验证 owner。相同用户可通过自己的历史任务查看结果，不能读取其他用户工件或把旧结果冒充当前新生成文件。

Skill 完成文件写入后调用：

```json
{"file_path":"outputs/comparison.chart.json","title":"方案比较"}
```

这是 `PublishArtifact` 的输入，路径相对当前 run 工作目录。只有返回 `status="published"` 和真实 `id` 才报告工件可查看；发布工件不代替任何业务层的人为确认或正式提交。

### 图表 JSON

```json
{
  "type": "chart",
  "chart_type": "line",
  "title": "指标随阶段变化",
  "x_label": "阶段",
  "y_label": "指标（同一单位）",
  "x": [1, 2, 3],
  "series": [
    {"name":"方案 A","values":[10,12,15]},
    {"name":"方案 B","values":[9,13,16]}
  ]
}
```

`chart_type` 支持 line/bar/scatter，始终只有一个纵轴；不同单位请拆成多张图。x 最多5000项，line/bar最多8个系列，scatter最多3个系列。数值须有限，可用 null 表示缺测，不接受任意 ECharts options、formatter 或可执行脚本。颜色按系列固定，提供图例、纹理/形状辅助和可分页数值表，不因筛选重新分配颜色。

### 预览与大小

- CSV/TSV、JSON/文本、PNG/JPEG、安全静态HTML、图表JSON、WGS84 GeoJSON及声明式`.viz`使用对应viewer；PDF提供按页文字，XLSX提供工作表预览。TIFF/GeoTIFF当前仅识别签名并下载，不伪称已读取空间元数据或提供切片。
- HTML 使用隔离 iframe 与严格 CSP，移除脚本、外部资源、表单和链接；交互图表应单独发布图表 JSON，而不是在 HTML 中嵌入第三方脚本。
- GeoJSON 校验经纬度与 CRS，预览上限1000要素/20000顶点。默认没有在线底图，不携带参考站点的地图配置或密钥；临时绘制可本地导出，未写入业务数据库。
- 单个工件默认上限64 MiB，部署者可通过 `JJKINGCODE_ARTIFACT_MAX_BYTES` 调整，最高512 MiB；单个任务最多发布50个工件。JSON/HTML预览上限2 MiB，文本/CSV前缀上限256 KiB；表格预览最多200行、32列。截断会明确提示，原文件仍可下载。
- 任务保留最多1000条步骤事件，不持久化思维链或任意工具原文；完整对话仍沿用消息历史。重启后的未完成 run 标记 interrupted，不会自动重跑脚本。
- 停止请求先显示 stopping；受控 Bash 使用已有进程树终止能力，其他阻塞调用可能等待返回。若子进程停止无法确认，任务报告失败与警告，不能显示成已确认停止。

## 多标签与声明式可视化（第4步，离线验收完成）

2026-10-23：前端141项、后端定向6文件75项、类型／11份生成契约检查及生产构建通过。真实浏览器preview19、platform23、workspace41、files15、contract13、speech15、uploads16、agri26项通过；各次204项源码／构建指纹未变，外部请求／页面／服务端错误均0。主代理已查看实际Leaflet画布、图表和手机全屏截图。配色明暗8色及scatter前三色校验通过；浅色contrast WARN由数值表/标签辅助读取。大chunk构建告警仍在；全量pytest、真实云/在线地图、栅格服务与部署隔离不包含在本阶段通过声明中。

### 预览标签与文件类型

- 工件工具卡、任务结果、已发布文件共用预览标签；本人上传池可显式“在预览标签中打开”，不因此启动Agent或发布文件。工作文件仍需明确发布已保存版本，不读取未保存草稿。
- 同一资产/版本重复打开只激活；第11个明确拒绝，须先关闭一个，不自动替换。关闭、返回列表和全屏不会删除服务端文件。仅激活viewer挂载，切换释放ECharts/Leaflet/请求，保存图例、缩放、地图视野/绘制/图层设置及表格页等有界状态；换用户、会话或索引范围清理，不持久化正文到浏览器存储。
- 预览由Python严格模型生成TS/JSON Schema并在浏览器校验，额外校对目标、owner和SHA；普通JSON不自动当地图。旧图表JSON和GeoJSON继续可用，工件预览保留旧`artifact`投影，并增加统一的`asset`信息。
- PDF是**本地按页文字预览**，不是原PDF视觉版式；无文字时明确needs_ocr，不自动OCR或外发。XLSX可选择工作表，最多200行/32列，公式只显示字面量、不求值、不跟随外部工作簿链接。
- PDF/XLSX沿用受限子进程：8MiB输入、20秒超时、512MiB虚拟内存/15秒CPU，每个服务进程最多2个文档解析worker（生产仍是单个Uvicorn worker）。PDF最多50页；XLSX最多10张表、ZIP最多2000条目/32MiB解压预算。解析缺依赖、加密、超限或繁忙时提供原因及原件下载，不自动安装依赖。繁忙可在其他解析结束后切换/重开标签重试；关闭前端请求不承诺立即终止已启动的解析worker，它仍受上述进程/时间预算限制。
- HTML依旧清洗、CSP和空sandbox；脚本、任意库options、HTML popup和远程图片不会因`.viz`开放。

### `.viz`示例与冻结语义

Agent在当前run写好数据后，像发布其他文件一样调用原`PublishArtifact`：

```json
{
  "kind": "viz.gis.map",
  "version": 1,
  "payload": {
    "title": "任务生成的矢量结果",
    "basemap": {"provider": "none"},
    "layers": [{
      "id": "points",
      "type": "vector",
      "title": "结果点",
      "source": {"type": "file", "file_path": "points.geojson"},
      "visible": true,
      "opacity": 1,
      "style": {"color": "#2a78d6", "fill_color": "#2a78d6", "weight": 2},
      "popup_fields": ["name", "value"]
    }]
  }
}
```

- 文件扩展名为`.viz`，内容是JSON；version目前仅接受整数1。还支持`viz.chart`（payload为上面的图表JSON）、`viz.gis.vector`/`viz.gis.raster`（payload为单个vector/raster图层）。完整声明格式见生成的`frontend/src/generated/viz.schema.json`。
- `file_path`相对**当前任务根目录**，不是`.viz`文件所在目录或宿主cwd。也可使用`{"type":"inline","data":{...GeoJSON...}}`，或`{"type":"artifact","asset_id":"真实ID","sha256":"真实64位摘要"}`引用本人已发布资产。拒绝路径穿越、主机盘符、符号/硬链接、任意URL、递归`.viz`和VRT；上传池中的相对文件依赖须先导入任务并发布，不从服务器cwd猜路径。
- 每包最多20资源；原声明及资源总字节沿用单工件大小上限，根JSON最多2MiB。矢量和标注合计最多1000要素/20000顶点，图层最多20个、标注最多50个；ID唯一，坐标/不透明度/范围必须有限。
- 发布时冻结依赖文件，父工件和全部资源行在同一SQLite事务登记；失败或迟到取消会清理本次新文件，不发布半包。依赖资源不污染顶级结果列表或额外挤占50个结果名额。
- 原声明及其SHA保持原样；另有`bundle_sha256`绑定声明和依赖版本。同声明、同依赖重复发布幂等；依赖变化会产生新工件ID/包摘要，即使原声明SHA相同。后续编辑工作文件不会改变旧结果。
- 查看器只使用规范化的`asset_id+sha256`，不从可变工作目录取依赖；逐资源校验owner/父工件/版本。可分别下载原声明、依赖清单和资源；**原.viz下载不含依赖文件，不冒充自包含离线包**。
- 文件引用流程仍只交付原始声明，不隐式把整个依赖包发送到Agent或云模型；要计算时需明确提供数据文件。当前依赖冻结用于结果预览与授权下载，不冒充新的Agent输入协议。

### 地图声明与后续阶段边界

`payload`支持`view`（WGS84经度/纬度center或西/南/东/北bounds）、`layers`、白名单`options`和文字`annotations`。数组顺序为绘制顺序，后项覆盖前项；矢量图层可调整显隐、不透明度及顺序，属性和标注按字面量显示。

raster的`rendering`必须是以下之一，不能混用字段：

```json
{"mode":"rgb","bands":[1,2,3]}
```

```json
{"mode":"singleband","band":1,"range":[0,1],"palette":"viridis","unit":"声明的单位"}
```

RGB须三个不同波段；singleband范围有限且递增，palette允许viridis/RdYlGn/terrain/hot/gray。这些是**声明参数，不是已读取的影像物理元数据**。本阶段不绘制假栅格，不计算面积/NDVI/产量：真正栅格信息/切片/像元服务在第6步。

底图只接provider ID（`none`、`tianditu-vector`、`tianditu-imagery`、`amap-vector`、`amap-imagery`、`osm`、`esri-imagery`）；WMS/XYZ图层使用`provider_id`与专用字段，不接受URL。**第4步验收时在线provider全部未接入**；第5步新增的会话显式授权通道见下文。自定义WMS/XYZ仍不出站，不暗中换源或承诺永久免费。

## 独立地图与版本化地图输入（第5步，进行中）

当前已接入本地地图、显式地图引用、受限矢量导入、六种底图统一配置、四种Leaflet来源的受限瓦片通道、官方高德SDK适配，以及显式地名搜索/主动设备定位；**第5步尚未全部完成**。高德官方SDK真实联调与独立控制点套合、真实底图/搜索连通性、设备精度及资格/额度仍未验收；GIS依赖缺失的真实格式用例也仍阻塞。不会因缺Key而静默换源，不把离线替身测试当真实联网通过；第6至9步及平台完成后的专项Skill全部保留。

2026-10-24前一批本地链路验收：前端23文件161项、typecheck、15份生成契约检查和生产构建通过；分开运行的后端定向测试110项通过、1项真实SHP/UTM依赖跳过。真实浏览器maps17、preview19、files15、platform23项通过，各次源码/构建hash未变，外部请求/页面/服务端错误均0；已查看桌面画布与390px手机截图。定位请求由renderer按revision明确确认后消费，跨会话返回不会重放旧定位覆盖后来平移。新增拖拽验收最初未产生位移；改用空白区域起拖、等待可交互并记录实际DOM事件/pane位移后通过，保留原视口变化/恢复断言，不将此次触发调整称作已定位原失败的完整原因。大chunk及上传store动态/静态导入并存告警仍在；不是全量pytest或真实在线provider验收。

### 在线底图通道与授权边界

- 单一registry管理天地图矢量/影像、高德矢量/卫星、OSM、Esri影像。天地图两种来源使用vec_w/cva_w、img_w/cia_w分层代理；OSM与Esri走注册的HTTPS路径。高德使用官方JSAPI2适配，不请求无Key裸瓦片；其直接SDK资源请求与Leaflet受限瓦片队列不同，详见下节。`.viz`声明来源不自动授权联网；需要在同一可信控件中明确启用。
- 配置按用户/会话/来源保存在服务端内存，不写Web数据库、Agent配置、历史或浏览器持久存储；`GET /api/map-providers`仅报告凭据是否配置。只有显式启用且单独允许公开Key的高德授权，才可通过owner/revision校验的launch入口交付专用公开Web Key；安全密钥不随该响应返回。成功保存后清空输入框，留空保留已有值，明确清除才移除。每次修改换revision，旧代理请求失效。服务端授权一小时，退出登录、删除会话（含批量）及服务关闭清除；已经开始的受限代理请求可能再运行最多12秒，返回前复核授权/revision，但不承诺撤回已交付字节、公开Key或全局SDK脚本。不同来源不会复用模型/语音或其他地图来源的Key。
- 启用须分别确认第三方网络可见性及使用资格/署名/额度；可能收费，不能把公共URL当无条件免费。OSM还须填写发给上游User-Agent的服务联系网址/邮箱。**平台不独立证明使用者确已获得许可，也未实测真实来源连通性**；状态为ready_unverified，不伪造验证日期/额度。开发验收没有真实Key，也没有调用地图上游。
- 专用出站worker不使用环境代理、Cookie、模型秘密或通用Web/MCP客户端。只接受服务端注册的provider/layer/z/x/y模板，固定HTTPS/443；DNS结果只要含私网、回环、link-local、metadata或IPv4映射私网即拒绝。直接连接本次已验证的sockaddr，以原域名做TLS/SNI证书校验，不二次解析；拒绝重定向，不公开上游URL/正文或异常原文。
- 每进程最多4个共享出站worker，192MiB地址空间/5秒CPU/12秒墙钟（包含DNS、TLS和正文）；仅可信解释器入口与临时HOME/cwd。瓦片只收512KiB以内、尺寸最多512×512的PNG/JPEG；不接HTML/SVG或压缩内容。Leaflet瓦片每来源默认5请求/秒、有界等待，429进入15–300秒共享冷却；浏览器底图/注记合计最多2个请求，仅当前视口、不预取/离线批量下载。关闭或切源会中止Leaflet队列、释放对象URL，失败暂停并要求手动重试，不自动换源。**这些瓦片队列/缓存限制不能套用于高德SDK自行发出的资源请求**；其安全密钥代理仍受共享worker限制。
- 受管原子缓存为单个带摘要的私有文件，键包含来源/样式/瓦片及owner、凭据revision；无凭据OSM可在同owner显式重新启用时复用。默认总预算64MiB/4096项，先预留预算再出站；不提前挤掉未过期瓦片来绕过策略，预算不足暂停。遵守max-age/Expires/Age/no-store等头；OSM无缓存头保留7天。当前不实现ETag/Last-Modified条件重新验证；遇到OSM要求no-cache、no-store、零有效期或无法满足的策略，明确暂停，不冒称已实现重新验证或反复无条件抓取。浏览器响应自身private/no-store，持久缓存由服务端管理。
- 这只是通用展示/安全出站设施，不是面积、NDVI、遥感检索或科学真实性校验工具。高德真实SDK/自有凭据联调、GCJ02独立控制点套合仍未验收；显示近似实现不代表科学数据已校正。第6至9步和延期的领域能力未删除。

新增地图接口仍要求登录、适用的CSRF保护与owner/session校验；除经单独授权的高德公开Web Key外，不交付服务端秘密：
- `GET /api/map-providers/{sid}`：六种来源的能力、状态、凭据布尔值和会话授权期限；不发上游请求。
- `PUT /api/map-providers/{sid}/{provider}`：`{enabled,network_consent,license_confirmed,key,security_key,clear_credentials,public_web_key_allowed,contact}`；密钥字段可省略/为null以保留。仅保存/关闭不联网，启用也不预先探测，实际显示时才获取当前视口瓦片。
- `GET /api/map-tiles/{sid}/{provider}/{revision}/{layer}/{z}/{x}/{y}`：每次验证当前会话授权/revision，读命中缓存或调用受限worker；不接受任意URL。

### 高德官方SDK适配与近似显示

**正常入口就是真实工程链路，不需要“关闭mock”的开关。** `asgi.py`构造默认真实传输的`GisService()`，`amap_transport`默认`fetch_amap`；前端从固定高德官方域名加载SDK。`tests/browser_modern_acceptance.py --scenario gis`才会显式注入离线替身，不能把这个测试启动器作为实际使用入口。

真实使用从仓库根目录启动：

```bash
.venv/bin/python -m jjkingcode.web --host 127.0.0.1 --port 8080
```

打开`http://127.0.0.1:8080`，登录后在地图中选择高德矢量/卫星并按下列步骤配置。当前使用`resizeEnable: true`和SDK的`resize`事件管理容器变化，不调用没有公开接口保证的`map.resize()`；`setBounds`使用公开三参数形式。界面区分“实例已创建”与SDK的`complete`资源加载完成事件，不能据构造成功判断实际地图可用。没有Key、鉴权失败或SDK报错时明确显示错误，不以合成网格替代服务；真实资格、额度和独立控制点仍需另外核验。

2026-10-25接口核查修正已通过类型检查和本地生产构建，`dist`已更新；保留大chunk及上传store混合导入告警。原先跳过的真实SHP/UTM用例补跑为1 passed、0 skipped（实际SHP点文件读写、PRJ/UTM→WGS84与GBK中文属性，并验证缺失CRS时拒绝）。首次委派曾被权限阻止，未执行或绕过；用户切回手动后完成上述检查。本轮不运行高德mock、不调用真实地图服务；先前210项/73项仍是历史离线记录，不当作本次真实官方服务已通过，待自有Key配置后联调。

1. 在高德控制台准备自有合法的**Web端（JS API）Key**、对应安全密钥及允许域名。不要将密钥贴到聊天、脚本或工件；在地图配置中填写，保存后输入框清空。启用除网络/资格双确认外，还须单独允许该公开Web Key及官方第三方脚本。SDK在当前页面执行，不是隔离沙箱，能看到显示的地图坐标/要素与页面运行环境；模型、语音及高德安全密钥不通过地图接口交付SDK。
2. 只有已启用授权才可读取`GET /api/map-amap/{sid}/{provider}/{revision}/launch`，返回专用公开Web Key、同源`service_host`和到期时间，不返回安全密钥。前端核对所属会话、来源、revision及固定代理地址后，设置`window._AMapSecurityConfig.serviceHost`，再加载固定官方`https://webapi.amap.com/maps?v=2.0&key=...`（附比例尺插件）。卫星显示使用官方`TileLayer.Satellite/RoadNet`，不构造无Key瓦片地址，不将JS API Key当通用WebService Key。
3. `GET /api/map-amap/{sid}/{provider}/{revision}/_AMapService/{path}`逐次验证owner/当前授权。只允许`v3/log/init`到`restapi.amap.com`、`v4/map/styles`到`webapi.amap.com`；不开放地名/天气/轨迹等通用WebService。参数最多40项/8KiB、拒绝重复字段/客户端jscode/任意目标/非法回调，后端在受限worker请求中注入安全密钥。请求上游纯JSON，不执行其JSONP/脚本；只接受128KiB以内、有界有限JSON，拒绝秘密回显/鉴权失败，再由可信代码编码JSON或有限名称的JSONP回调。SDK版本新增路径或非JSON响应会明确拒绝，**尚不能据离线替身宣称真实SDK全部请求已兼容**。
4. 每页面只绑定一套会话/来源/Key/授权revision，不覆盖已加载的未知SDK或安全配置。相同授权可复用加载结果；更换配置需先保存/导出草稿、**手动刷新页面**后使用已授权底图，不自动刷新或混用Key。加载失败/15秒超时不自动重试；离开viewer、切源、错误和授权到期销毁实例、解绑事件/观察器，迟到加载不创建旧地图。已交付的全局SDK/公开Key不能收回，销毁地图也不是对第三方全局脚本立即完全停止的保证。
5. GeoJSON、原件、草稿与地图包的科学坐标仍为WGS84；只对SDK显示副本做GCJ02近似变换，点击反变换后仍标注近似，不改写原始资产。公开coordtransform README的北京向量只用于数值回归/反算收敛，**不是独立测绘控制点、真实SDK套合或精度认证**。近似绘制及未完成点在切源/返回本地后保留标记，保存图层、导出及声明重导入也不擦掉标记；仅明确选择的内容进入原地图包，不恢复旧授权或改变v3重试。
6. SDK自行直接请求第三方资源，其并发、缓存、内部重试及资源域名不能冒称由Leaflet队列控制；只读安全代理仍受有界worker/速率限制。资格、额度、计费和真实连通需另行核验，自定义XYZ/WMS及真实GIS依赖验收未因此完成。

2026-10-25本批最终离线验收：前端29文件210项、typecheck、20份生成契约及生产build通过；后端分三批168通过/1真实SHP/CRS/拓扑依赖跳过。实际启动应用，GIS22、maps17、preview19、files15项浏览器检查通过（合计73项/561请求），各场景运行期间source/dist hash未变，外部请求、页面错误和服务端错误均0；已查看桌面高德适配与390px手机截图。SDK接口/画布由明确标有`OFFLINE SDK FIXTURE / NOT AMAP`的自写替身响应，瓦片/搜索上游也是合成数据，**不是实际官方SDK、真实高德连通或独立控制点套合验收**。首跑手机停在对话页的用例已增加真实工作台导航，未放宽断言/超时；切源丢失近似标记已先用单测复现，再修复并通过真实UI重新引用回归。构建曾被权限阻止，未执行或绕过；用户重新授权后完成本地build。仍有大chunk告警、缺失GIS依赖及先前未证实的长跑超时记录，不称全量pytest或整个平台完成。

### 显式地名搜索与主动设备定位

- 默认折叠；打开界面只读取同源配置，不查询第三方。地名搜索仅点击提交后发起POST，无自动补全/预取/自动重试；必须分别确认外发查询及使用规则，填写会发送给服务User-Agent的联系网址/邮箱。不要输入私人住址、个人或保密信息。应用不附带视口、设备位置、地图/模型/语音Key；查询不进入访问日志的URL、数据库或聊天历史，应用不将表单写入浏览器持久存储。
- 默认请求`nominatim.openstreetmap.org`的`/search`，限制2–200字符、最多5个结果、64KiB JSON；只保留有界名称与有限WGS84坐标，按文字显示，不执行返回HTML。结果不会自动移动地图；用户选择后才移动视口，不创建图层/要素/地图包或Agent任务。若底图已启用，使用位置移动视口仍可能请求该底图瓦片。
- 部署者可在启动前设置非秘密配置`JJKINGCODE_GEOCODER_HOST=off`关闭，或设置自有/合法的**基于OSM的Nominatim兼容服务域名**后重启，以便无需更新程序即可切换服务；管理员须核对新服务规则。只接受域名，不含scheme/port/path/凭据；HTTP请求不能指定任意目标。配置域名由后端返回供用户核对，POST中的域名必须与当前管理员配置一致。`enabled`仅表示管理员允许使用，不是用户已同意联网。
- 搜索复用同一受限HTTPS worker：公共DNS地址校验、sockaddr固定、TLS原域名验证、无环境代理/凭据、拒绝重定向/压缩、12秒墙钟。**单进程全应用最多一条上游搜索，完成后至少再间隔1秒**；不排队自动重试，429共享冷却。缓存按用户/会话隔离、最多256条，遵守上游缓存头，无头默认1小时、最长24小时；不驱逐新鲜结果来绕过预算，预算满即暂停。只用服务端内存，不写磁盘；退出、删除会话/批量删除及关闭清除，处理中的迟到结果丢弃。取消浏览器等待不保证撤回已发出的请求。
- 设备定位必须先勾选单独同意，再点击请求；仅安全上下文/浏览器支持时调用一次`getCurrentPosition`，不持续跟踪。浏览器可能将网络/设备信息交给其定位服务；先显示坐标和设备报告的accuracy，用户再点击使用。拒绝/不可用/超时不重试、不换定位源；停止等待、切身份/会话或卸载后丢弃旧回调，不保证撤回系统权限弹窗。
- 使用位置后在会话内存草稿记录最近来源及精度。设备坐标遵循浏览器WGS84约定，**报告精度不是保证误差，更不是测绘验证**；地名中心精度未知。仅明确引用且中心未移动的对应视口才标注近似/设备精度，不将精度套到自行绘制的几何。原地图包v3、显式引用/发送、不可变输入和原快照重试均不变。

搜索API仍逐次验证登录/CSRF/owner：
- `GET /api/map-search/{sid}`：管理员选择的域名、能力及署名；不请求上游。
- `POST /api/map-search/{sid}`：`{query,service_host,contact,network_consent:true,license_confirmed:true}`；返回有界结果和本会话`cached`状态，HTTP响应private/no-store。没有设备定位后端接口；未引用时不创建位置资产或写入聊天，但已启用底图的视口瓦片坐标仍通过应用代理交给该上游。

2026-10-25本批离线验收：前端26文件184项、typecheck、19份生成契约和生产build通过；搜索/GIS后端53项、相关回归85通过/1真实SHP/UTM依赖跳过。真实应用浏览器GIS18、maps17、preview19、files15项（合计69项/553请求）通过，各场景源码/构建hash未变，外部请求/页面/服务端错误均0；已查看桌面搜索/设备精度核对与390px手机控件截图。瓦片/地名上游为明确的合成响应，设备位置由浏览器测试上下文模拟；**不是实际Nominatim/底图连通性或设备定位精度验收**。新增测试曾使用Testing Library不支持的`exact`类型选项，去掉多余选项后保留原精确名称断言并通过类型检查；桌面截图曾滚到快照区，只调整截图前滚动，不削弱验证。大chunk告警、GIS依赖缺失及先前未证实的组合长跑超时记录保留，不冒称全量pytest通过。

### 本地操作与发送边界

- 侧栏“地图”无需已有工件即可打开；使用同一Leaflet核心，提供WGS84十进制度定位及点/矩形/多边形/路径绘制，不调用在线服务。最多保留20个会话的内存草稿，退出/切身份清理；刷新未引用草稿会丢失，界面提供提醒。
- 可将当前绘制保留为图层，或明确选择图层要素；图层显示不等于引用选择。引用范围必须为当前完成绘制、明确勾选要素或仅视口之一，不能默认发送整层/全部文件。
- “从地图发送到对话”先固定私有`packet.json`及`aoi.geojson`，加入待发送卡片，不覆盖文字/Skill、不发起Agent。点击聊天发送后才进入模型上下文；云模型可能读取选中的几何/属性，不应包含无权共享的信息。
- 快照最多64KiB/50要素/4000顶点，超限拒绝，不静默简化。两输入及索引同事务登记，来源逐项验证owner/SHA，`request_key`幂等；未知结果保留原请求体供核实，不改用新画布重试。
- HTTP/WS prompt可带`map_context:{packet_id,sha256}`，与附件/资料/原始文字使用同一请求指纹/outbox。“重新执行”读取原 packet/AOI，不读取随后编辑的地图。
- 仅对应引用修订被接受后清卡片；取消引用不删除画布或服务器文件。原生Read/Bash/PublishArtifact仍经原权限机制，不新增面积/NDVI业务工具。
- 公共聊天历史/工具事件对托管输入路径的Read/Grep/Glob作静态投影，不自动公开私有AOI正文；私有模型历史保留真实内容。这不是通用DLP，也不是OS隔离：Agent或可信Bash仍可能主动打印/转述数据。

### 矢量原件导入

1. 用原上传入口上传资料，在地图“选择矢量原件／配套文件”中复用双目录浏览器逐项选择。资产ID和SHA绑定原件，不接受宿主路径；选择不会加入聊天引用。
2. GeoJSON/JSON、KML/GPX一次一个数据集；SHP须同基名SHP/SHX/DBF，可附PRJ/CPG，或使用只含单数据集的ZIP。原件合计8MiB、最多10文件；ZIP最多128条目/32MiB实际解压，拒绝穿越、链接、加密、嵌套压缩和脚本。
3. 源CRS按文件/格式明确识别，SHP无可识别PRJ时须指定已知EPSG。无CRS成员的GeoJSON按RFC7946解释为WGS84并给出说明；非标准数据须显式声明并确认覆盖。KML/GPX固定WGS84，不允许改写其坐标含义。禁PROJ网络、任意pipeline和外部网格；转换使用always_xy，Z原样保留，不做垂直基准转换。
4. 导入为WGS84本地图层，最多1000要素/20000顶点/2MiB；不会自动勾选或发送整层。显示结果不沿用旧bbox/CRS或其他扩展成员，原件不变；来源、转换和警告可展开查看。地图引用另受更小的50/4000/64KiB限额。
5. 使用可信入口的有界子进程（每服务最多2个、20秒墙钟/15秒CPU/512MiB地址空间），XML用defusedxml；不执行上传脚本或外部XML链接。多边形须经shapely拓扑验证，不自动修复；关闭界面不承诺立即取消已启动解析，worker仍受上述预算限制。

最小可选依赖组为`agent-web-gis`（版本约束见pyproject）：`pyshp>=2.3,<3`、`pyproj>=3.6,<4`、`shapely>=2.0,<3`。此前官方PyPI连接被重置，前批真实SHP/UTM用例因此跳过；2026-10-25用户已自行安装，项目`.venv`发行包元数据为pyshp 2.4.2、pyproj 3.7.1、shapely 2.1.2。随后原跳过用例已真实补验：**1 passed、0 skipped**，覆盖SHP点文件、EPSG:32650 PRJ识别/转换、GBK中文属性及缺失CRS拒绝。该结果不等于全部GIS格式、多边形拓扑或任意坐标系/生产数据均已验收；缺库/导入失败仍必须明确拒绝，不能跳过验证。本轮未安装整套研究依赖或rasterio。

地图API沿用登录/CSRF/owner/session校验：
- `GET /api/map-capabilities/{sid}`：依赖探测与快照预算；导入入口存在不代表所有格式依赖就绪。
- `POST /api/map-imports/{sid}`：`{sources:[{kind,id,sha256}],crs:null|"EPSG:...",override_crs:false,encoding:"UTF-8"}`；只解析显示，不创建任务或地图包。
- `POST /api/map-packets/{sid}`：`{request_key,snapshot}`；只固定输入，不发消息。
- `GET /api/map-packets/{sid}/requests/{key}`：核实幂等创建结果；404不代表仍在处理的创建已取消。
- `GET /api/map-packets/{sid}/{packet_id}?sha256=...`：读取本会话地图版本。

高德专用公开Web Key已获用户允许作为独立例外，只在主动启用官方JSAPI后交付浏览器，部署者仍须配置域名限制。安全密钥只经所属会话后端代理注入，不通过launch/历史/模型接口返回；模型/语音秘密不受该公开Key例外影响。开发验收没有真实Key，也未调用真实地图服务；天地图/Esri资格、缓存/限额与高德真实控制点套合仍须核验，公共URL不等于无条件免费授权。

## 平台 HTTP Interface

所有接口沿用现有登录、CSRF 和用户归属校验：

- `GET /api/platform/capabilities`：真实技能数量、工具配置、执行前提及本地 viewer 资源状态。
- `GET /api/skills?session_id=...`：全部原生发现技能；刷新即重读安装结果，无固定农业关键词过滤。
- 普通 HTTP `/api/prompt` 与 WS prompt 均可带可选 `skill_name`，服务端通过原生 executor 调用；手选只作用于本次请求，接受后恢复自动调度，避免后续农事确认被困在子 Skill 里。
- `GET /api/runs`、`GET /api/runs/{id}`：本人运行列表/过程；可按 session 过滤。
- `POST /api/runs/{id}/cancel`：空 JSON 对象，只能取消仍是所属会话活动 run 的指定任务；旧卡片不能停止新任务。
- `GET /api/artifacts`、`GET /api/artifacts/{id}`、`/{id}/preview`、`/{id}/content`、`/{id}/download`：本人结果索引、受限预览与原始下载，不接受任意主机路径。
- `GET /api/artifacts/{id}/preview?sha256=...&page=1&sheet=...`：版本可核对的类型预览；PDF页码、XLSX工作表仅选择既有数据，不修改原文件。
- `GET /api/data-assets/{id}/preview?sha256=...`、`/content?sha256=...`：资料版本的类型预览／安全内嵌内容；必须提供SHA，仍逐次校验owner。HTML清洗、图片规范化；其他格式不提供原始内嵌内容。
- `GET /api/artifacts/{id}/manifest`：`.viz`的规范化声明、包摘要及资源清单；不含主机路径。
- `GET /api/artifacts/{id}/resources/{resource_id}/preview?sha256=...`、`/download?sha256=...`：父工件归属下的冻结资源，不能拿其他工件资源ID或伪造SHA代替。本下载端点不宣称支持Range或远程COG读取。

## 会话／上传文件与版本引用（第3步，离线验收完成）

2026-10-23：后端定向8文件116项、前端128项、类型／协议检查及生产构建通过。真实浏览器files15、speech15、uploads16、agri26、platform23、workspace41项通过，更新后的contract连续两次各13项通过；各次运行源码／构建未变，外部请求、页面和服务端错误均为0。模型／云ASR仍为离线替身，不代表真实云服务或整个平台后续阶段已验收；本轮没有运行全量pytest，之前全量收集曾受缺失的`tests_once.evaluation`阻塞。

验收应用在临时HOME和临时项目cwd启动，保留仓库导入路径但不加载真实项目Skill安装。手机截图等待弹窗有限动画结束并检查弹窗自身边界。旧contract一次直接设置隐藏文件input后未出现队列，底层触发未证实；当前通过可见按钮及Playwright文件选择器逐步检查队列／完成／附件卡片，并保存`upload-diagnostics.json`。连续通过不等于已证明或修复原间歇失败的生产根因。

- “浏览已有文件”、资料队列中的“引用／管理资料”以及文件工作区中的“会话／上传文件”打开同一个双目录弹窗。**会话目录**聚合输入、按任务隔离的工作文件、不可变工件和JSONL历史；**本人上传池**包含本人资料及原有媒体附件，不能读取其他用户文件。
- 新会话创建私有 `platform/sessions/{uid}/{sid}/{skill_inputs,skill_outputs,artifacts}/`。新任务工作目录位于 `skill_outputs/{run_id}/`，新工件归入该会话的 `artifacts/`。旧run目录与平铺工件通过显式存储版本保留可读，不迁走、覆盖或删除旧数据，也不硬编码主机 `/workspace`。
- 资料／已发布工件可“引用到本轮对话”，只增加引用卡片，不覆盖草稿或手选Skill、不自动发消息。发送支持文字、已校对附件和版本文件的组合，也支持仅引用文件。**如当前会话使用云模型，工具读取内容可能随对话外发**，请勿引用密钥或无权共享的数据。
- 引用绑定服务端owner、资产类型、ID和SHA-256；接受后把对应内容保存成会话 `skill_inputs/` 的不可变版本，普通文件工具只能读取。文件权限设为0400以减少误写，同版本重试复用原输入。该权限并非对同UID恶意代码的OS沙箱；可信Bash仍可能改权限，真实执行隔离另行交付。
- 每条消息最多10个资料／工件引用，连同旧附件原文件合计最多256 MiB；会话最多1000个版本输入，还受用户资料存储／磁盘配额限制。复制出来的版本输入计入资料存储，不偷偷扩大容量。
- 既有媒体附件**不能通过普通资料引用绕过校对**。上传池提供原件预览／下载及“回所属会话校对／引用”；原会话删除后仍保留本人原件下载，不虚构可继续引用的会话。原附件引用、转写同意和农事来源校验保持不变。
- 原链路的任务附件副本可从 `skill_inputs/attachments/{run_id}/` 逻辑视图查看，底层仍是对应任务的 `inputs/`，不搬动旧文件。可变工作文件需先发布成不可变工件，才可作为新的版本输入引用。
- 弹窗支持只读UTF-8前缀预览（256 KiB，截断会明示）和下载，不执行HTML／脚本。可以将资料／工件复制到同一会话中已结束、可编辑的任务，再用原工作区编辑／审批／运行；复制不执行、不覆盖同名目标，也不覆盖浏览器未保存草稿。复制仍受任务工作区文件大小限制，较大资料可用版本引用读取。
- `messages.jsonl` 是现有数据库的授权公开历史导出，不是另一套持续双写历史；不带私有 `model_content` 字段。引用详情只进入私有模型上下文与run请求，用户气泡仍显示原文及短文件名。
- 普通 prompt 增加可选 `file_refs: [{kind:"data"|"artifact",id,sha256}]`，HTTP／WS、请求指纹与原输入重试保持一致。只有对应修订被服务端接受后才清除引用；失败或结果未知时保留。

文件浏览API仍逐次校验登录、CSRF、owner/session和相对命名空间，不接受任意主机路径：

- `GET /api/session-files/{sid}?space=session|uploads&path=...`：有界列表（最多500项）。
- `GET /api/session-files/{sid}/file` 与 `/download`：同一命名空间中的只读预览／下载；下载不宣称支持Range。
- `POST /api/session-files/{sid}/import/{run_id}`：`{reference:{kind,id,sha256},path}`，仅新建工作副本，不覆盖、不执行。

## 文件工作区、脚本执行与后台任务

侧栏“文件工作区”既可打开会话／上传文件浏览器，也可选择所属任务；任务详情的“工作文件／运行输出”仍是原入口。这里只列举该用户的私有数据，不是仓库或主机文件系统。

### 查看与编辑

- 逐目录查看中间文件；每次最多展示500项，超限明确提示，可直接输入相对文件路径。
- 查看、创建或编辑不超过1 MiB的UTF-8文本／代码；二进制和大型文件只下载或发布，不伪装成可编辑文本。
- 文件读取返回SHA-256版本；保存须匹配读取时的版本。冲突返回409，服务器保留最新文件，本地草稿也不自动丢弃。新建不能覆盖已有文件。
- 运行中／停止中的目录只读；重启中断或停止未确认时不允许原地编辑。可在变化检测通过后复制输入到新任务执行。
- 未保存草稿按用户、会话、任务与路径保留在浏览器内存中，可从“未保存草稿”选择恢复；最多同时编辑20份未保存草稿。刷新会提醒，退出登录清除，不写入浏览器持久存储。
- 拒绝路径穿越、符号／硬链接、设备、命名管道、凭据路径和版本库内部文件。不提供任意主机路径、文件删除或任意重命名入口。

### 运行已保存脚本

1. 保存代码，展开“运行已保存的脚本”。首批支持已安装的Python、Node和shell；没有运行时不会自动安装。Python使用Web进程的解释器并开启无缓冲输出。
2. 核对入口、字符串JSON参数数组、要复制的相对文件／目录JSON数组及超时。目录和依赖需明确选择，不能假定整台主机或原项目会自动带入。
3. 点击“运行已保存版本”。服务器将所选输入保存为不可变快照，再复制到一个新的私有run目录，保留相对结构。输入合计最多64 MiB、1000个文件或目录；链接、输入变化或超限会整次拒绝，不静默漏文件。
4. 通过原生Bash工具的权限判断和同一审批卡运行，不额外调用模型。profile禁用Bash、shell_policy=deny或plan模式时不可执行；拒绝或超时不启动脚本。
5. 在“运行输出”查看stdout/stderr、退出码及最终状态。非零退出是失败，取消只有在受控进程停止确认后才显示为已取消；无法确认时报告失败与警告。

手动文件保存不意味着模型获得了自动修改或执行权限。确认执行前应审查脚本及所选依赖：SHA-256只说明版本一致，不证明代码安全；可信本机模式下，脚本仍具有宿主进程权限。“运行输出”是任务绑定的脚本输出面板，不提供不受限的交互式宿主shell。

### 日志与结果

- stdout/stderr按行保存，通过游标增量读取。服务端日志总量最多8 MiB（包含记录开销），单行超过8K字符或总量超限时明确标记截断；界面最多显示最近128K字符，可下载已保留日志。
- 仅保存实际进程输出，不记录stdin、环境、配置或思维链；对已知配置秘密值和常见凭据形状脱敏。这不是对任意敏感内容的识别保证，不要在脚本中主动打印凭据。
- 工作文件仍可修改；已发布artifact始终是不可变快照。任务结束且进程停止已确认后，用户可选择文件“发布为结果”，服务端重新核对版本并返回真实artifact_id；此操作不会自动发布整个目录。
- 原生`PublishArtifact`工具仍仅允许当前活动任务发布，不因手动发布接口而允许旧工具迟到发布。发布工件不代替农事预览、确认或正式保存。

### 后台、重连与重新执行

- 已接受的Agent／脚本任务可在切换对话、断开WebSocket或关闭浏览器后继续，前提是Web服务进程仍存活。待审批请求仍有5分钟超时；回来后只能回应仍有效的当前请求。
- 实时连接用会话实例ID和事件游标恢复未见事件，不能用旧卡片批准或停止新任务；最终任务状态、保留日志和工件从持久记录读取。实时文字超过内存窗口时明确提示，不伪称完整实时回放。
- 运行中的会话不可直接删除，须先停止并等待结束；删除请求不会偷偷释放一个仍在工作的worker。
- “重新执行”会创建关联的新run，重新检查当前配置、Skill、附件归属与校对版本，并重新审批；旧审批和密钥配置不会恢复。文件执行使用该次原始输入快照，“运行编辑后的文件”则是另一次明确动作。
- 重新执行可能再次产生副作用，也不保证模型生成内容完全相同；它不是断点续跑。旧任务或过大的请求缺少完整可恢复描述时，要求手动发起新任务，不从标题猜测输入。
- **Web服务重启后，未完成任务标记interrupted，不自动重放，不承诺原子进程已停止或继续，也不恢复模型／工具checkpoint。** 本轮没有持久worker队列、容器调度或多日无人值守续算；单次脚本超时可选1–3600秒。

`iwannagraduate/`是用户尚未审查的个人试验，不作为此工作台的可信模型、默认输入或业务Skill；本轮未接入预测、PCSE模拟或优化试验。

新增Interface仍逐次校验登录、CSRF和归属：

- `GET /api/runs/{id}/files?path=...`：任务目录条目。
- `GET /api/runs/{id}/file?path=...`：文件内容和版本；`download=1`提供原文件下载。
- `PUT /api/runs/{id}/file`：`{path,text,sha256}`条件保存，新建明确使用`sha256:null`。
- `POST /api/runs/{id}/execute`：经校验的脚本入口、运行时、参数、输入路径、版本、超时及请求幂等键。
- `POST /api/runs/{id}/retry`：只接受新的`request_key`，原输入由服务端恢复。
- `POST /api/runs/{id}/publish`：相对文件路径、当前SHA-256和可选标题。
- `GET /api/runs/{id}/logs?cursor=...`：本人任务的有限增量日志。

## 首个领域场景：农事存储边界

- 自然语言、补充回答和附件文字都进入普通聊天，不再通过独立农事草稿接口提取。
- `agri-structed`（显示名 `agri structed`）统一处理完整口述、零散多轮记录、保存后的补充与纠错。纯咨询不触发正式记账。
- 仅此农事 Skill 使用农事 SQLite；没有给其他 Skill 添加统一存储约定。领域模型、校验、事件合并和正式保存位于 `agri_structed/`，旧 `jjkingcode/agri/` 已移除。
- 数据结构和必填/选填说明见 `agri_structed/references/schema.md`。生育期、费用、整地和种植细节保持可选，不按空字段逐项逼问。`config.json` 已取消，辅助能力默认可用；联网或上传数据仍需相应授权。
- 正式档案默认仍是 `~/.jjkingcode/agri/agri.sqlite3`，附件位于相邻的 `attachments/`。部署者可通过 `JJKINGCODE_AGRI_DIR` 指定数据目录；删除旧代码包不等于删除这个用户数据目录。
- 农事实体记录由 SQLite 存储，附件保存在对应 `attachments` 目录。
- 天气档案仍可使用其原有 JSON 格式。CLI 输入／预览 JSON、记录导出 JSON、研究评测报告 JSON 都不是另一套正式调查存储。

## 原生 Skill 安装与配置

Skill 源码可继续留在当前仓库修改。框架按原生规则扫描当前工作目录的 `.jjkingcode/skills` 和用户的 `~/.jjkingcode/skills`，**不扫描仓库根目录**。在仓库根目录创建安装链接即可直接使用当前源码：

```bash
mkdir -p "$HOME/.jjkingcode/skills"
ln -s "$PWD/agri_structed" "$HOME/.jjkingcode/skills/agri_structed"
```

如果目标已经存在，先检查其来源；不要用强制覆盖安装命令。Web 通过实际发现的 Skill 路径注册 `AgriRead`、`AgriPreview`、`AgriCommit`，没有仓库根目录兜底加载或旧 `AgriService` 回退。

安装目录使用 `agri_structed`，调用名来自 `SKILL.md` frontmatter 的 `name: agri-structed`。农事数据库接入只识别这套明确契约，不按目录名、农业关键词或未知重命名猜测 schema；其他 Skill 仍由通用技能中心发现和执行。元数据发现不会导入 Skill Python，也不代表数据库或云连接已验收。

在仓库根目录安装 `agent-web` 与 `agent-web-media` 可选依赖。媒体依赖包含 DashScope SDK、本地文档解析器及图片处理库。MP3、WebM、Ogg、M4A 等音频转换还需要服务器安装 FFmpeg；没有 FFmpeg 时，可上传已经符合 16 kHz、单声道、16-bit PCM 要求的 WAV。

Web 语音引擎与聊天模型、图片识别各自配置。选择云端引擎后，在语音设置中填写该引擎的专用凭据；密码框保存后清空，状态接口不返回密钥。受支持的引擎可显式复用已有聊天凭据。部署者已有的 `DASHSCOPE_API_KEY` 可供 DashScope 使用，但不会自动启用云端语音。

“已配置／可用”表示找到了配置和依赖，不代表已完成真实联调。

## 预览、确认与正式保存

需要查看、整理或引用媒体附件文字时，展开输入区的“附件校对与引用”。文档可在本地提取文字；音频转写、图片识别仍需单独同意外发，校对及引用不等于正式保存。该区域复用已有附件状态，不重复提供上传入口。

1. 在普通聊天描述农事。Agent 使用统一 Skill；预览同时展示最多两个可选补充问题，缺日期、品种、面积等不一概阻止保存。
2. Skill 调用 `AgriPreview`，只读校验、保留原单位和数量基准，并展示计算视图；预览不创建数据库。地块、作物、作季不明的记录可经确认后单独写入 `pending_records`，不虚构正式归属；补齐后通过 `record_id` 预览并归档。
3. 用户核对原文、来源、标准用量、警告、未知项与预览编号。子 Skill 返回预览后结束；外层对话才能调用 `AgriCommit`。本次保持原有确认卡片及聊天状态逻辑，不新增按钮。
4. 正式提交必须通过当前请求的原生审批卡，即使开启自动批准也不能跳过。拒绝、取消、超时或停止均不保存。
5. 提交重新校验并在 SQLite 事务中检查作季版本；旧快照不能覆盖新版本，相同提交键幂等。只有返回 `status="saved"` 和真实 `record_id` 后才报告保存成功，看板随之刷新。

Web 身份来自服务端登录会话，不接受模型或请求正文自报的 `user_id`。预览绑定用户和会话，审批绑定一次性请求编号，旧审批卡不能批准新的提交。附件也必须归当前用户及会话所有。

本地 CLI 仍可用 Skill 内的 `cli.py` 预览／提交，提交需要交互式终端输入“确认保存”，不提供免确认选项。本地身份是 `local:<操作系统 uid>`，与 Web 登录账户不同，不会自动把本地档案当成某个 Web 用户的记录。

## 多文件、拍照与分块续传

输入区支持多选文件与“拍照／选图片”（设备不支持拍照时使用普通选图），队列最多10项、最多2项并发。

- **聊天附件**沿用 8 MiB 上限、文本 32K 字符、云处理同意／校对及最多 5 个引用规则。图片上传后会加入原图引用；音视频不自动识别，可手工整理或主动转写，选择云端时需单独同意外发。上传、引用和校对均不会自动发送消息或正式记农事。
- **资料文件**使用独立私有存储，不塞进农事附件表或模型正文；默认每文件128 MiB，部署者可用 `JJKINGCODE_DATA_UPLOAD_MAX_BYTES` 调整，最高512 MiB。当前网页不提供用途选择器，按扩展名和8 MiB阈值自动分类：不超过8 MiB的图片／音视频进入附件通道并继续校验支持类型，其余文件（含TXT、PDF、XLSX、GIS等）进入资料通道。资料上传完成后加入本轮引用，发送前可取消，不自动发送。
- 每块约750 KiB。浏览器逐块用WebCrypto计算全部原文件分块SHA-256，服务端记录并验证；不读取128 MiB整文件到单个缓冲，也不把分块摘要冒充整文件SHA。完成后服务端给出真实整文件SHA-256。
- 每项显示指纹计算、字节发送、服务端确认、校验／解析和最终结果；字节100%并不表示已上传成功。支持单项／全部取消、失败重试与未知结果核实；响应丢失时沿用原请求身份，不盲目重复创建附件。
- 刷新后点击“恢复上传记录”，重新选择原文件。核对全部原始分块指纹后只补传缺块，同名同大小但内容不同的文件不能混入原上传。旧记录缺完整指纹时须取消后新传。
- File对象仅在内存中；退出登录中止传输并清理客户端状态，服务端暂存由TTL回收。切会话不把A文件放入B。离开未完成上传会提醒，刷新后不能无感访问本地文件。
- 服务端初始每用户4个活动intent，媒体暂存32 MiB、资料暂存256 MiB、无活动30分钟过期；**为分块与拼装文件同时存在预留两份空间**。因此大文件可能需要先完成其他上传再重试。另有全局暂存、用户资料存储和磁盘空间限制，真实限额见 `/api/uploads/limits`。
- 取消只清本次暂存；若取消时已经提交成功，会报告已完成，不静默删文件。“移出队列／清理已结束项目”也不会删除服务端文件。资料可核验下载；新增会话文件浏览和版本引用见前节，已完成第3步离线验收，不代表后续GIS／栅格和执行隔离已交付。

接口（仍使用登录、CSRF与owner/session校验）：

- `GET /api/uploads/limits`、`POST /api/uploads`、`GET /api/uploads?session_id=...`、`GET /api/uploads/{id}`。
- `PUT /api/uploads/{id}/chunks/{number}`：二进制小块与 `X-Chunk-SHA256`，单块不超过750 KiB。
- `POST /api/uploads/{id}/finalize`：空JSON对象；`DELETE /api/uploads/{id}`：取消并核实是否已完成。
- `GET /api/data-assets`、`/{id}`、`/{id}/download`：本人资料元数据及校验后下载；此下载端点不支持Range，不冒充COG局部读取。

数据库沿用 web.db。私有分块与资料分开存储。HTTP 中间件聚合每个有界请求，单次请求上限为 12 MiB。

## 实时语音输入

输入区只保留一个“实时语音输入”按钮；用户上传的音频在附件卡片上单独点击“录音转写”。

1. 未选择云语音时，麦克风和附件转写默认使用唯一的本地引擎 X-ASR。也可以在“设置 → 语音识别设置”选择云端引擎；首次使用或变更目标后确认实际外发目标，同一目标确认后不重复询问。
2. 应用在申请麦克风前检查所选后端的配置和依赖。实时录入需要安全上下文及 AudioWorklet；不支持时可以上传录音。本地模式显示“已开始收音，可以说话”后无需等红键：启动期间仅在浏览器内存中暂存最多 10 秒音频，识别就绪后按顺序发送。此时点“停止收音”仍会处理已录到的内容；取消、切换会话或失败时丢弃未发送的音频。云端流程不使用这段启动缓存。
3. 通过独立 `/ws/speech` 发送 16 kHz、单声道、PCM16 LE。中间结果更新同一片段，最终结果去重；文字插入开始时选择的位置，不会自动发送或正式保存。
4. 可以停止并核对，也可撤销本次填入。录入期间手动编辑后保留新草稿，后续识别单独显示，只有主动选择才插入；切换会话/用户后旧结果失效。
5. 点击发送会先有限等待停止和最终结果，再读取当前草稿。失败或断线保留已填文字、不自动重连/重播，默认不保存这段音频，不能从服务端找回原始录音。

服务端每用户最多 1 路、全局 2 路、每路最长 15 分钟，并限制速率、字节、结果和缓冲。本地 X-ASR 原生流式出字，麦克风和附件共用 1 个本地推理名额；本地和云端识别均使用可终止的进程。DashScope 的可选 `workspace_id` 只接受单个 DNS 标签，连接限定官方主机且不跟随重定向。

**本地部署**：安装 `agent-web-local-speech` 可选依赖，将 `JJKINGCODE_XASR_MODEL_DIR` 指向服务端已准备的绝对目录。目录应包含已选型的 [X-ASR 中英 480 ms INT8（带标点）](https://k2-fsa.github.io/sherpa/onnx/x-asr/index.html) 的 `encoder.int8.onnx`、`decoder.onnx`、`joiner.int8.onnx` 和 `tokens.txt`。应用不下载权重；依赖或模型缺失时显示未就绪，不回退到其他引擎。旧本地引擎配置读取时映射到 X-ASR，无需修改历史会话。热词只在支持它的云端适配器中使用；个人词表仍需明确允许外发。

`GET /api/speech/capabilities?session_id=...` 返回当前引擎和目标指纹，不探测云服务。云端实时开始消息必须携带 `cloud_consent: true` 和 `target_fingerprint`；服务端核对首包、当前实际目标及已保存的确认三者一致后才启动识别。旧网页需升级到配套前端，旧目标确认需重新保存一次。真实云端权限、地域、额度和识别质量仍需独立联调。

## 媒体处理范围

- TXT/CSV/JSON：本地提取。
- PDF/XLSX：受限子进程本地解析，不发送到云端。扫描 PDF 没有可提取文字时提示手工整理或 OCR，不自动外发。
- 音频附件：默认用本地 X-ASR；选中的云端引擎支持文件转写时，仍在附件上单独确认外发。仅支持实时的云端引擎可在附件上显式改用已就绪的本地转写。保存聊天模型密钥不会改变语音引擎。
- 图片：确认当前模型支持图像输入时，图片随聊天原生发送。否则可使用本地 OCR（仅文字），也可在设置的“识图模型”选择支持图像的备用模型，明确同意发送到该连接后再识别。模型与密钥各自配置；添加密钥不会自动选择或切换模型。
- 视频：不提供内容理解。MP4/M4A 等容器支持提取音轨，不表示能够识别视频画面。

### 语音与文件操作

1. 在当前对话上传音频。上传只保存到本应用，不会自动发给云端；麦克风权限只在主动启动实时语音时申请。
2. 点击“录音转写”。本地后端直接处理；云端后端显示所选目标，确认后才发送，可能产生费用。
3. 应用将音轨转换成所选后端需要的格式，保留原附件和转写结果；时间戳只在后端实际返回时显示。失败不会自动换后端或重试。
4. 识别文字填入校对框后，可点击“撤销本次识别填入”恢复此前的本地文字与光标位置；这不会修改服务端附件或正式记录。若识别期间已手工编辑，会保留编辑并提供“使用本次识别文本”；继续手工修改或保存后不再提供旧快照撤销，避免丢失后续编辑。
5. 校对数字、日期、单位、地块、品种和肥料名称，点击“保存校对文本”。未经校对保存的云端文字不能作为农事来源。保存期间继续编辑时，仅提交点击保存时的文字，新编辑需再次保存。
6. 点击“引用到聊天”，随下一条普通消息发送。Agent 使用已核对的文字生成预览、追问和确认；上传、转写、提取或保存校对文本都不等于正式农事保存。

PDF/XLSX 的“本地提取文字”和图片的“本地 OCR”不会将原件发送到外部服务。备用模型识图会展示实际目标，只有确认后才外发图片。提取或识别失败仍保留原附件和手工整理入口。单个附件上限为 8 MiB，实时语音及附件音轨均限 15 分钟。

## HTTP 与聊天接口

- 聊天统一走 WebSocket `prompt` 或 HTTP `/api/prompt`，支持本轮 `attachment_ids`。请求保留用户原文；附件-only时可以为空，默认整理指令由后端生成。
- 用户气泡、刷新后的历史及聊天导出只显示原文／默认提示与附件文件名，不附加正文。完整附件输入以私有 `model_content` 保存，仅用于所属用户会话的模型历史重载，不通过历史HTTP接口返回。旧格式消息只在有对应任务来源且格式精确匹配时投影为短显示，不改写原始数据。
- “记农事”在聊天输入区展示可收起的指引，不覆盖草稿、placeholder或已手选Skill；缺项继续追问，预览与明确确认仍是正式保存的必要步骤。
- 网页多文件／录音上传使用 `/api/uploads` intent与小块协议；旧 `/api/attachments` JSON Base64接口保留兼容，不是multipart。两者均保持整个单请求上限12 MiB。
- 附件读取／处理走 `/api/attachments/{id}` 及其 `/metadata`、`/transcribe`、`/extract`、`/transcript` 子路径。
- 农事看板只读：`/api/agri/capabilities`、`/api/agri/context`、`/api/agri/records`、`/api/agri/records/{id}`、`/api/agri/records/{id}/export`。
- 原 `/api/agri/drafts...` 和 `/api/agri/attachments...` 不再提供兼容回退。

## 验收边界

离线测试用模拟 DashScope 响应检查调用契约、授权、凭据隔离、错误处理、校对保护和会话切换；本地 PDF/XLSX 使用生成样本解析。测试不使用真实 API Key 或用户音频。

真实阿里云连接、账户计费、方言及农业术语识别质量，需要部署者使用有效的新密钥另行验收。不要把密钥写进代码、提交到仓库或发送给浏览器。已经出现在聊天/日志中的密钥应撤销并换新。

### 可重复运行的离线浏览器验收

消息显示、重启后的附件上下文、桌面／手机“记农事”指引及实际 React Markdown 渲染：

```bash
.venv/bin/python tests/browser_web_contract_acceptance.py
```

该脚本使用数万字符的生成附件，核对气泡、刷新、导出与服务重启后的模型历史；检查代码原字符、HTML字面量、危险链接及流式片段。仅provider stream为离线替身，真实FastAPI／Uvicorn、鉴权、SQLite、附件与React Markdown参与验收；不使用真实农户数据。前端单元测试另对攻击文本的每一个流式前缀运行实际 React 渲染断言。现代浏览器驱动记录源代码与构建产物 SHA-256，运行期间发生变化会明确判为失败。

文件工作区与后台任务的真实联动：

```bash
.venv/bin/python tests/browser_workspace_acceptance.py
```

该脚本复用非农事离线Skill生成初始文件，再实际新建／编辑／保存脚本、拒绝／批准原生执行、读取实时stdout/stderr、切换会话后返回、发布结果、用原始快照重新执行，并验证非零退出、取消、跨用户隔离和手机草稿。服务重启验收只在等待审批且尚未启动脚本时进行，检查中断标记、旧审批失效及新审批下的手动重新执行；不会启动研究算法或留下用于测试重启的孤儿脚本。详细结果、日志及截图保存在新建的临时目录。

平台结果工作区使用真实本地 ECharts／Leaflet，而非图表或地图替身：

```bash
.venv/bin/python tests/browser_platform_acceptance.py
```

该脚本在临时 HOME 安装一个非农事验收 Skill，真实执行 Bash 生成 CSV、图表 JSON、GeoJSON、HTML 和 PNG，再经原生工具发布、SQLite登记、浏览器预览/下载。覆盖图表数值表与图例、明暗主题、PNG导出、地图属性和临时选区导出、viewer销毁、跨用户404、历史恢复及手机布局。仅模型提供者使用离线替身，不安装依赖、不调用付费服务；示例数据明确不是实测或真实预测。若发现 Windows 已挂载中文字体，仅为 Chromium 配置临时 fontconfig，不修改系统字体。

固定版本运行资源由 npm lockfile 和实际构建的 `dist/assets/` 提供；ECharts 的 Apache-2.0 LICENSE/NOTICE 和 Leaflet 的 BSD-2-Clause LICENSE 随 `dist/licenses/` 分发。`static/vendor/` 仅保留构建所需的两库许可证原件，不再提供旧库运行副本。运行中的网页只加载本地资源，不连接 CDN 或参考网站。

原有农事全链路验收继续独立保留。在仓库根目录执行：

```bash
.venv/bin/python tests/browser_agri_acceptance.py
# 也可指定一个尚不存在的结果目录：
.venv/bin/python tests/browser_agri_acceptance.py --output /tmp/agri-acceptance-run
```

需预先安装 Playwright 和 Chromium；脚本不会自动安装依赖、下载浏览器或调用真实云端服务。浏览器沿用本机已安装的 Chromium，应用子进程则使用新建的临时 HOME、SQLite 和模拟模型响应，不读取仓库 `.env`。不要为整个启动命令指定空 HOME，以免找不到已安装的浏览器。

验收实际注册登录、发送并停止回复、检查危险 Markdown、配置测试用 Qwen 密钥、点击录音、上传合成音频、取消／同意外发、校对并引用文字，经真实 Agent 和原生 Skill 生成预览、补充用量，拒绝后验证未写库，再明确确认保存并查询历史。事件 ID 贯穿补充与正式记录；标准用量由后端重算。模型和云端提供者使用离线替身，本地品种辅助脚本通过真实 Bash 工具调用；不以此证明真实模型提取准确率。

结果目录保留 `result.json`、`server.log` 和关键截图；成功或失败都会停止应用子进程，不覆盖已有结果目录。默认结果位于新建的 `/tmp/agri-acceptance-*`；需要长期保留时自行指定持久目录。缺少中文字体会影响截图字形，不代表已经完成视觉验收；可只为验收进程配置已有中文字体，不必更改系统配置。

### 评测套件

`tests_progress/test.py` 基于真实农户多轮口述用例（`tests_progress/case.py`），对统一农事结构执行离线契约验证与快照回读校验。每个案例使用临时工作区和临时 SQLite；验证 `AgriPreview` 事实预览、两阶段确认审批与 `AgriCommit` 落盘。保存判定来自提交结果和 SQLite 实际读取。

报告中的 `actual.json` 是已确认 SQLite 记录的评测快照。文件工具禁止写出案例临时目录；Bash 仅切换临时工作目录，**不是安全沙箱**，运行真实研究测评仍须使用受控环境。完整研究测评会调用付费模型；离线回归和 `--help` 不会调用。

