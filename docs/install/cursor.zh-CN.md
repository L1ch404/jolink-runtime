# Cursor IDE / agent CLI · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](cursor.md)

## MCP

用附录 A 合并用户文件，不写仓库的 `.cursor/mcp.json`。此分册针对使用 Cursor 配置的桌面 Agents Window 和 `agent`，不适用于独立的 `grok` 终端界面或云端 Agent。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.cursor/mcp.json" basic cn
```

## Hook

可选 `sessionStart`，写入 `~/.cursor/hooks.json`。不要用 `beforeSubmitPrompt` 注入提示；启动事件可能异步完成。

```console
uvx --from jolink-runtime@latest jolink-discovery install cursor
```

## 检查与交接

检查宿主的 MCP 列表或运行 `agent mcp list`。若显示 `not loaded (needs approval)`，停止并请用户审核已注册的服务。审核通过后重连，支持时用 `agent mcp list-tools jolink-runtime` 检查。

官方参考：[MCP](https://cursor.com/docs/mcp) · [Hooks](https://cursor.com/docs/hooks)
