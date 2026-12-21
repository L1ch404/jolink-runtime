# Codex (desktop, CLI, IDE) · joLink

[Common steps](../../INSTALL.md) · [简体中文](codex.zh-CN.md)

## MCP

Use `$CODEX_HOME/config.toml`, default `~/.codex/config.toml`. If `CODEX_HOME` is explicitly set, ensure that directory exists. Desktop, CLI and IDE extension share it. For a new entry with CLI:

```console
codex mcp add jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=official --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

**Instead**, for an existing entry or without the CLI, save the following as `merge_codex.py` in the temporary directory. `tomlkit` preserves comments. Replace the default path if overridden.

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
uv run --no-project --python 3.11 --with tomlkit python merge_codex.py "~/.codex/config.toml" official
```

## Hook

Optional `UserPromptSubmit` in `$CODEX_HOME/hooks.json`. Check existing inline `[hooks]` in `config.toml` first; do not duplicate a handler.

```console
uvx --from jolink-runtime@latest jolink-discovery install codex
```

## Check and hand off

Use `codex mcp get jolink-runtime` when available, otherwise inspect `[mcp_servers.jolink-runtime]`. For hook review use `/hooks` in CLI or Settings → Hooks in desktop. Reload the server or restart the client, then open a new chat.

Official references: [MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [Hooks](https://learn.chatgpt.com/docs/hooks)
