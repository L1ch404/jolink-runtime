# CodeBuddy IDE / 编辑器插件 · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](codebuddy-ide.md)

## MCP

CodeBuddy 国内版 IDE 使用用户级 `mcp.json`（文件名前没有点），用附录 A。不要为 IDE 执行 CLI 的新增命令。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.codebuddy/mcp.json" stdio cn
```

独立编辑器插件先核实实际配置文件。不明确时用附录 B，将参数换成当前宿主的用户数据目录名，例如：

```console
uv run --no-project --python 3.11 python find_mcp.py CodeBuddy
```

只对确认的 `mcpServers` 配置文件执行合并。无法定位时请用户提供插件显示的配置路径。

## Hook

可选 `UserPromptSubmit`，写入 `~/.codebuddy/settings.json`，与 CLI 共用。独立插件先确认 Hook 支持；不支持则跳过。

```console
uvx --from jolink-runtime@latest jolink-discovery install codebuddy
```

## 检查与交接

检查 `mcpServers.jolink-runtime` 和 IDE 自己的 MCP 服务状态，不能拿 CLI 代替。按需请用户重载 Agent 并审核 Hook。

官方参考：[MCP](https://www.codebuddy.cn/docs/ide/User-guide/MCP) · [Hooks](https://www.codebuddy.cn/docs/ide/Features/Hooks)
