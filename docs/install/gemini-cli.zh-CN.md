# Gemini CLI · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](gemini-cli.md)

## MCP

新增时显式选 user（默认是项目）。`uvx` 是第二个位置参数，前面不要加 `--`。

```console
gemini mcp add --scope user --timeout 60000 --env=JOLINK_DOWNLOAD_MIRROR=cn --env=JOLINK_JDT_GC_AFTER_BUILD=1 jolink-runtime uvx jolink-runtime@latest
```

已有条目或没有 CLI 时用附录 A。`timeout` 是 MCP 连接超时（毫秒），不是 Java 测试时限；保留已有值。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.gemini/settings.json" gemini cn
```

## Hook

可选 `BeforeAgent`。与 `mcpServers` 共用 `~/.gemini/settings.json`，合并前重新读取，保留两个区段。

```console
uvx --from jolink-runtime@latest jolink-discovery install gemini
```

## 检查与交接

用 `gemini mcp list` 或 `/mcp` 检查。若需信任工作区或登录，交给用户确认后在目标工作区重新打开 CLI。

官方参考：[MCP](https://geminicli.com/docs/tools/mcp-server/) · [Hooks](https://geminicli.com/docs/hooks/reference/)
