# CodeBuddy Code CLI · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](codebuddy-cli.md)

## MCP

按顺序使用**第一个已存在**的用户文件：`~/.codebuddy/.mcp.json` → `~/.codebuddy/mcp.json` → `~/.codebuddy.json`。都不存在时才创建第一项。尊重 `CODEBUDDY_CONFIG_DIR`。新增：

```console
codebuddy mcp add --scope user jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=cn --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

已有条目用附录 A，把下方路径改成选中的文件。不要新建高优先级文件遮住已有配置。

```console
uv run --no-project --python 3.11 python merge_mcp.py "~/.codebuddy/.mcp.json" stdio cn
```

## Hook

可选 `UserPromptSubmit`，写入 `~/.codebuddy/settings.json`（尊重目录覆盖）。若 IDE 已注册则复用。Windows 需有 Git Bash。

```console
uvx --from jolink-runtime@latest jolink-discovery install codebuddy
```

## 检查与交接

用 `codebuddy mcp get jolink-runtime`、`codebuddy mcp list` 检查。外部修改的 Hook 交给用户在 `/hooks` 审核，再新建会话。

官方参考：[MCP](https://www.codebuddy.cn/docs/cli/mcp) · [Hooks](https://www.codebuddy.cn/docs/cli/hooks)
