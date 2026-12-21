# Gemini CLI · joLink

[Common steps](../../INSTALL.md) · [简体中文](gemini-cli.zh-CN.md)

## MCP

New entry: specify user scope (the default is project). Pass `uvx` as the second positional argument, without a `--` separator.

```console
gemini mcp add --scope user --timeout 60000 --env=JOLINK_DOWNLOAD_MIRROR=official --env=JOLINK_JDT_GC_AFTER_BUILD=1 jolink-runtime uvx jolink-runtime@latest
```

For an existing entry or without CLI use appendix A. `timeout` is the MCP connection timeout in milliseconds, not the Java test time limit. Preserve an existing value.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.gemini/settings.json" gemini official
```

## Hook

Optional `BeforeAgent`. It shares `~/.gemini/settings.json` with `mcpServers`. Read the latest file before merging; retain both sections.

```console
uvx --from jolink-runtime@latest jolink-discovery install gemini
```

## Check and hand off

Run `gemini mcp list` or inspect `/mcp`. If workspace trust or sign-in is pending, tell the user. Reopen the CLI in the intended workspace after approval.

Official references: [MCP](https://geminicli.com/docs/tools/mcp-server/) · [Hooks](https://geminicli.com/docs/hooks/reference/)
