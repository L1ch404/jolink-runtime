# Cursor IDE / agent CLI · joLink

[Common steps](../../INSTALL.md) · [简体中文](cursor.zh-CN.md)

## MCP

Use appendix A for the user file, not `.cursor/mcp.json` in the repo. This is the Cursor-compatible Agents Window/`agent` surface, not the separate `grok` Terminal UI or cloud agents.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.cursor/mcp.json" basic official
```

## Hook

Optional `sessionStart` in `~/.cursor/hooks.json`. Do not register `beforeSubmitPrompt` for context. Session-start processing can be asynchronous.

```console
uvx --from jolink-runtime@latest jolink-discovery install cursor
```

## Check and hand off

Check the host’s MCP list or run `agent mcp list`. For `not loaded (needs approval)`, stop and ask the user to approve the registered server. After approval, reconnect and check `agent mcp list-tools jolink-runtime` if available.

Official references: [MCP](https://cursor.com/docs/mcp) · [Hooks](https://cursor.com/docs/hooks)
