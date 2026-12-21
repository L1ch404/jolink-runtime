# Kiro CLI · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](kiro-cli.md)

## MCP

使用附录 A 合并下方用户文件，不写工作区 `.kiro/settings/mcp.json`，保留工具审批设置。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.kiro/settings/mcp.json" basic cn
```

检查当前自定义 Agent 的 `includeMcpJson` 和同名内联服务。若 profile 排除共享配置，告知用户，不静默扩大工具范围。

## Hook

仅用于 CLI V3。CLI 2.x 不安装此独立文件。 可选 `UserPromptSubmit`，写入 `~/.kiro/hooks/jolink-discovery.json`。

```console
uvx --from jolink-runtime@latest jolink-discovery install kiro
```

## 检查与交接

用 `kiro-cli mcp list global` 看注册。若提示未登录，停止并请用户运行 `kiro-cli login`。登录后，版本支持时用 `kiro-cli mcp status --name jolink-runtime` 检查。

官方参考：[MCP](https://kiro.dev/docs/mcp/configuration/) · [Hooks](https://kiro.dev/docs/hooks/types/) · [CLI](https://kiro.dev/docs/cli/reference/cli-commands/) · [Profiles](https://kiro.dev/docs/cli/v3/agent-config/)
