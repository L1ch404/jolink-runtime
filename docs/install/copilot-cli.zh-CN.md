# GitHub Copilot CLI · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](copilot-cli.md)

## MCP

用户配置为 `$COPILOT_HOME/mcp-config.json`，默认 `~/.copilot/mcp-config.json`，可与 VS Code 共用。新增：

```console
copilot mcp add jolink-runtime --timeout 60000 --env JOLINK_DOWNLOAD_MIRROR=cn --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

已有条目用附录 A，保留工具限制。`tools: ["*"]` 仅控制可见性，不自动批准。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.copilot/mcp-config.json" copilot cn
```

`timeout` 单位是毫秒。为 joLink 新注册的条目设置 60000，留出 45 秒同步等待之外的通信时间。旧版 CLI 不识别 `--timeout` 时使用附录 A。若用户已显式配置更短的时间，保留原值并提醒用户。

## Hook

可选 `sessionStart`，写入 `$COPILOT_HOME/hooks/jolink-discovery.json`，默认目录 `~/.copilot/hooks/`。命令型提交事件不能补充上下文。复用已有 VS Code 注册。

```console
uvx --from jolink-runtime@latest jolink-discovery install copilot
```

## 检查与交接

`copilot mcp get jolink-runtime` 只看注册，Enabled 不等于握手成功。用已加载 CLI 的 `/mcp` 检查；按需审核 Hook 并新开会话。

官方参考：[MCP](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) · [Hooks](https://docs.github.com/en/copilot/reference/hooks-reference)
