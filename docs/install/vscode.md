# VS Code / GitHub Copilot · joLink

[Common steps](../../INSTALL.md) · [简体中文](vscode.zh-CN.md)

## MCP

Check the active session target. For **Copilot**, use the shared user file `$COPILOT_HOME/mcp-config.json`, default below. Reuse a working Copilot CLI registration. For a new entry use appendix A (`mcpServers`, `type: stdio`, `tools: ["*"]`):

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.copilot/mcp-config.json" copilot_stdio official
```

**Only for the deprecated Local harness**: use the active editor profile’s `mcp.json` (`servers`). For a new entry on macOS/Linux with `code`, keep the instance’s `--profile` or `--user-data-dir` flags:

```sh
code --add-mcp '{"name":"jolink-runtime","command":"uvx","args":["jolink-runtime@latest"],"env":{"JOLINK_DOWNLOAD_MIRROR":"official","JOLINK_JDT_GC_AFTER_BUILD":"1"}}'
```

Otherwise, locate the Local profile file via appendix B (`Code` or `Code - Insiders`), then use appendix A replacing `PROFILE_FILE` with its absolute path. Never run both routes.

```console
uv run --no-project --python 3.11 python find_mcp.py Code
```

```console
uv run --no-project --python 3.11 python merge_mcp.py "PROFILE_FILE" vscode official
```

## Hook

Copilot: optional `sessionStart` under `~/.copilot/hooks/` or `$COPILOT_HOME/hooks/`, shared with CLI. For Local only proceed with a confirmed user hook file and `--config`. Skip if unsupported or restricted.

```console
uvx --from jolink-runtime@latest jolink-discovery install copilot
```

## Check and hand off

Check the active session’s MCP server status and tools. Ask the user to review trust and reopen the chat if needed. CLI configuration alone does not prove VS Code loaded it.

Official references: [MCP](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) · [Hooks](https://code.visualstudio.com/docs/agent-customization/hooks)
