# 土壤与历史天气参考查询

用户要求补充地块作季的土壤或历史天气参考时使用；仅查询时展示结果，要求纳入记录时再生成农事预览。

## 1. 确定查询条件

- 使用用户提供或已确认的坐标、行政地名和日期；地块昵称不等于可解析的行政地名。
- 地名查询后展示匹配位置和区域级别；区域中心、邻格采样均为区域参考。
- 历史天气需要明确日期或区间。最新日期可能尚未入库，缺测时保留失败说明，改查已确认的历史区间。

## 2. 通过 Bash 调用

以下 `<技能目录>` 替换为加载器给出的技能绝对目录；它不是默认存在的 shell 环境变量。Bash 的 `timeout` 单位是秒，联网查询建议设为120。输出档案放在当前会话工作目录，命令参数使用安全的 shell 引用。

```bash
python "<技能目录>/tools/geo_soil.py" --lon 120.50 --lat 33.30 --no-cache
python "<技能目录>/tools/geo_soil.py" --name "盐城大丰" --no-cache
python "<技能目录>/tools/weather.py" day --lon 120.50 --lat 33.30 --date 2024-06-01
python "<技能目录>/tools/weather.py" update --ref "artifacts/weather-reference.json" --lon 120.50 --lat 33.30 --from 2024-06-01 --to 2024-06-03
python "<技能目录>/tools/weather.py" finalize --ref "artifacts/weather-reference.json" --lon 120.50 --lat 33.30 --to 2024-06-03
```

坐标和日期仅为公开调用示例，实际执行使用已确认条件。`update`续写同一位置的档案，`finalize`按已确认结束日封卷；文件损坏或坐标不一致时保留原文件并报告错误。

## 3. 解读结果

- `found`表示有可用资料；土壤输出另外区分 `soil_found`、`moisture_found`、`partial`、`cache` 和 `warnings`。仅有墒情不能说明已查到土质、pH或容重。
- SoilGrids是0–5cm区域格点估计；有机质由SOC换算估计。墒情是Open-Meteo的0–7cm模型参考，保留提供方时间、深度和来源。
- 天气是历史格点参考，不是田间传感器实测。`network_fetched=false`表示使用已有档案，不代表本次重新联网获取。
- 数据来源、采样位置、单位、查询时间及档案摘要在结果和 `data.sources` 中。缺测保持缺测，完整失败返回 `found=false` 和非零退出码。

## 4. 纳入核对预览

脚本成功结果中的 `data` 已按农事结构生成，可提交 `AgriPreview(data=结果.data, context=已确认上下文, raw_inputs=[本轮原话])`。

- 原始 `soil_ph` 等字段供查看，录入使用 `data.record.extensions.soil_info` 中已对齐的名称。
- 墒情的时间、深度和数值保留在来源材料中；现有 `SoilInfo` 没有墒情字段。
- 天气 `day`提供查询URL引用；`update/finalize`提供实际JSON档案路径与SHA-256摘要。
- 用户口述或化验事实优先。先查询已有记录，仅提交采用的新增字段及对应 `field_meta`；其他参考保留在 `sources` 中。需要替换既有值时先核实用户意图，再展示修改预览。
- 工具参考使用 `source="tool_reference"`、`kind="structured"`；农户原话与外部查询结果分别保存。
- 回读带来源的较大记录时，使用 `AgriRead(action="record", record_id=..., fields=["id", "record.extensions", "field_meta", "sources"])`，结果按请求的路径名返回，避免整份存储副本被输出上限截断。来源很多时再按 `sources[0]` 等路径分批读取。

完整展示来源、部分缺测和冲突提示，将预览交给外层会话确认保存。辅助档案文件的生成不等于农事记录已经入库。
