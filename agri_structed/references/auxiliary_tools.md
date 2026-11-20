# 土壤、历史天气与品种参考查询

用户要求补充地块作季的土壤或历史天气参考，或需要核实本地水稻/小麦品种名称时使用；展示查询结果后，确认纳入记录时再调用 `AgriPreview` 或 `AgriCommit`。

## 1. 查询规范（Bash 超时建议 120s）

使用用户提供或已确认的经纬度、规范行政地名与历史日期（自拟地块名先核实行政区划）；`variety.py` 为纯本地离线检索（读取 `tools/data/varieties.json`，无需联网）：

```bash
python tools/geo_soil.py --lon 120.50 --lat 33.30 --no-cache
python tools/geo_soil.py --name "盐城大丰" --no-cache
python tools/weather.py day --lon 120.50 --lat 33.30 --date 2024-06-01
python tools/weather.py update --ref "artifacts/weather-reference.json" --lon 120.50 --lat 33.30 --from 2024-06-01 --to 2024-06-03
python tools/weather.py finalize --ref "artifacts/weather-reference.json" --lon 120.50 --lat 33.30 --to 2024-06-03
python tools/variety.py --name "南粳46"
```

## 2. 结果与入库规则

- `geo_soil.py`：`found` 表示可用资料状态；`soil_found` 为 SoilGrids 0–5cm 格点理化参考（有机质由 SOC 换算），`moisture_found` 为 Open-Meteo 0–7cm 墒情参考；`cache=true` 表示命中本地土壤缓存（`tools/data/cache_geo_soil.json`）。
- `weather.py`：`found` 表示可用资料状态；`network_fetched=false` 表示命中本地历史气象归档文件（`update` / `finalize` 未发起网络请求）。
- `variety.py`：本地江浙沪皖水稻/小麦品种检索；唯一命中时返回 `found=true` 及品种档案（`name`、`crop_type`、`growth_days`、`regions`、`tkw_g`、`yield_jin_per_mu_min` / `yield_jin_per_mu_max` 等），多候选命中时返回 `found=false`、`ambiguous=true` 与 `candidates[]`（可结合 `AskUserQuestion(options=...)` 消歧）。该脚本不产出 `data` 入库载荷，仅用于核实 `season_info.variety_name` 候选，严禁将参考产量或生育期数值当作农户实测填入记录。
- `geo_soil.py` 与 `weather.py` 输出的 `data` 已对齐格式（含 `extensions.soil_info` / `weather_ref`、`field_meta` 中 `source="tool_reference"` 及 `sources` 中 `kind="structured"` 摘要与坐标），可直接传入 `AgriPreview` / `AgriCommit`，并保留 `raw_inputs`。
- 用户口述优先；既有记录已有确定值时，核对修改意图后更新。读取大记录扩展资料使用字段筛选：
  `AgriRead(action="record", record_id=..., fields=["id", "record.extensions", "field_meta", "sources"])`。
