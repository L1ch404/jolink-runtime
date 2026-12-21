# CodeBuddy Code CLI · joLink

[Common steps](../../INSTALL.md) · [简体中文](codebuddy-cli.zh-CN.md)

## MCP

Use the **first existing** user file: `~/.codebuddy/.mcp.json` → `~/.codebuddy/mcp.json` → `~/.codebuddy.json`. Only create the first if none exists. Honor `CODEBUDDY_CONFIG_DIR`. For a new entry:

```console
codebuddy mcp add --scope user jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=official --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

Existing entry: use appendix A with the selected file. Do not shadow it by creating the default file.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.codebuddy/.mcp.json" stdio official
```

## Hook

Optional `UserPromptSubmit` in `~/.codebuddy/settings.json` (honor the directory override). Avoid duplicating an IDE registration. On Windows use only if Git Bash is available.

```console
uvx --from jolink-runtime@latest jolink-discovery install codebuddy
```

## Check and hand off

Check `codebuddy mcp get jolink-runtime` and `codebuddy mcp list`. Ask the user to review external changes in `/hooks` and start a fresh session.

Official references: [MCP](https://www.codebuddy.cn/docs/cli/mcp) · [Hooks](https://www.codebuddy.cn/docs/cli/hooks)
