# 图片输入能力表：填表说明

维护入口：`jjkingcode/core/image_capabilities.py` 的 `IMAGE_INPUT`。表留空是有意的；缺记录表示未知。运行时只读该表，不联网查资料、不发送探测请求。维护者可独立核查官方接口文档或实际渠道的模型目录再填入。

每条记录使用 **实际 provider、base URL、上游完整模型 ID** 三元组（去掉 URL 末尾的 `/`，保留模型路径、大小写及渠道路由后缀），值为 `ImageCapability(image_input=…, with_tools=…, source=…, checked_on=…)`。`None` 表示未知；`with_tools` 只有确认图片输入与 tool calling 可以在同一请求中使用时才填 `True`。不要从模型名、同名官方直连型号、模型可出图、HTTP 200 或已配置 Key 推断能力。`source` 记录核对链接，`checked_on` 用 ISO 日期。不要把密钥、带凭据的 URL 或真实图片写入表。

当前查表接缝支持已有用户图片编码的 Anthropic、OpenAI 兼容与 Ollama 适配器；静态表覆盖 OpenAI（含 GPT-6.2 Responses 工具受限说明）、Gemini、智谱、Qwen、DeepSeek、Kimi、MiniMax（`https://api.minimax.cn/v1` / `.io`）、Anthropic、OpenRouter、Ollama、NIM。网关渠道（Requesty / Runcrate）在显式刷新目录后，支持按缓存的模型视觉与工具字段离线解析；`custom` / `lmstudio` 未知端点须通过绑定 `(provider, endpoint, model)` 的 `custom_vision_declaration` 显式分别声明 `image_input`（纯看图/无工具）与 `with_tools`（图片+工具联合调用，默认 `False`），更换模型或端点后旧声明自动失效。

聊天引用图片时，当前模型经确认支持则直接消费原图（有工具时也要求联合输入能力）。没有原生能力时，没有外发确认就只使用已有校对文本或本地 OCR；OCR 不代表看懂画面。备用模型可在设置的“识图模型”从通用目录选择或填写完整模型 ID，也可通过 `PATCH /api/config` 保存会话字段 `image_vision_model`（空字符串清除）。候选目录不代表已核实图片输入能力；密钥使用对应供应商的常规连接配置，智谱不例外。附件面板的“备用模型识图”会展示目标，只有同意后才调用；校对保存后可把结果引用到聊天。语音设置与上述选择独立。
