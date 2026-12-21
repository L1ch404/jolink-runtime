# Cline CLI · joLink

[Common steps](../../INSTALL.md) · [简体中文](cline-cli.zh-CN.md)

## MCP

Use appendix A with `CLINE_MCP_SETTINGS_PATH` if set, otherwise the following default. This supplies the server environment in the same step and avoids the interactive wizard.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.cline/data/settings/cline_mcp_settings.json" basic official
```

## Hook

Skip. The CLI file hook interface is not the VS Code extension’s context injection path.

## Check and hand off

Check `mcpServers.jolink-runtime`. `cline config --json` can confirm configuration on supported versions; filter locally. A saved entry is not a connection. Start a new CLI session after login if requested.

Official references: [MCP](https://docs.cline.bot/mcp/mcp-overview) · [Hooks](https://github.com/cline/cline/blob/main/sdk/packages/core/src/hooks/hook-file-hooks.ts)
