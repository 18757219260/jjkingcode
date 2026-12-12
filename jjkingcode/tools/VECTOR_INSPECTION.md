# GIS 矢量检查

`Read` 通过可选的 `vector` 对象调用 `tools/vector.py`，支持 `.shp`、`.gpkg`、`.geojson` 三种空间矢量格式。

本模块只检查，不重投影、不补猜坐标系、不修复几何、不计算面积、不绘图。

## 使用

先看图层及元数据：

```json
{"file_path":"/data/fields.gpkg","vector":{"view":"metadata"}}
```

GeoPackage 列出 `gpkg_contents` 中的图层名称、类型和内部 SRS ID。只有一个矢量要素层时可以直接检查；有多个候选层时只返回清单并要求选择，不默认取第一层。瓦片层和普通属性表不会当成矢量层读取。

明确选择图层和属性：

```json
{"file_path":"/data/fields.gpkg","vector":{"layer":"rice_fields","fields":["plot_id","area_mu"],"limit":5}}
```

SHP 编码优先级为 **显式 encoding > CPG > 暂定严格 UTF-8**：

```json
{"file_path":"/data/plots.shp","vector":{"encoding":"GBK","limit":10}}
```

没有 CPG 时会标注 UTF-8 尚未确认；发生解码错误后，提供正确编码或 CPG 再读取。显式覆盖编码会留下说明。支持常见 UTF-8、GBK/CP936、GB18030、CP1252、Latin-1 与 ASCII；其他编码请明确转换。

GeoJSON：

```json
{"file_path":"/data/plots.geojson","vector":{"limit":20}}
```

支持 FeatureCollection、单个 Feature、单个 Geometry 和 GeometryCollection。`fields` 按样本中的属性名选择，因此样本之外的字段不会被声明为不存在于整个文件。

`vector.limit` 优先于顶层 `limit/max_rows`；范围为 1–500。`vector.layer` 是精确名称，不接受“第几个图层”的位置猜测。SHP/GeoJSON 的单层名称为文件 stem。

## 结果的准确含义

- **Source CRS**：保留来源，解析名称、可识别的权威标识和轴单位。无法解析时标为 unresolved，缺失时标为 missing；自定义 CRS 无 EPSG 不等于无效。
- **GeoPackage CRS**：用 `srs_id` 关联 `gpkg_spatial_ref_sys`，不把内部 ID 直接当 EPSG。声明冲突返回明确错误。
- **GeoJSON CRS**：无 `crs` 成员时按 RFC 7946 的 OGC:CRS84（经度、纬度）规则解释，不是从坐标猜测。旧 `crs` 成员明确标注；不替非标准投影数据猜新 CRS。
- **Bounding Box**：注明来源是 SHP 头部、GPKG 元数据、GeoJSON 声明，还是采样坐标。外包矩形不是要素面积；不能用它的面积除以要素数来估算平均地块面积。文件声明的范围可能过时；采样范围不等于全层范围。RFC 7946 声明的跨日界线 bbox 保留并标注。
- **Declared Geometry / Sample Geometry Summary**：分别显示格式声明与样本实际发现的类型、空几何、null、结构/解析错误及顶点数量。混合数据不会被第一条记录的类型代表。
- **Fields / Schema Summary**：SHP/SQLite 展示声明的字段类型；GeoJSON 仅报告样本中观察到的属性及推断类型，不能当成全层字段总数。GPKG 区分非几何属性字段数（含主键）、几何列数、总列数，并单列主键。默认只取前 20 个字段的属性值，字段省略有提示；缺少属性不同于显式 null。
- **Total Features**：GeoJSON 给出有界 JSON 容器中的记录数；SHP 给出 DBF 头部声明数量并说明删除记录；GPKG 几何和属性仍只读取 `limit+1` 行，较小的表在同一只读快照与 SQL 时间预算内最多探测 10,001 行以给出精确计数。超过行数或时间预算时报告下界，不执行无限制 `COUNT(*)`。metadata 模式不计数 GPKG 表。
- **Attribute Preview**：保留数值、布尔、null；过长文本/嵌套 JSON 返回明确的截断预览，二进制属性只显示长度。几何列依据 `gpkg_geometry_columns` 排除。

几何检查是有界样本的结构/解析检查，不是完整拓扑验证。SHP 类型是格式形状族，不能直接推断 Polygon/MultiPolygon 拓扑；WKB 使用 Shapely 解析。保留源 Z/M，摘要范围仅使用 XY，M 值不做语义验证。不会自动修复自交、多边形环向或投影问题。

## 预算与安全边界

| 项目 | 当前限制 / 行为 |
|---|---|
| GeoJSON | 读取前检查 8 MiB 上限；严格 UTF-8/JSON，拒绝重复成员、NaN/Infinity；不是流式解析 |
| SHP 配套集 | 需要同基名 SHP/SHX/DBF，可选 PRJ/CPG；总量最多 32 MiB；大小写匹配有歧义时拒绝猜测 |
| SHP 配套路径 | 经过与源文件相同的权限检查，包括指向允许目录外的符号链接 |
| SHP/GPKG 单个采样几何 | 最多 1 MiB；SHP 在 pyshp 解码前检查记录长度与顶点数量；GeoJSON 由输入大小及顶点预算约束 |
| 采样几何顶点 | 总计最多 20,000；超限明确返回错误并建议缩小样本或专项处理 |
| 图层清单 / 字段 | 图层清单最多 128，超限明确截断并要求选择；字段 schema 最多 256 |
| GeoPackage | 只读连接、禁用不受信任 schema、SQL 进度/约 2 秒及指令预算；逐行读取，采样几何累计最多 8 MiB；不读取视图/虚拟表作为要素层 |
| 属性输出 | 默认首 20 字段，显式选择最多 64；单元格预览最多 200 字符；SQL 侧截断文本，二进制只取长度 |
| 报告输出 | 最多 50,000 字符，并遵守调用方更小的输出限制；截断明确标注 |

大 GeoJSON 或 SHP 超过检查预算时，不会声称已检查完整数据；使用明确的流式/驱动脚本、空间筛选或分块处理。GeoPackage 使用有界查询，可检查大型文件的少量样本，但不承诺任意复杂数据库都能在预算内完成。

`vector` 参数不能与 `force`、`mode=raw` 或 `offset` 混用，也不能用于非矢量文件。GeoJSON 不带 `vector` 参数时仍可使用原有的 raw/offset 文本读取。

## 独立调用与依赖

```python
from jjkingcode.tools.vector import inspect_vector
result = inspect_vector("/data/plots.gpkg", options={"layer": "rice_fields", "limit": 5})
print(result.report)
# result.data 为结构化结果；result.error 为错误码或 None。
```

模块不操作会话或网络；SHP 使用 pyshp，CRS 解释使用 pyproj，GPKG WKB 使用 Shapely 2。依赖按需加载，已在项目 `agent-web-gis` extra 中声明。未引入 Fiona、Pyogrio 或 ijson 依赖。

回归测试以本地真实 GeoJSON、pyshp 写入的 SHP、包含标准核心元数据及 WKB 的 SQLite/GeoPackage 测试文件验证行为；瓦片路由夹具只验证类型筛选，不代表完整瓦片产品验收。真实生产数据的完整拓扑、编码与跨软件兼容性仍需专项检查。
