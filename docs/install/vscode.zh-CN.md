# VS Code / GitHub Copilot · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](vscode.md)

## MCP

先看当前会话目标。**Copilot** 使用共享的用户文件 `$COPILOT_HOME/mcp-config.json`，默认路径如下。复用有效的 Copilot CLI 注册。新增用附录 A（`mcpServers`、`type: stdio`、`tools: ["*"]`）：

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.copilot/mcp-config.json" copilot_stdio cn
```

**只有仍使用已弃用的 Local 模式**才写编辑器当前 profile 的 `mcp.json`（`servers`）。macOS/Linux 已装 `code` 时可用下方命令新增，保留该实例的 `--profile` 或 `--user-data-dir`：

```sh
code --add-mcp '{"name":"jolink-runtime","command":"uvx","args":["jolink-runtime@latest"],"env":{"JOLINK_DOWNLOAD_MIRROR":"cn","JOLINK_JDT_GC_AFTER_BUILD":"1"}}'
```

其他 Local 情况用附录 B 定位（`Code` 或 `Code - Insiders`），再用附录 A，将 `PROFILE_FILE` 换成文件绝对路径。两种模式不要同时配置。

```console
uv run --no-project --python 3.11 python find_mcp.py Code
```

```console
uv run --no-project --python 3.11 python merge_mcp.py "PROFILE_FILE" vscode cn
```

## Hook

Copilot 可选 `sessionStart`，默认 `~/.copilot/hooks/` 或 `$COPILOT_HOME/hooks/`，与 CLI 共用。Local 仅在确认用户 Hook 文件后配合 `--config` 使用。无支持或受策略限制就跳过。

```console
uvx --from jolink-runtime@latest jolink-discovery install copilot
```

## 检查与交接

在当前会话的 MCP 服务状态和工具列表检查。必要时请用户审核信任并新开对话。CLI 配置不能证明 VS Code 已加载。

官方参考：[MCP](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) · [Hooks](https://code.visualstudio.com/docs/agent-customization/hooks)
