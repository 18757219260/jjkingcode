# Bash 可复用授权

在需要逐项确认的模式下，Bash 授权记录只匹配原样的单条命令（程序、参数和引号都算在内）。`&&`、`||`、`;`、换行和管道分隔的各段分别检查：每段都必须有自己的授权，或通过只读检查。引号中的操作符按普通文本处理。

Web 会话可用：

- `/permissions allow-bash pytest tests/test_runtime_budget.py`：保存到当前 Web 会话，可在重新打开会话后继续使用。
- `/permissions allow-bash-session pytest tests/test_runtime_budget.py`：只写入当前运行时。`/permissions clear` 清除这类授权。
- `/permissions forget <Bash:v2:…>` 或 `/permissions forget all`：删除已保存的授权。保存时仅记录命令指纹，历史中隐藏授权命令原文。

当前只接受命令指纹；早期程序级签名在读取时忽略，重新保存授权时会被丢弃。重定向、变量或通配符展开、修改 Shell 状态等不能登记为可复用签名；需要执行时使用一次性审批。这个语法检查仅适用于 POSIX Shell，不是沙箱，也不固定外部程序、脚本或输入文件的内容。

`manual` 仍要求人工确认，`plan` 仍只走只读判断。显式全自动或 `accept-all` 的行为不变；底层 Bash 禁止策略仍独立生效。
