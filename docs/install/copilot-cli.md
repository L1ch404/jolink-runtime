# GitHub Copilot CLI · joLink

[Common steps](../../INSTALL.md) · [简体中文](copilot-cli.zh-CN.md)

## MCP

User configuration: `$COPILOT_HOME/mcp-config.json`, default `~/.copilot/mcp-config.json`. It can be shared with VS Code. For a new entry:

```console
copilot mcp add jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=official --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

Existing entry: use appendix A. Keep existing tool restrictions. `tools: ["*"]` controls visibility, not auto-approval.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.copilot/mcp-config.json" copilot official
```

## Hook

Optional `sessionStart` in `$COPILOT_HOME/hooks/jolink-discovery.json`, default `~/.copilot/hooks/`. Command hooks cannot inject context at prompt submission. Reuse an existing VS Code registration.

```console
uvx --from jolink-runtime@latest jolink-discovery install copilot
```

## Check and hand off

`copilot mcp get jolink-runtime` shows registration. Enabled is not a handshake. Check `/mcp` in the loaded CLI; review hooks and start a new session if needed.

Official references: [MCP](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) · [Hooks](https://docs.github.com/en/copilot/reference/hooks-reference)
