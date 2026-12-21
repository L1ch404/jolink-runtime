# Claude Code · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](claude-code.md)

## MCP

使用用户级作用域，不用默认的 local 或项目 `.mcp.json`。默认文件 `~/.claude.json`。设置了 `CLAUDE_CONFIG_DIR` 时按 CLI 生效的用户文件操作。新增：

```console
claude mcp add --transport stdio --scope user jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=cn --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

已有条目或无 CLI：用附录 A 合并到顶层 `mcpServers`，不要写入项目覆盖项。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.claude.json" stdio cn
```

## Hook

可选 `UserPromptSubmit`，配置在 `~/.claude/settings.json`（尊重 `CLAUDE_CONFIG_DIR`），与 MCP 不是同一个文件。

```console
uvx --from jolink-runtime@latest jolink-discovery install claude
```

## 检查与交接

用 `claude mcp get jolink-runtime` 看注册，`/mcp` 或 `claude mcp list` 看连接。通过 `/hooks` 核对 Hook，按需重新打开会话。

官方参考：[MCP](https://code.claude.com/docs/en/mcp) · [Hooks](https://code.claude.com/docs/en/hooks)
