# Roo Code（存量安装） · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](roo-code.md)

## MCP

上游扩展已停止维护。仅处理已有、仍可用的兼容安装。使用附录 B 在编辑器用户目录定位 `mcp_settings.json`，不要新建项目 `.roo/mcp.json`。以 VS Code 为例：

```console
uv run --no-project --python 3.11 python find_mcp.py Code
```

将 `ROO_FILE` 替换为已确认的用户文件，再用附录 A。没有找到或存在歧义时请用户提供路径，不另装扩展。

```console
uv run --no-project --python 3.11 python merge_mcp.py "ROO_FILE" basic cn
```

## Hook

跳过。没有可用的 joLink 发现 Hook。

## 检查与交接

检查 `mcpServers.jolink-runtime`。若扩展已无法连接，只报告配置状态。

官方参考：[MCP](https://docs.roocode.com/features/mcp/using-mcp-in-roo) · [Archive](https://github.com/RooCodeInc/Roo-Code)
