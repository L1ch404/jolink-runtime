# Devin Local · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](devin.md)

## MCP

用于本地会话，不是云端 Agent。用附录 A 写入生效的用户文件。macOS/Linux 默认 `~/.config/devin/mcp_config.json`，Windows 换为 `%APPDATA%\devin\mcp_config.json`。有明确目录覆盖时使用真实路径。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.config/devin/mcp_config.json" basic cn
```

Local 3.6（v3000.3）之前 `mcpServers` 在 `config.json` 内。新版本启动时自动迁移，新增前先确认迁移结果。只有确认是旧版时才改旧文件。

## Hook

可选 `UserPromptSubmit`，写入同目录 `config.json`。先检查是否已从 Claude 导入同一 Hook。受限模式下跳过。

```console
uvx --from jolink-runtime@latest jolink-discovery install devin
```

## 检查与交接

检查当前电脑和文件夹对应的 MCP 状态。按提示审核信任或重载本地会话。

官方参考：[MCP](https://docs.devin.ai/cli/extensibility/mcp/configuration) · [Hooks](https://docs.devin.ai/cli/extensibility/hooks/overview) · [Desktop](https://docs.devin.ai/desktop/devin-local/customizations)
