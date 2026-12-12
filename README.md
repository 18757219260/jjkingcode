# 农事信息结构化与科研 Agent 工作台

面向农事信息结构化与科研试验的本地 Agent 工作台。支持农事结构化 Skill、扩展任务执行、数据预览与离线验收。

## 启动与运行

完整的构建、配置、媒体处理及 Skill 安装说明见 [工作台文档](jjkingcode/web/README.md)。

* **后端服务**：FastAPI / Uvicorn 单进程托管前端构建产物（`jjkingcode/web/dist/`）。
* **启动命令**：
  ```bash
  python -m jjkingcode.web --host 127.0.0.1 --port 8080
  ```
* **技术栈**：
  * 前端：React、TypeScript、Vite、Tailwind、Zustand、ECharts、Leaflet。
  * 后端：FastAPI、SQLAlchemy / SQLite。

## 数据确认与安全边界

* **正式保存规则**：所有识别、校对与工件解析结果必须经人工核对预览并确认后方可写入生产数据库，不执行无确认的自动写入。
* **运行边界**：当前版本面向本机及可信局域网环境，工具在宿主机本地权限下执行，非操作系统沙箱。

## 目录结构

* `jjkingcode/`：核心 Agent 运行时、农事结构化领域包（`domains/agri_structed/`）与 Web 工作台（`web/`）。
* `phone_test/`：手机端远程访问与隧道启动器（`python -m phone_test`）。
* `iwannagraduate/`：科研试验与学习模块，含 `ricegym/`、`surrogate_model/`（各自带 `pyproject.toml`）及个人学习笔记 `learning/`（已忽略）。
* `docs/`：课题说明、接口汇总与农事数据参考资料（`docs/references/`）。
* `geo_data/`：本地空间遥感与矢量数据集（46 GB，已通过 `.gitignore` 与 `.vscode/settings.json` 排除）。
* `jjkingcode_workspace/`：工作台运行时的项目输入（`inputs/`）与产出目录（`outputs/`，已忽略）。
* `tests/`：本地离线与集成测试集（全仓测试文件均在 `.gitignore` 中忽略，仅本地保留）。

若需在同一虚拟环境中同时安装全部科研建模依赖，可执行：

```bash
uv pip install --python .venv/bin/python -e ".[agent-web,research]"
```