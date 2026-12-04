# 土壤、历史天气与品种参考查询

用户要求补充地块作季的土壤或历史天气参考，或需要核实本地水稻/小麦品种名称时使用。先展示查询结果；用户要求纳入记录时用 `AgriPreview` 生成待核对草稿。

## 1. 查询规范（Bash 超时建议 120s）

使用用户提供或已确认的经纬度、规范行政地名与历史日期（自拟地块名先核实行政区划）。联网查询遵守当前执行环境的权限；`variety.py` 纯本地读取 `tools/data/varieties.json`，无需联网。

执行示例时，将 `SKILL_DIR` 设为技能提示中 `Skill assets directory` 的绝对路径；在同一次 Bash 调用中设置变量并运行所需命令。保留当前项目工作目录，`artifacts/` 相对于项目目录。

```bash
SKILL_DIR='/absolute/path/to/skill-assets'
python "$SKILL_DIR/tools/geo_soil.py" --lon 120.50 --lat 33.30 --no-cache
python "$SKILL_DIR/tools/geo_soil.py" --name "盐城大丰" --no-cache
python "$SKILL_DIR/tools/weather.py" day --lon 120.50 --lat 33.30 --date 2024-06-01
python "$SKILL_DIR/tools/weather.py" update --ref "artifacts/weather-reference.json" --lon 120.50 --lat 33.30 --from 2024-06-01 --to 2024-06-03
python "$SKILL_DIR/tools/weather.py" finalize --ref "artifacts/weather-reference.json" --lon 120.50 --lat 33.30 --to 2024-06-03
python "$SKILL_DIR/tools/variety.py" --name "南粳46"
```

## 2. 结果与入库规则

- `geo_soil.py`：`found` 表示可用资料状态；`soil_found` 为 SoilGrids 0–5cm 格点理化参考（有机质由 SOC 换算），`moisture_found` 为 Open-Meteo 0–7cm 墒情参考；`cache=true` 表示命中用户缓存（`$XDG_CACHE_HOME/jjkingcode/agri_structed/cache_geo_soil.json`，默认在 `~/.cache` 下）。
- `weather.py`：`found` 表示可用资料状态；`network_fetched=false` 表示命中本地历史气象归档文件（`update` / `finalize` 未发起网络请求）。
- `variety.py`：本地江浙沪皖水稻/小麦品种检索；唯一命中时返回 `found=true` 及品种档案（`name`、`crop`、`growth_days`、`regions`、`tkw_g`、`yield_jin_per_mu_min` / `yield_jin_per_mu_max` 等），多候选命中时返回 `found=false`、`ambiguous=true` 与 `candidates[]`（可结合 `AskUserQuestion(options=...)` 消歧）。该脚本不产出 `data` 入库载荷，仅用于核实 `season_info.variety_name` 候选，严禁将参考产量或生育期数值当作农户实测填入记录。
- `geo_soil.py` 与 `weather.py` 输出的 `data` 已对齐格式（含 `extensions.soil_info` / `weather_ref`、`field_meta` 中 `source="tool_reference"` 及 `sources` 中 `kind="structured"` 摘要与坐标），可作为 `AgriPreview` 的 `data` 并保留 `raw_inputs`；后续保存只使用当前 `preview_id`。
- 用户口述优先；既有记录已有确定值时，核对修改意图后更新。读取大记录扩展资料使用字段筛选：
  `AgriRead(action="record", record_id=..., fields=["id", "record.extensions", "field_meta", "sources"])`。
