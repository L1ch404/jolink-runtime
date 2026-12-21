# Codex（桌面端、CLI、IDE） · joLink

[返回公共流程](../../INSTALL.zh-CN.md) · [English](codex.md)

## MCP

使用 `$CODEX_HOME/config.toml`，默认 `~/.codex/config.toml`。若显式设置了 `CODEX_HOME` 但目录不存在，先核对路径，再创建该用户目录。桌面端、CLI 和 IDE 插件共用。新条目且已有 CLI 时运行：

```console
codex mcp add jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=cn --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

已有条目或没有 CLI 时**改用**下方脚本。在临时目录保存为 `merge_codex.py`。`tomlkit` 用于保留注释。设置了目录覆盖就替换下面的路径。

```python
# jolink: merge-codex
import os, shutil, sys, time
from pathlib import Path
import tomlkit

sys.stdout.reconfigure(encoding="utf-8")
target = Path(os.path.expandvars(sys.argv[1])).expanduser()
mirror = sys.argv[2]
original = target.read_bytes() if target.exists() else b""
data = tomlkit.parse(original.decode("utf-8-sig"))
entry = data.setdefault("mcp_servers", {}).setdefault("jolink-runtime", {})
entry.setdefault("command", "uvx")
entry.setdefault("args", ["jolink-runtime@latest"])
env = entry.setdefault("env", {})
env.setdefault("JOLINK_DOWNLOAD_MIRROR", mirror)
env.setdefault("JOLINK_JDT_GC_AFTER_BUILD", "1")
encoded = tomlkit.dumps(data).encode("utf-8")
if encoded != original:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        backup = target.with_name(target.name + ".jolink-" + str(time.time_ns()) + ".bak")
        shutil.copy2(target, backup)
        print("backup:", backup)
    target.write_bytes(encoded)
print("saved:", target)
```

```console
uv run --no-project --python 3.11 --with tomlkit python merge_codex.py "~/.codex/config.toml" cn
```

## Hook

可选 `UserPromptSubmit`，写入 `$CODEX_HOME/hooks.json`。先检查 `config.toml` 的内联 `[hooks]`，不重复注册。

```console
uvx --from jolink-runtime@latest jolink-discovery install codex
```

## 检查与交接

有 CLI 时用 `codex mcp get jolink-runtime`，否则检查 `[mcp_servers.jolink-runtime]`。Hook 由用户在 CLI `/hooks` 或桌面设置 → Hooks 审核。按需重连服务或重启客户端，再新建对话。

官方参考：[MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [Hooks](https://learn.chatgpt.com/docs/hooks)
