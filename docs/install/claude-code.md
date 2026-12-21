# Claude Code · joLink

[Common steps](../../INSTALL.md) · [简体中文](claude-code.zh-CN.md)

## MCP

Use user scope, not the default local scope or project `.mcp.json`. The default file is `~/.claude.json`. With `CLAUDE_CONFIG_DIR`, use the active CLI’s user file. For a new entry:

```console
claude mcp add --transport stdio --scope user jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=official --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

Existing entry or no CLI: appendix A, top-level `mcpServers`, not a project override.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.claude.json" stdio official
```

## Hook

Optional `UserPromptSubmit` in `~/.claude/settings.json` (honor `CLAUDE_CONFIG_DIR`). This is a different file from MCP.

```console
uvx --from jolink-runtime@latest jolink-discovery install claude
```

## Check and hand off

Use `claude mcp get jolink-runtime` for registration, `/mcp` or `claude mcp list` for connection. Review `/hooks` and reopen the session if needed.

Official references: [MCP](https://code.claude.com/docs/en/mcp) · [Hooks](https://code.claude.com/docs/en/hooks)
