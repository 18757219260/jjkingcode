# 项目级扩展信任

项目根目录的 `.mcp.json` 和 `.jjkingcode/plugins.json` 只做静态发现，未审批的项目 MCP 不连接，未审批的项目插件不加载工具、命令、插件 Skill 或插件 MCP。Git 工作区从真实 Git 根目录取配置，不继承 Git 根之上的项目配置。用户级扩展和非插件 Skill 的现有发现流程不变。

## 本地审批

在**可信的 `jjkingcode` 安装或代码检出**中运行下列命令，并通过 `--workspace` 指向待检查的目录。不要为检查未信任仓库而从该目录启动 Python。

```sh
python -m jjkingcode.project_trust --workspace /path/to/workspace status
python -m jjkingcode.project_trust --workspace /path/to/workspace approve mcp SERVER FINGERPRINT
python -m jjkingcode.project_trust --workspace /path/to/workspace approve plugin PLUGIN FINGERPRINT
python -m jjkingcode.project_trust --workspace /path/to/workspace revoke plugin PLUGIN
```

1. `status` 仅显示条目名、状态和指纹，不导入或连接，也不显示环境变量、认证头或令牌。确认前在本地审阅对应配置和代码。
2. `approve` 需要当前指纹和本地交互确认。批准按工作区、扩展名和版本保存到用户私有目录 `~/.jjkingcode/project-trust/`，不写入项目仓库。配置或代码变化后，必须再次批准。
3. 项目插件批准后重启应用。MCP 可用现有 `/mcp reload` 重新读取配置；撤销或配置变化后重载将移除旧连接和工具注册。正在运行的请求不会被追溯取消。

项目插件须实际位于 `.jjkingcode/plugins/` 的子目录；建议在配置中填相对路径，例如 `.jjkingcode/plugins/my_plugin`。插件按文件内容而非版本号校验，拒绝符号链接和特殊文件（安装树最多 2,048 项、16 MiB，不含顶层 `.git` 元数据）。运行从已校验内容的私有副本加载，项目安装不自动安装 `manifest` 中的依赖；更新和依赖安装应由操作者在可信终端审阅后进行。

这不是进程沙箱。批准允许被审查的插件代码按应用进程权限运行；MCP 审批固定的是配置，不是远程服务或其外部程序、依赖的内容。不要批准不信任的代码或地址。
