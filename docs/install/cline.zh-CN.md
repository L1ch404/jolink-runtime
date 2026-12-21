# Cline 编辑器插件 · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](cline.md)

## MCP

确定插件实际使用的 `cline_mcp_settings.json`。部分版本使用 `~/.cline/data/settings/cline_mcp_settings.json`，其他版本在编辑器 `User/globalStorage` 下。不能假定 CLI 文件就生效。不明确时用附录 B，以下以 VS Code 为例：

```console
uv run --no-project --python 3.11 python find_mcp.py Code
```

将 `EXTENSION_FILE` 替换为已确认的绝对路径；不明确时请用户提供插件 MCP 设置打开的文件路径。用附录 A：

```console
uv run --no-project --python 3.11 python merge_mcp.py "EXTENSION_FILE" basic cn
```

## Hook

仅用于支持的 VS Code 扩展（macOS/Linux 4.1.20+）。`UserPromptSubmit` 是 `~/Documents/Cline/Hooks/` 内的可执行文件。若目录不同，用 `--config` 传完整文件路径。已有其他脚本不覆盖。Windows 跳过。

```console
uvx --from jolink-runtime@latest jolink-discovery install cline
```

## 检查与交接

检查 `mcpServers.jolink-runtime` 及插件自己的服务连接状态。需要时请用户启用 Hook 并开始新任务。

官方参考：[MCP](https://docs.cline.bot/mcp/mcp-overview) · [Hooks](https://github.com/cline/cline/blob/main/.clinerules/hooks/README.md)
