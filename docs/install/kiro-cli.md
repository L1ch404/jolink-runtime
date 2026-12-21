# Kiro CLI · joLink

[Common steps](../../INSTALL.md) · [简体中文](kiro-cli.zh-CN.md)

## MCP

Use appendix A on the user file below, not workspace `.kiro/settings/mcp.json`. Preserve tool approvals.

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.kiro/settings/mcp.json" basic official
```

Check the active custom agent’s `includeMcpJson` and any same-name inline server. If the profile excludes shared servers, report the conflict; do not silently widen its tools.

## Hook

For CLI V3 only. Do not install the standalone file for CLI 2.x. Optional `UserPromptSubmit` in `~/.kiro/hooks/jolink-discovery.json`.

```console
uvx --from jolink-runtime@latest jolink-discovery install kiro
```

## Check and hand off

Check `kiro-cli mcp list global`. If login is required, stop and ask the user to sign in with `kiro-cli login`. After login, use `kiro-cli mcp status --name jolink-runtime` if supported.

Official references: [MCP](https://kiro.dev/docs/mcp/configuration/) · [Hooks](https://kiro.dev/docs/hooks/types/) · [CLI](https://kiro.dev/docs/cli/reference/cli-commands/) · [Profiles](https://kiro.dev/docs/cli/v3/agent-config/)
