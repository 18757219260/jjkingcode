# jjkingcode 手机远程访问临时启动器（phone_test）

本目录是完全独立的临时方案，**不改动 `jjkingcode/` 下任何受版本控制的文件**。

## 1. 一键启动（明天即可使用）

在 WSL 仓库根目录 `/home/joe/vscode/post_graduate/agri_sturctred_note` 运行：

```bash
.venv/bin/python -m phone_test
```

或直接运行脚本：

```bash
./phone_test/start_phone.sh
```

启动后终端会打印：
- **一键分享链接**：`https://<随机子域>.trycloudflare.com/chat?key=<6位口令>`（直接发给师兄师姐在手机浏览器打开即可免输入口令进入）
- **公网入口 + 访问口令**：也可只发网址，由对方在验证页输入口令进入
- **本机直连地址**：`http://127.0.0.1:8080/chat`（你自己电脑打开免密）

### 常用可选参数

- 指定固定口令：`.venv/bin/python -m phone_test --passcode LAB2026`
- 指定端口：`.venv/bin/python -m phone_test --port 8081`
- 仅局域网（同 Wi-Fi，不走公网隧道）：`.venv/bin/python -m phone_test --no-tunnel --lan`
- 独立测试数据库（当原有 `jjkingcode.web` 正在运行时避开数据库锁）：`.venv/bin/python -m phone_test --db /tmp/phone_test.db`
- 切换隧道协议（默认 `http2`）：`--protocol quic` 或 `--protocol auto`

## 2. 手机端体验说明

1. **添加到主屏幕**：iOS Safari 点击底部“分享 → 添加到主屏幕”，Android Chrome/Edge 点击右上角“添加到主屏幕”，即可全屏类 App 打开。
2. **已包含的手机优化**：
   - 自动隐藏手机端无效的桌面侧栏/工作台收起按钮
   - 输入框统一 ≥16px 防止 iOS 自动放大
   - 软键盘弹出时自动隐藏底部导航栏并适配可视视口高度
   - 修复输入区底部双倍安全区留白，工作台 5 标签在窄屏可横向滑动
   - 通过 `trycloudflare.com` 自动提供 **HTTPS**，可正常使用手机 GPS 定位与实时语音

## 3. 安全与使用注意

- **无系统级沙箱**：Agent 工具仍运行在你的 WSL 主机上，请仅将链接和口令发给信任的师兄师姐，不要开启 `--no-auth` 后公开传播。
- **保持电脑在线**：使用期间不要合盖休眠；首次看到隧道链接后等待 3-5 秒再点开，按 `Ctrl+C` 会同时关闭 Web 服务和 `cloudflared` 隧道。
- **同源数据说明**：通过该链接访问的所有人共享你当前本机数据库中的对话和工作区。

## 4. 清理删除

测试结束不再需要时，直接删除本目录即可：

```bash
rm -rf /home/joe/vscode/post_graduate/agri_sturctred_note/phone_test
```