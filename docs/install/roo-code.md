# Roo Code (legacy) · joLink

[Common steps](../../INSTALL.md) · [简体中文](roo-code.zh-CN.md)

## MCP

The upstream extension was discontinued. Only operate on an existing compatible installation. Locate `mcp_settings.json` in the active editor’s user storage with appendix B. Do not create `.roo/mcp.json` in the project. Example for VS Code:

```console
uv run --no-project --python 3.11 python find_mcp.py Code
```

Use appendix A only after replacing `ROO_FILE` with the confirmed user file. If absent or ambiguous, ask for the path rather than installing another extension.

```console
uv run --no-project --python 3.11 python merge_mcp.py "ROO_FILE" basic official
```

## Hook

Skip. No supported joLink discovery hook.

## Check and hand off

Inspect `mcpServers.jolink-runtime`. Report configuration only if the extension can no longer connect.

Official references: [MCP](https://docs.roocode.com/features/mcp/using-mcp-in-roo) · [Archive](https://github.com/RooCodeInc/Roo-Code)
