# WebSearch 搜索来源

`WebSearch({"query": "公开资料关键词"})` 直接读取搜索结果页，提取标题、链接与摘要，不需要搜索 API Key、浏览器或额外服务。只提交公开查询，不要包含农户身份、精确地块位置或未公开试验数据。

默认无需配置。后端运行时 `web_search_provider` 优先于环境变量 `JJKINGCODE_WEB_SEARCH_PROVIDER`：

- `auto`（默认）：按后端网络的实际可用性选择，不判断用户位置。Google 和 Bing 中国都可用时首选 Google、备用 Bing；只有 Google 可用时备用 DuckDuckGo；Google 不可用时首选 Bing 中国、备用百度。
- `domestic`：先用 Bing 中国，失败或无可解析结果且尚有预算时，再用百度。不探测 Google。
- `international`：先用 Google，同样条件下再用 DuckDuckGo。不探测 Bing。
- `bing`、`baidu`、`google`、`duckduckgo`：固定使用单一来源，不向其他搜索引擎转发查询。

仅 `auto` 在首次未命中缓存、预算充足时用固定词 `example` 分别探测 Google 和 Bing，不携带用户查询。以能否解析出标题和链接为准。选源结果在进程内保存 5 分钟；若两者均不可用，30 秒后可重新探测。预算不足时沿用国内顺序。首选源实际失败且仍有流量预算时，短暂优先使用备用源，最多 30 秒。

实际查询最多回退一次。探测和搜索共用 `web_search_max_seconds` 和 `web_search_max_bytes`。遇到验证码、仅有动态内容、页面结构变更或网络限制时，可能无法获得结果。失败结果不缓存。

工具只接受 `query`。更改环境变量后，需让后端进程重新加载环境。
