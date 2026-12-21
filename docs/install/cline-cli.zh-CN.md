# Cline CLI · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](cline-cli.md)

## MCP

使用附录 A。若设置了 `CLINE_MCP_SETTINGS_PATH`，将下方默认路径换成它。直接合并可一次设置环境变量，不进交互向导。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.cline/data/settings/cline_mcp_settings.json" basic cn
```

## Hook

跳过。CLI 文件 Hook 不能直接套用 VS Code 扩展的上下文注入方式。

## 检查与交接

确认 `mcpServers.jolink-runtime`。支持时可在本机过滤 `cline config --json` 输出确认配置，配置不代表已连接。若需登录请用户完成后重新开启 CLI 会话。

官方参考：[MCP](https://docs.cline.bot/mcp/mcp-overview) · [Hooks](https://github.com/cline/cline/blob/main/sdk/packages/core/src/hooks/hook-file-hooks.ts)
