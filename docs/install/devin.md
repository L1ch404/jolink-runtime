# Devin Local · joLink

[Common steps](../../INSTALL.md) · [简体中文](devin.zh-CN.md)

## MCP

For local sessions, not cloud agents. Use appendix A with the active user file: `~/.config/devin/mcp_config.json` on macOS/Linux, `%APPDATA%\devin\mcp_config.json` on Windows. Honor a confirmed alternative config location.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.config/devin/mcp_config.json" basic official
```

Before Local 3.6 (v3000.3), `mcpServers` lived in `config.json`. Newer versions migrate it on startup. Check the migrated file before creating an entry; only target the old file on a confirmed old version.

## Hook

Optional `UserPromptSubmit` in `config.json` beside the MCP file. Check for imported Claude hooks first. Skip in Restricted Mode.

```console
uvx --from jolink-runtime@latest jolink-discovery install devin
```

## Check and hand off

Check the MCP status for this computer and folder. Review trust or reload the local session when requested.

Official references: [MCP](https://docs.devin.ai/cli/extensibility/mcp/configuration) · [Hooks](https://docs.devin.ai/cli/extensibility/hooks/overview) · [Desktop](https://docs.devin.ai/desktop/devin-local/customizations)
