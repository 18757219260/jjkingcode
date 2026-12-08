# 农业科研 Agent 工作台（Web）

面向本机单用户的科研工作台：后端基于 FastAPI / Uvicorn 复用原生 `ChatSession`、Skill 调度与审批机制（`web/asgi.py`、`web/protocol.py`、`web/routers/`），前端基于 React 19、TypeScript、Vite、Tailwind CSS 与 Zustand（`web/frontend/`），构建后由 Python 直接托管 `web/dist/` 静态资源。

---

## 安装、构建与启动

Python 可选依赖组（定义于根目录 `pyproject.toml`）：
- `agent-web`：Web 服务基础依赖（FastAPI、Uvicorn、SQLAlchemy、cryptography 等）。
- `agent-web-media`：DashScope SDK、PDF/XLSX 解析与 Pillow 图像处理。
- `agent-web-local-speech`：本地实时与录音语音识别依赖（`sherpa-onnx`）。
- `agent-web-gis` / `agent-web-raster`：矢量格式转换（`pyshp`/`pyproj`/`shapely`）与栅格切片/像元查询（`rasterio`）。
- 音视频解码（MP3/WebM/Ogg/M4A/MP4）：需在服务端安装 FFmpeg；无 FFmpeg 时支持 16 kHz 单声道 16-bit PCM WAV。

在仓库根目录执行构建、打包与启动（开发构建需 Python 与 Node，生产运行仅需单进程 Python）：

```bash
# 1. 导出前后端共享协议，完成类型检查、单测与生产构建
.venv/bin/python -m jjkingcode.web.export_protocol
npm --prefix jjkingcode/web/frontend ci
npm --prefix jjkingcode/web/frontend run typecheck
npm --prefix jjkingcode/web/frontend test
npm --prefix jjkingcode/web/frontend run build

# 2. 单进程启动工作台（CLI 或显式 ASGI 入口）
.venv/bin/python -m jjkingcode.web --host 127.0.0.1 --port 8080
.venv/bin/uvicorn jjkingcode.web.asgi:app --host 127.0.0.1 --port 8080 --workers 1 --ws-max-size 262144

# 3. 可选：构建发行 wheel（发行名 agri-structured-note==0.1.0）
.venv/bin/python -m pip wheel --no-index --no-deps --no-build-isolation --wheel-dir dist .
```

首页与 `/chat` 启动时会校验 `web/dist/build-info.json` 中的 `protocol_sha256`，产物缺失或协议过期时返回 `503`。

农事结构化 `agri-structed` 随 JjKingCode 内置，由 `jjkingcode/domains/agri_structed/` 提供。可从技能中心选择，或在对话中输入 `/agri-structed`；无需安装插件或创建软链接。升级时原农事数据库保留在原位置。旧版 `~/.jjkingcode/skills/agri_structed` 软链接不再需要；如果已经断开，可自行清理。Claude Code 使用其独立的 Skill 目录，不受 JjKingCode 内置注册影响。

---

## 关键环境变量

| 变量 | 用途 | 默认值 / 说明 |
| --- | --- | --- |
| `JJKINGCODE_WEB_ALLOWED_ORIGINS` | 反向代理公开访问来源白名单 | 默认仅允许同源及本地 Vite 开发端口 `5173` |
| `JJKINGCODE_XASR_MODEL_DIR` | 本地 X-ASR 模型权重绝对目录 | 需包含 `encoder*.onnx`、`decoder*.onnx`、`joiner*.onnx`、`tokens.txt` |
| `JJKINGCODE_XASR_PROVIDER` / `NUM_THREADS` / `AS_LIMIT_MB` | X-ASR 推理后端、线程数与虚拟内存上限 | `cpu` / `2` / `3072` |
| `JJKINGCODE_DASHSCOPE_REGION` | DashScope 百炼 Workspace 接入地域标签 | `cn-beijing` |
| `JJKINGCODE_AGRI_DIR` | 农事 SQLite 与附件存储目录 | `~/.jjkingcode/agri`（库名 `agri.sqlite3`） |
| `JJKINGCODE_GEOCODER_HOST` | 基于 OSM 的 Nominatim 兼容地名搜索主机 | `nominatim.openstreetmap.org`，设为 `off` 关闭 |
| `JJKINGCODE_ARTIFACT_MAX_BYTES` | 单个发布工件大小上限 | 默认 `64 MiB`，可调至最高 `512 MiB` |
| `JJKINGCODE_DATA_UPLOAD_MAX_BYTES` | 单个资料分块上传大小上限 | 默认 `128 MiB`，可调至最高 `512 MiB` |
| `REQUESTY_API_KEY` / `RUNCRATE_API_KEY` | 部署级默认网关密钥 | 固定对接官方网关端点，用户亦可在设置页独立覆盖 |

---

## 核心功能模块

### 1. 模型连接、网关与预算
- 支持直连主流厂商与 Requesty / Runcrate 固定网关（格式 `requesty/<完整上游模型ID>`）。通过 `POST /api/models/refresh` 按需拉取当前凭据可见目录（上限 `2 MiB` / `5000` 模型，隔离缓存 `5` 分钟）。
- 支持会话级 `session_token_budget`、`session_cost_budget` 与单轮 `max_model_requests_per_run`（默认 `50`，范围 `1–500`）。用量按票据幂等记入 `quota/usage.sqlite3`，用户可在配置中显式声明当前模型 ID 的单价（`model_pricing`）与上下文上限（`model_limits`）。

### 2. 按需表单交互（`AskUserQuestion`）
- 模型可在信息缺失时声明 `version=1` 表单或任务内相对路径 `form_file`（最多 `32` 字段 / `200` 选项 / `64 KiB`），支持 `text`、`textarea`、`number`、`date`、`select`、`radio`、`checkbox`、`multiselect`。
- 提交工具卡后立即返回 `interaction_id` 并结束本轮；用户提交或取消时校验所有者、表单指纹（`schema_sha256`）与 `request_key`，原子开启关联新轮次。

### 3. 文件上传、工作区、脚本执行与成果发布
- **分块上传与版本引用**：前端统一多文件队列支持浏览器端每块约 `750 KiB` 的 WebCrypto SHA-256 校验与断点续传；8 MiB 以内音视频/图片自动归入聊天附件，其余进入私有资料池，可在聊天或工作区按版本 SHA-256 引用/导入。
- **受控编辑与脚本运行**：工作区支持 `1 MiB` 以内 UTF-8 文件的条件保存（校验 `sha256` 防覆盖）。Agent 在所属项目目录处理文件；显式脚本任务冻结选定输入，在独立任务目录按当前权限执行本机 Python / Node / Shell（超时 `1–3600` 秒，服务端日志上限 `8 MiB`）。
- **成果发布（`PublishArtifact`）**：支持单文件或单次 `1–20` 项批量发布（单任务上限 `50` 件），支持文本/表格（上限 `200` 行 × `32` 列）、PDF 按页文字、XLSX 工作表、安全静态 HTML（沙箱 iframe + 严格 CSP）、图表 JSON、GeoJSON、GeoTIFF 与 `.viz` 包。

### 4. 图表、`.viz` 冻结包与地图服务
- **图表与 `.viz`**：支持 `line` / `bar` / `scatter` 单纵轴图表（`x` 最多 `5000` 项），以及打包父声明和最多 `20` 个本地矢量/栅格依赖文件的不可变 `.viz` 快照包。
- **本地地图与栅格**：内置 Leaflet 1.9.4 支持 WGS84 GeoJSON 查看（上限 `1000` 要素 / `20000` 顶点）、SHP/KML/GPX/ZIP 受限子进程导入、临时绘图与选区引用（快照上限 `64 KiB` / `50` 要素 / `4000` 顶点）；启用 `agent-web-raster` 时支持 GeoTIFF 单波段/RGB XYZ 切片与点击像元物理值查询。
- **在线底图与搜索**：支持天地图、高德（官方 JSAPI v2 适配 + 后端安全密钥代理，显示副本做 GCJ02 近似转换并保留 WGS84 原值）、OSM 与 Esri；仅在用户逐项确认联网与授权后由受限 SSRF 防护 worker 出站请求。地名搜索（Nominatim）与浏览器单次定位均需明确触发与确认。

### 5. 语音识别与媒体处理
- **统一语音引擎**：麦克风与音频附件共用同一引擎配置；默认启用本地流式引擎 X-ASR（独立可终止子进程，共享单并发推理槽位）。
- **云端多厂商语音**：支持 DashScope、火山引擎 v3、科大讯飞（标准/大模型）、百度千帆、Deepgram、OpenAI 与 Gemini Live；所有云端后端均配置多字段加密凭据，需用户在设置或首次开麦时确认目标指纹（变更端点/模型后重新确认），并支持专业词包与个人热词外发边界控制，聊天模型密钥仅在显式勾选后复用。
- **媒体与识图流**：图片附件（单文件 `8 MiB` 以内）直接上传至当前会话输入区并以紧凑标签附带发送，支持当前模型原生看图、备用识图模型或本地 OCR；音频（单文件 `8 MiB` / 时长 `15` 分钟以内）转写结果经校对后可引用进入对话与农事记录。

### 6. 农事领域 Skill（`agri-structed`）
- 口述、多轮追问与已校对附件统一在普通对话中由 `agri-structed` 解析。`AgriPreview` 将当前草稿持久化在独立的 `review_drafts.sqlite3`（24 小时有效），不写入业务台账。会话底部的「待核对农事草稿」可在服务重启后重新打开；有精确匹配的字段原词时可查看对应附件，若转写提供可信时间段，还可定位原音。没有坐标或有歧义时只显示附件级定位，不推断时间。
- 在草稿卡显式确认所显示的版本，或在对话中逐次审批对应的 `AgriCommit`，都可保存。同一事务负责草稿去重与作季校验；通用自动审批不代替本次农事确认。附件校对发生变更时拒绝入库并提示重新生成草稿；已经入库但回执丢失时，重复确认返回同一记录。未明确归属的记录存入 `pending_records`。

### 7. 可审阅的 XLSX 成果

1. 在同一任务工作目录准备汇总脚本、两份或多份 `.xlsx` 和声明文件（例 `review.json`）。如果工作簿在上传库或会话输入区，选中可编辑的任务后，用「复制到当前任务」复制到脚本使用的相对路径。脚本输出到新路径；声明每个需要审阅的结果单元格和它实际依赖的来源。示例：

   ```json
   {"version": 1, "output": "summary.xlsx", "cells": [
     {"sheet": "汇总", "cell": "B2", "sources": [
       {"path": "inputs/a.xlsx", "sheet": "原表", "cell": "B2"},
       {"path": "inputs/b.xlsx", "sheet": "原表", "cell": "B2"}
     ]}
   ]}
   ```

2. 在任务的「工作文件」打开脚本，勾选输入文件作为依赖，在「运行脚本」中填写可审阅 XLSX 声明路径。任务会冻结来源和脚本，经既有执行权限运行，在退出成功后自动发布声明的工作簿。
3. 打开成果，点击有下划线的单元格查看来源文件、工作表、精确坐标和冻结值。确认纠错后，在新的独立任务目录以同一脚本重算，原工作簿、原输入、原成果保持不变；新工件展示已声明结果的差异和原成果入口。以脚本为重跑单位，不执行其他任务，也不依赖模型猜测计算关系。

首版只改冻结副本中的字面单元格（数字、文本、布尔或空白）。含公式的来源工作簿不在线改写，以免破坏公式缓存；可先准备纯数值副本。运行一次最多声明128个结果单元格、8份来源工作簿，每份不超过8 MiB。

---

### 8. 跨会话找回已发布结果

在任务中用 `PublishArtifact` 发布文件时，可指定归档范围，例如 `{"file_path":"summary.xlsx","scope_key":"project:q2","provenance":{"inputs":["a.xlsx","b.xlsx"]}}`。在**同一项目**的其他对话打开「文件 → 已发布结果」，输入 `project:q2` 查找，即可预览或下载原件。批量发布可在顶层指定相同范围，也可逐项指定。范围键是标签，不授予额外权限；溯源只填写可展示的标签、输入版本与处理参数，不填密钥或私有链接。未归档的旧结果仍可从原任务打开。

## 主要接口分组

本机单用户，无登录密码或 JWT。`GET /api/auth/bootstrap` 初始化当前工作台；HTTP 校验 Host 和来源，写操作及 WebSocket 仍需 CSRF 校验。不要将此工作台直接暴露到公网。
- **会话与实时通道**：`WS /ws`、`WS /ws/speech`、`/api/sessions*`、`/api/prompt`、`/api/config`、`/api/models*`。
- **交互、任务与工件**：`/api/interactions/{id}*`、`/api/runs*`（含 `/files`、`/file`、`/execute`、`/retry`、`/publish`、`/logs`）、`/api/artifacts*`、`/api/data-assets*`、`/api/platform/capabilities`、`/api/skills`。
- **上传与媒体语音**：`/api/uploads*`、`/api/session-files/{sid}*`、`/api/attachments*`、`/api/speech/capabilities`、`/api/speech/credentials/{backend_id}`。
- **地图与农事**：`/api/map-capabilities/{sid}`、`/api/map-providers*`、`/api/map-tiles*`、`/api/map-amap*`、`/api/map-search/{sid}`、`/api/map-imports/{sid}`、`/api/map-packets/{sid}*`；`/api/agri/records*` 用于查询和导出，`/api/agri/drafts/{sid}*` 用于草稿审阅和显式确认。

---

## 安全边界与运维说明

- **单进程部署**：仅绑定回环地址，Uvicorn 保持 `--workers 1`。同一个 `web.db` 同时只允许一个 Web 实例；打开数据库查询不会中断任务。服务重启后，未完成任务标为 `interrupted`，旧审批失效，已发布的工件保留。中断不会撤销已经执行的操作；核对结果后可用原输入快照手动重试。**升级前先停止旧版实例并备份数据库、附件与工件**：旧版不持有新实例锁；当前程序会重建不兼容的 Web 数据库且不生成备份；需要保留原库时，可先通过 `JJKINGCODE_WEB_DB` 指向新的数据库路径。
- **执行隔离**：默认以当前进程权限执行可信脚本。可按需配置 Bubblewrap 与系统资源上限；这不会把本机工作台变成多用户服务。
- **凭据**：凭据在后端配置（环境变量、加密存储或会话内存），不会从服务端配置接口回传给浏览器。

---

## 常用验收与回归命令

```bash
# 协议与前端验证
.venv/bin/python -m jjkingcode.web.export_protocol --check
npm --prefix jjkingcode/web/frontend test

# Web、语音、媒体与发行回归
.venv/bin/pytest -q tests/test_speech_backends.py tests/test_speech_adapters_and_hotwords.py tests/test_web_speech.py tests/test_agri_web.py tests/test_web_distribution.py

# 无侵入黑盒浏览器验收（可选 scenario: platform / agri / workspace / contract / speech / uploads / files / preview / maps / gis / raster）
.venv/bin/python tests/browser_modern_acceptance.py --scenario platform

# 草稿重启与 XLSX 纠错闭环：需要已有 Playwright/Chromium 与临时构建产物
.venv/bin/python tests/browser_review_acceptance.py --dist /path/to/staged/dist

# 发行包完整性与离线启动验收（需预先存在已构建 dist，output 目录须事先不存在）
.venv/bin/python -I tests/release_distribution_acceptance.py --output /tmp/web-release-check
```
