# Install joLink for the current agent

[简体中文](INSTALL.zh-CN.md) · [Overview](README.md)

This is the common procedure for the installing agent. **Read this file and exactly one matching client guide.** Install the local stdio MCP server at user scope on the machine that runs it. Do not change project files, global instructions or other clients. Enable the optional discovery hook only on request (the full README prompt requests it).

## 1. Select one client guide

Identify the actual host and surface, not the model name. Ask once if unclear. Resolve the link relative to this file, keeping the repository, branch or commit and language. For plain text from GitHub, replace the final `INSTALL.md` in the URL with the relative path below. **If you cannot retrieve the selected guide, stop and explain; do not guess another client.**

- [Codex (desktop, CLI, IDE)](docs/install/codex.md)
- [Claude Code](docs/install/claude-code.md)
- [Cursor IDE / agent CLI](docs/install/cursor.md)
- [VS Code / GitHub Copilot](docs/install/vscode.md)
- [GitHub Copilot CLI](docs/install/copilot-cli.md)
- [CodeBuddy Code CLI](docs/install/codebuddy-cli.md)
- [CodeBuddy IDE / editor extension](docs/install/codebuddy-ide.md)
- [Gemini CLI](docs/install/gemini-cli.md)
- [OpenCode](docs/install/opencode.md)
- [Cline CLI](docs/install/cline-cli.md)
- [Cline extension](docs/install/cline.md)
- [Roo Code (legacy)](docs/install/roo-code.md)
- [Windsurf / Cascade (legacy)](docs/install/windsurf.md)
- [Devin Local](docs/install/devin.md)
- [Kiro IDE](docs/install/kiro-ide.md)
- [Kiro CLI](docs/install/kiro-cli.md)

Read that guide's limits first. Identify the active profile, overrides, user config, shared registrations and any existing server with the same name. For an unlisted client, confirm its user-level stdio configuration before proceeding. Do not guess a path or fall back to project scope.

## 2. Prepare uv

```console
uv --version
uvx --version
```

If both work, skip installation. Otherwise use one [official uv command](https://docs.astral.sh/uv/getting-started/installation/). No preinstalled Python or pip required.

macOS / Linux:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Recheck `uvx --version`. If this shell has a stale PATH, use the executable path printed by the installer. Only when a recipe needs Python, let uv [prepare it](https://docs.astral.sh/uv/guides/install-python/#automatic-python-downloads) with the following command. Report network or policy restrictions without disabling TLS verification.

```console
uv run --no-project --python 3.11 python --version
```

## 3. Register MCP once using the client guide

Server name: `jolink-runtime`. This is the **host launch command**; do not start it separately as a connection check:

```text
uvx jolink-runtime@latest
```

- Defaults for this server only: `JOLINK_DOWNLOAD_MIRROR=official` and `JOLINK_JDT_GC_AFTER_BUILD=1`. For mainland China, `cn` prefers the joLink mirror for the Worker JRE and TUNA for Eclipse. For Lombok it tries Aliyun, Huawei Cloud and then Maven Central. The joLink mirror logs source IPs and download requests. This does not change uv, PyPI or GitHub downloads.
- Use one registration route. Native add commands are for new entries. For existing entries, check and fill missing settings without duplicating them. Preserve version pins, arguments, other servers, proxies, tool restrictions, disabled settings and approvals. Hand off conflicting sources, wrappers or a same-name remote server instead of overwriting them.
- Use your file tool to save only required helpers into a new empty temporary directory. **Run helper commands there**. For `merge_mcp.py` and `find_mcp.py` see appendices A and B in this file. Examples use default paths; substitute the actual absolute path for confirmed overrides. Do not print secrets or full configurations.
- Only if the client cannot find uvx, use `command -v uvx` or PowerShell `(Get-Command uvx).Source` to obtain the absolute path. Keep executable and arguments separate. Do not embed shell quotes in JSON paths.

## 4. Enable discovery only if requested

If not requested or the guide says unsupported, go to step 5. Otherwise run the guide's single `uvx --from` command. Do not download another script on success. Append `--config` and an absolute file path only for a confirmed user-level override. Use appendix C **only if the published package lacks the entry point or cannot be obtained**. Never bypass review, customization, conflicts or disabled settings with the fallback.

The script checks for Maven, Gradle or Java source directories locally. A Kotlin-only Gradle project can match too. Prompt events remind on user submissions 1, 6, 11, … per session, staying silent without a stable session identifier. Start-only hooks remind at each start event. The hook does not analyze, save or upload messages, or run tests.

The copy lives at `~/.jolink/hooks/<client argument>/jolink-discovery.py`. On startup, MCP refreshes only installed, unmodified managed copies and never registers a hook. Rerun installation after changing base Python. To disable reminders, disable or remove just the client's joLink command.

## 5. Check the configuration and hand off

Inspect the saved server name, executable, arguments, environment and preservation of previous settings. For hooks, check the event, interpreter, script path and a single registration. Report actual paths and distinguish saved, pending approval and connected.

If tools are not loaded or approval is needed, **stop here**. Tell the user how to reconnect or reload as described in the client guide and start a new chat. Do not approve commands or trust a workspace for them, kill processes, reinstall or write a separate MCP client. A stale conversation tool list does not indicate install failure.

## 6. Verify only in a loaded session

Call `java_status({})` once through the exposed joLink tool. No running application is fine. If installed, check hook approval and execution separately using client lists or logs. Files alone do not prove execution. Report anything unverified and stop. Do not start applications or run tests.

---

## Appendix A · Only for JSON merge commands

Save as `merge_mcp.py` and run the command in the guide. A strict JSON parse error leaves the file untouched. For JSONC or comments, first generate a sample with a new target in the temporary directory. Merge only the relevant entry with a file editor, retaining comments and other fields. Check with a JSONC-aware parser. Do not rewrite the file as JSON.

```python
# jolink: merge-mcp
import json, os, shutil, sys, time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
target = Path(os.path.expandvars(sys.argv[1])).expanduser()
kind, mirror = sys.argv[2:4]
root_key = {"stdio": "mcpServers", "basic": "mcpServers", "gemini": "mcpServers",
            "copilot": "mcpServers", "copilot_stdio": "mcpServers",
            "vscode": "servers", "opencode": "mcp"}[kind]
original = target.read_bytes() if target.exists() else None
# JSONC is edited separately below; a parse error leaves the original untouched.
data = json.loads(original.decode("utf-8-sig")) if original else {}
entry = data.setdefault(root_key, {}).setdefault("jolink-runtime", {})
if kind == "opencode":
    entry.setdefault("type", "local")
    entry.setdefault("command", ["uvx", "jolink-runtime@latest"])
    entry.setdefault("enabled", True)
    env = entry.setdefault("environment", {})
else:
    entry.setdefault("command", "uvx")
    entry.setdefault("args", ["jolink-runtime@latest"])
    if kind in {"stdio", "vscode"}:
        entry.setdefault("type", "stdio")
    elif kind in {"copilot", "copilot_stdio"}:
        entry.setdefault("type", "local" if kind == "copilot" else "stdio")
        entry.setdefault("tools", ["*"])
    env = entry.setdefault("env", {})
if kind in {"gemini", "copilot", "copilot_stdio"}:
    entry.setdefault("timeout", 60000)
env.setdefault("JOLINK_DOWNLOAD_MIRROR", mirror)
env.setdefault("JOLINK_JDT_GC_AFTER_BUILD", "1")
encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
if encoded != original:
    target.parent.mkdir(parents=True, exist_ok=True)
    if original is not None:
        backup = target.with_name(target.name + ".jolink-" + str(time.time_ns()) + ".bak")
        shutil.copy2(target, backup)
        print("backup:", backup)
    target.write_bytes(encoded)
print("saved:", target)
```

## Appendix B · Only for unknown editor config locations

Save as `find_mcp.py`. The last argument is the editor's user-data directory name or the absolute custom `User` directory. This lists candidates only. Confirm the active profile if multiple files match. If no path is known or found, ask for the exact path; do not edit internal databases.

```python
# jolink: find-config
import os, sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
home = Path.home()
base = (home / "Library/Application Support" if sys.platform == "darwin"
        else Path(os.environ["APPDATA"]) if os.name == "nt"
        else Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config"))))
location = Path(os.path.expandvars(sys.argv[1])).expanduser()
root = location if location.is_absolute() else base / location / "User"
names = {"mcp.json", ".mcp.json", "mcp_config.json",
         "cline_mcp_settings.json", "mcp_settings.json"}
print("search_root:", root)
for path in sorted(root.rglob("*")) if root.is_dir() else ():
    if path.is_file() and (path.name in names or path.name == "mcp.jsonc"):
        print(path)
```

## Appendix C · Only if the packaged hook is unavailable

Run one block in the temporary directory. If this guide is not from main, use the same ref. Alternatively, copy the [local source](src/jolink_runtime/discovery_hook.py) as `jolink-discovery.py`.

```sh
jolink_ref=main
jolink_hook="./jolink-discovery.py"
curl --fail --location --show-error --retry 2 "https://raw.githubusercontent.com/L1ch404/jolink-runtime/$jolink_ref/src/jolink_runtime/discovery_hook.py" --output "$jolink_hook" ||
curl --fail --location --show-error --header 'Accept: application/vnd.github.raw+json' "https://api.github.com/repos/L1ch404/jolink-runtime/contents/src/jolink_runtime/discovery_hook.py?ref=$jolink_ref" --output "$jolink_hook"
```

```powershell
$JolinkRef = "main"
$JolinkHook = Join-Path (Get-Location) "jolink-discovery.py"
try {
    Invoke-WebRequest -ErrorAction Stop -UseBasicParsing -Uri "https://raw.githubusercontent.com/L1ch404/jolink-runtime/$JolinkRef/src/jolink_runtime/discovery_hook.py" -OutFile $JolinkHook
} catch {
    Invoke-WebRequest -ErrorAction Stop -UseBasicParsing -Headers @{ Accept = "application/vnd.github.raw+json" } -Uri "https://api.github.com/repos/L1ch404/jolink-runtime/contents/src/jolink_runtime/discovery_hook.py?ref=$JolinkRef" -OutFile $JolinkHook
}
```

Verify the source and inspect the script. On failure or HTML, skip the hook and report it. Replace `CLIENT` below with the argument after `install` in your guide. Return to step 5 on success.

```console
uv run --no-project --python 3.11 python -I jolink-discovery.py install CLIENT
```
