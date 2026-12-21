# Kiro IDE · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](kiro-ide.md)

## MCP

使用附录 A 合并下方用户文件，不写工作区 `.kiro/settings/mcp.json`，保留工具审批设置。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.kiro/settings/mcp.json" basic cn
```

若当前工作区出现其他同名定义，先检查配置优先级，不能据此认定用户配置失效。

## Hook

仅用于支持独立 JSON Hook 的 IDE 版本。 可选 `UserPromptSubmit`，写入 `~/.kiro/hooks/jolink-discovery.json`。

```console
uvx --from jolink-runtime@latest jolink-discovery install kiro
```

## 检查与交接

检查 Kiro 的 MCP 服务列表及 Hook 状态。必要时请用户审核并新开 IDE 会话。

官方参考：[MCP](https://kiro.dev/docs/mcp/configuration/) · [Hooks](https://kiro.dev/docs/hooks/types/)
