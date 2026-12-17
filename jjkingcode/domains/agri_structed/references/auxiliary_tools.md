# 土壤、历史天气与品种参考查询

## 1. 作季环境参考自动入库（主路径）

作季的**历史气象**（`season_weather_daily`：最高/最低/平均温、降水、太阳辐射、日照时数、风速、相对湿度、露点、水汽压、ET0 等 SI 物理量，模型无关，适配 CropGrow / APSIM / DSSAT / WOFOST）与 **5 层土壤剖面参考**（`season_soil_layers`：0–5 / 5–15 / 15–30 / 30–60 / 60–100 cm 质地、容重、有机碳/有机质、pH、全氮、CEC、田间持水量与凋萎系数）由宿主侧按作季自动同步写入 SQLite，**无需手动运行脚本或写本地文件**，也不需要农户两阶段确认。

- **触发条件**：作季具备有效坐标（优先 `confirmed` 实种质心，回退 `candidate` 候选池或农场池）即自动拉取土壤；同时具备日期窗口（`seasons.start_date`/`end_date`，未填时自动回退至有效农事事件区间）即自动同步气象。缺项时保持 `pending_window` / `pending_location`，待网页绑定田块或补录事件后自动补拉。
- **读取方式**：
  - `AgriRead(action="season_environment", season_id=..., include_daily=False, gdd_base_c=10.0)`
  - `AgriRead(action="season_weather", season_id=..., include_daily=True)`
  - `AgriRead(action="season_soil", season_id=...)`
- **隔离原则**：宿主自动同步的 `season_soil_layers` 为区域格点参考，与农户自身提供的测土结果（`extensions.soil_info`）完全分离、互不覆盖。作季 `locked` 后环境参考表由 SQLite 触发器冻结，并在 `archive_geoparquet` 中同步导出 `weather_daily.parquet` 与 `soil_layers.parquet`。

## 2. 无状态 CLI 临时查询（Bash 超时建议 120s）

仅在用户询问未入库任意地点/单日临时天气、区域表层土壤或核实水稻/小麦品种名时运行，**不写入任何本地档案文件**。将 `SKILL_DIR` 设为技能提示中 `Skill assets directory` 的绝对路径：

```bash
SKILL_DIR='/absolute/path/to/skill-assets'
python "$SKILL_DIR/tools/geo_soil.py" --lon 120.50 --lat 33.30 --no-cache
python "$SKILL_DIR/tools/geo_soil.py" --name "盐城大丰" --no-cache
python "$SKILL_DIR/tools/weather.py" day --lon 120.50 --lat 33.30 --date 2024-06-01
python "$SKILL_DIR/tools/weather.py" range --lon 120.50 --lat 33.30 --from 2024-06-01 --to 2024-06-05
python "$SKILL_DIR/tools/variety.py" --name "南粳46"
```

## 3. CLI 返回说明

- `geo_soil.py`：`found` 表示可用资料状态；`soil_found` 为 SoilGrids 0–5cm 格点理化参考（有机质由 SOC 换算），`moisture_found` 为 Open-Meteo 0–7cm 墒情参考；`cache=true` 表示命中用户缓存（`$XDG_CACHE_HOME/jjkingcode/agri_structed/cache_geo_soil.json`）。若用户主动提供实测或要求把临时查询的土壤记录写入档案，可用返回的 `data` 传给 `AgriPreview`。
- `weather.py`：纯只读查询（`day` / `range`），返回模型无关 SI 物理量 JSON，不生成文件或 `weather_ref`。
- `variety.py`：本地江浙沪皖水稻/小麦品种检索；唯一命中时返回 `found=true` 及品种档案，多候选命中时返回 `found=false`、`ambiguous=true` 与 `candidates[]`（可结合 `AskUserQuestion(options=...)` 消歧）。该脚本仅用于核实 `season_info.variety_name` 候选，严禁将参考产量或生育期数值当作农户实测填入记录。
