# Cline extension · joLink

[Common steps](../../INSTALL.md) · [简体中文](cline.zh-CN.md)

## MCP

Identify the extension’s active `cline_mcp_settings.json`. Some versions use `~/.cline/data/settings/cline_mcp_settings.json`; others use the editor’s `User/globalStorage`. Do not assume the CLI file is active. If unclear use appendix B for the correct editor, e.g. VS Code:

```console
uv run --no-project --python 3.11 python find_mcp.py Code
```

Replace `EXTENSION_FILE` with the confirmed absolute path. If ambiguous, ask which file the extension’s MCP settings opens. Use appendix A:

```console
uv run --no-project --python 3.11 python merge_mcp.py "EXTENSION_FILE" basic official
```

## Hook

Only for supported VS Code extensions (4.1.20+ on macOS/Linux). `UserPromptSubmit` is an executable in `~/Documents/Cline/Hooks/`. Respect a different active directory via `--config` with the full filename. Never overwrite another script. Skip on Windows.

```console
uvx --from jolink-runtime@latest jolink-discovery install cline
```

## Check and hand off

Confirm `mcpServers.jolink-runtime` and the server state in the extension. Ask the user to enable hooks if needed and start a new task.

Official references: [MCP](https://docs.cline.bot/mcp/mcp-overview) · [Hooks](https://github.com/cline/cline/blob/main/.clinerules/hooks/README.md)
