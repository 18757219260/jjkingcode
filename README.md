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