# Kiro IDE · joLink

[Common steps](../../INSTALL.md) · [简体中文](kiro-ide.zh-CN.md)

## MCP

Use appendix A on the user file below, not workspace `.kiro/settings/mcp.json`. Preserve tool approvals.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.kiro/settings/mcp.json" basic official
```

If another joLink definition is visible, check the active workspace’s precedence before assuming the user entry failed.

## Hook

Only for IDE versions supporting standalone JSON hooks. Optional `UserPromptSubmit` in `~/.kiro/hooks/jolink-discovery.json`.

```console
uvx --from jolink-runtime@latest jolink-discovery install kiro
```

## Check and hand off

Check Kiro’s MCP server list and hook status. Review pending approvals and start a new IDE chat if needed.

Official references: [MCP](https://kiro.dev/docs/mcp/configuration/) · [Hooks](https://kiro.dev/docs/hooks/types/)
