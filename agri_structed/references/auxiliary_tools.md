# 土壤与历史天气参考查询

用户要求补充地块作季的土壤或历史天气参考时使用；展示查询结果后，确认纳入记录时再调用 `AgriPreview` 或 `AgriCommit`。

## 1. 查询规范（Bash 超时建议 120s）

使用用户提供或已确认的经纬度、规范行政地名与历史日期（自拟地块名先核实行政区划）：

```bash
python tools/geo_soil.py --lon 120.50 --lat 33.30 --no-cache
python tools/geo_soil.py --name "盐城大丰" --no-cache
python tools/weather.py day --lon 120.50 --lat 33.30 --date 2024-06-01
python tools/weather.py update --ref "artifacts/weather-reference.json" --lon 120.50 --lat 33.30 --from 2024-06-01 --to 2024-06-03
python tools/weather.py finalize --ref "artifacts/weather-reference.json" --lon 120.50 --lat 33.30 --to 2024-06-03
```

## 2. 结果与入库规则

- `found` 表示可用资料状态；`soil_found` 为 SoilGrids 0–5cm 格点理化参考（有机质由 SOC 换算），`moisture_found` 为 Open-Meteo 0–7cm 墒情参考；`network_fetched=false` 表示命中本地档案。
- 脚本输出的 `data` 已对齐格式（含 `extensions.soil_info` / `weather_ref`、`field_meta` 中 `source="tool_reference"` 及 `sources` 中 `kind="structured"` 摘要与坐标），可直接传入 `AgriPreview` / `AgriCommit`，并保留 `raw_inputs`。
- 用户口述优先；既有记录已有确定值时，核对修改意图后更新。读取大记录扩展资料使用字段筛选：
  `AgriRead(action="record", record_id=..., fields=["id", "record.extensions", "field_meta", "sources"])`。
