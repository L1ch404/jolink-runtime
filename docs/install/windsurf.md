# Windsurf / Cascade (legacy) · joLink

[Common steps](../../INSTALL.md) · [简体中文](windsurf.zh-CN.md)

## MCP

Only for an existing legacy Windsurf / Cascade setup. Confirm the active user file below before using appendix A. Current upstream MCP docs point to Devin Local; if that is the actual product, select Devin Local at the common entry instead. Never populate both by default.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.codeium/windsurf/mcp_config.json" basic official
```

## Hook

Skip. Legacy Cascade’s pre-prompt event is not a confirmed context injection route.

## Check and hand off

Inspect `mcpServers.jolink-runtime` and the server’s state in Cascade. Ask the user to refresh the MCP list if necessary.

Official references: [MCP](https://docs.windsurf.com/windsurf/cascade/mcp) · [Hooks](https://docs.windsurf.com/zh/windsurf/cascade/hooks)
