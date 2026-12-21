# CodeBuddy IDE / editor extension · joLink

[Common steps](../../INSTALL.md) · [简体中文](codebuddy-ide.zh-CN.md)

## MCP

For CodeBuddy CN IDE use the user `mcp.json` (no leading dot on the filename). Use appendix A. Do not run the CLI add command for the IDE.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.codebuddy/mcp.json" stdio official
```

For an editor extension, first locate the settings file it actually uses. If unclear, run appendix B with the host editor’s actual user-data name, e.g.:

```console
uv run --no-project --python 3.11 python find_mcp.py CodeBuddy
```

Only use the merge command on a confirmed `mcpServers` file. If no path is known, ask the user for the file shown by the extension.

## Hook

Optional `UserPromptSubmit` in `~/.codebuddy/settings.json`, shared with the CLI. For a standalone extension confirm hook support first. Skip when unsupported.

```console
uvx --from jolink-runtime@latest jolink-discovery install codebuddy
```

## Check and hand off

Check `mcpServers.jolink-runtime` and the IDE’s MCP server state, not CLI status. Ask the user to reload Agent and review hooks if needed.

Official references: [MCP](https://www.codebuddy.cn/docs/ide/User-guide/MCP) · [Hooks](https://www.codebuddy.cn/docs/ide/Features/Hooks)
