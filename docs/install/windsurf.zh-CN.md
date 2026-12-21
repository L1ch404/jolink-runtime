# Windsurf / Cascade（旧版） · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](windsurf.md)

## MCP

仅用于仍在使用旧版 Windsurf / Cascade 的客户端。先确认下方用户路径实际生效，再用附录 A。上游 MCP 页面已转到 Devin Local；若实际使用的是后者，请在公共入口改选 Devin Local。不要同时写两套。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.codeium/windsurf/mcp_config.json" basic cn
```

## Hook

跳过。旧版 Cascade 的提交前事件未确认可注入上下文。

## 检查与交接

检查 `mcpServers.jolink-runtime` 及 Cascade 内服务状态。必要时请用户刷新 MCP 列表。

官方参考：[MCP](https://docs.windsurf.com/windsurf/cascade/mcp) · [Hooks](https://docs.windsurf.com/zh/windsurf/cascade/hooks)
