# OpenCode · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](opencode.md)

## MCP

使用生效的全局 `opencode.json` 或 `opencode.jsonc`。先核实 `XDG_CONFIG_HOME`、`OPENCODE_CONFIG_DIR` 和 `OPENCODE_CONFIG`；不要把项目覆盖当用户文件。按附录 A 合并（`mcp`、命令数组、`environment`），保留 JSONC 注释。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.config/opencode/opencode.json" opencode cn
```

## Hook

跳过。不要额外安装 OpenCode 插件代替命令 Hook。

## 检查与交接

确认 `mcp.jolink-runtime`。用 `opencode mcp list` 检查。未找到时核实配置优先级，按需重载。

官方参考：[MCP](https://opencode.ai/docs/mcp-servers/) · [Plugins](https://opencode.ai/docs/plugins/) · [Config](https://opencode.ai/docs/config/)
