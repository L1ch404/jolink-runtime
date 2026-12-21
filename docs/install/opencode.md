# OpenCode · joLink

[Common steps](../../INSTALL.md) · [简体中文](opencode.zh-CN.md)

## MCP

Use the active global `opencode.json` or `opencode.jsonc`. Inspect `XDG_CONFIG_HOME`, `OPENCODE_CONFIG_DIR` and `OPENCODE_CONFIG` first; never treat a project override as a user file. Use appendix A (`mcp`, command array and `environment`), preserving any JSONC comments.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.config/opencode/opencode.json" opencode official
```

## Hook

Skip. Do not add an OpenCode plugin as a substitute for a command hook.

## Check and hand off

Check `mcp.jolink-runtime`. Use `opencode mcp list`. Check which configuration wins if the server is missing. Reload the client if necessary.

Official references: [MCP](https://opencode.ai/docs/mcp-servers/) · [Plugins](https://opencode.ai/docs/plugins/) · [Config](https://opencode.ai/docs/config/)
