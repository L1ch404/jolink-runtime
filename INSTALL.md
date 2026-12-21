# Install joLink MCP, Skill and optional discovery hook

[简体中文](INSTALL.zh-CN.md) · [Overview](README.md)

Configure MCP and the English `jolink-java` Skill for the current agent at user scope.
Only perform step 5 when the user explicitly asks for discovery (the full README prompt does).
For MCP and Skill alone, skip the hook. Never write, migrate or remove global rules or project instructions.
Complete the steps you can perform; ask only when the target client or an action
requiring the user's participation is unclear. Do not launch a business application
or run its tests as part of installation.

**Configuration and client verification are separate stages.** This conversation
can finish by saving and checking the MCP configuration, Skill and requested hook.
If the client has not loaded them, hand off to the user in step 6 and stop; that is
a normal completion of configuration, not a failed installation. Step 7 is only
for a conversation in which the client has loaded the tools and instructions.

This is an executable installation guide, not a list of research assignments.
For a listed client, use the steps and templates here; the official links are
references, not required reading during every installation. Consult them only
when the installed client's version or UI differs. Read the common steps and
**one** matching client row, not every client's instructions. This guide assumes
terminal and file-edit tools only; GUI automation is not a prerequisite.

## 0. Stage the English Skill

Download and inspect the Skill before editing client files. No clone required.
Installing the PyPI package does not write a Skill or register a hook. Configure the optional hook in step 5.
If using a local checkout, use its files instead. If this guide came from a ref
other than `main`, set that same ref below; do not guess a Git tag from a PyPI version.

macOS/Linux (run in one shell):

```sh
jolink_ref=main
jolink_stage="$(mktemp -d "${TMPDIR:-/tmp}/jolink-install.XXXXXX")" || exit 1
jolink_raw="https://raw.githubusercontent.com/L1ch404/jolink-runtime/$jolink_ref"
curl --fail --location --show-error --retry 2 "$jolink_raw/skills/jolink-java/SKILL.md" --output "$jolink_stage/SKILL.md" &&
printf '%s\n' "$jolink_stage"
```

Windows PowerShell (run in one session):

```powershell
$ErrorActionPreference = "Stop"
$JolinkRef = "main"
$JolinkStage = Join-Path ([IO.Path]::GetTempPath()) ("jolink-install-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $JolinkStage | Out-Null
$JolinkRaw = "https://raw.githubusercontent.com/L1ch404/jolink-runtime/$JolinkRef"
Invoke-WebRequest -UseBasicParsing -Uri "$JolinkRaw/skills/jolink-java/SKILL.md" -OutFile (Join-Path $JolinkStage "SKILL.md")
Write-Output $JolinkStage
```

Read the file as UTF-8 and check for `name: jolink-java` in the frontmatter. Preserve the English text.
On download failure or HTML, leave the client untouched, note the URL and error and try the fallback below.
Keep the staging path for steps 4–5. If your terminal tool creates a fresh shell
for every command, retain the returned absolute path instead of relying on shell variables.

### Only if Raw GitHub is unreachable

GitHub's own [Contents API](https://docs.github.com/en/rest/repos/contents#get-repository-content)
can return the same raw files. This is not a third-party mirror. Use this alternative
only if the first download route fails; keep the same ref. Public files need no token.
If both routes fail, use the user's approved proxy or supplied files, then stop trying
other download hosts. The package/Worker mirror setting does not fix these downloads.

macOS/Linux:

```sh
jolink_ref=main
jolink_stage="$(mktemp -d "${TMPDIR:-/tmp}/jolink-install.XXXXXX")" || exit 1
jolink_api="https://api.github.com/repos/L1ch404/jolink-runtime/contents"
curl --fail --location --show-error --header 'Accept: application/vnd.github.raw+json' "$jolink_api/skills/jolink-java/SKILL.md?ref=$jolink_ref" --output "$jolink_stage/SKILL.md" &&
printf '%s\n' "$jolink_stage"
```

Windows PowerShell:

```powershell
$ErrorActionPreference = "Stop"
$JolinkRef = "main"
$JolinkStage = Join-Path ([IO.Path]::GetTempPath()) ("jolink-install-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $JolinkStage | Out-Null
$JolinkApi = "https://api.github.com/repos/L1ch404/jolink-runtime/contents"
$JolinkHeaders = @{ Accept = "application/vnd.github.raw+json" }
Invoke-WebRequest -UseBasicParsing -Headers $JolinkHeaders -Uri "$JolinkApi/skills/jolink-java/SKILL.md?ref=$JolinkRef" -OutFile (Join-Path $JolinkStage "SKILL.md")
Write-Output $JolinkStage
```


## 1. Select paths for the current client

Identify the client and its surface (CLI, desktop, or editor extension) from the
current session. Ask once only if unclear. The commands run on the developer machine
where that client starts MCP, not an unrelated SSH/container environment.

Use the matching row only. Paths below are user-level defaults; expand the actual
home/config overrides before writing. Reuse an already active installation.
The format name is an argument to the merge command in step 3, not a new joLink option.

This guide adds joLink to an **already installed agent**. It does not register
client accounts or configure model credentials. For a fresh client still at its
login/provider setup screen, finish the known file installation and hand off the
missing client initialization. Do not copy another client's credentials or treat
“not logged in” as a joLink installation failure.

| Client | MCP config / method | Format | English Skill file | Reference |
|---|---|---|---|---|
| Codex desktop / CLI / IDE extension | `$CODEX_HOME/config.toml`, otherwise `~/.codex/config.toml`; native command or TOML command below | `codex` | `~/.agents/skills/jolink-java/SKILL.md` | [MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli), [Skills](https://learn.chatgpt.com/docs/build-skills) |
| Claude Code | `~/.claude.json`, top-level server entry; not project `.mcp.json` | `stdio` | `~/.claude/skills/jolink-java/SKILL.md` | [MCP](https://code.claude.com/docs/en/mcp), [Skills](https://code.claude.com/docs/en/skills) |
| Cursor IDE / CLI | `~/.cursor/mcp.json` | `basic` | `~/.cursor/skills/jolink-java/SKILL.md` | [MCP](https://cursor.com/docs/mcp), [Skills](https://cursor.com/docs/skills) |
| VS Code / GitHub Copilot | Local harness: active profile's `mcp.json`, or `code --add-mcp` in step 3.1 for a new entry. Copilot harness: `$COPILOT_HOME/mcp-config.json`, otherwise `~/.copilot/mcp-config.json`. Configure only the harness in use | `vscode` for Local; `copilot` for Copilot | `~/.copilot/skills/jolink-java/SKILL.md` | [MCP](https://code.visualstudio.com/docs/agent-customization/mcp-servers), [Skills](https://code.visualstudio.com/docs/agent-customization/agent-skills) |
| GitHub Copilot CLI | `$COPILOT_HOME/mcp-config.json`, otherwise `~/.copilot/mcp-config.json` | `copilot` | `~/.copilot/skills/jolink-java/SKILL.md` | [Configuration](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) |
| CodeBuddy Code CLI | First existing: `~/.codebuddy/.mcp.json` → `~/.codebuddy/mcp.json` → `~/.codebuddy.json`; if none exist create the first. Respect `CODEBUDDY_CONFIG_DIR` for the config directory | `stdio` | `~/.codebuddy/skills/jolink-java/SKILL.md` | [MCP and precedence](https://www.codebuddy.cn/docs/cli/mcp) |
| CodeBuddy IDE / editor plugin | CodeBuddy CN IDE 4.12 was tested with `~/.codebuddy/mcp.json` (not the CLI's default `.mcp.json`). Reuse the active file for other versions/plugins; discover it below if unclear | `stdio` | IDE: `~/.codebuddy/skills/jolink-java/SKILL.md`; plugin: reuse its known user Skill location | [IDE MCP](https://www.codebuddy.cn/docs/ide/User-guide/MCP), [IDE scope](https://www.codebuddy.cn/docs/ide/User-guide/Overview) |
| Gemini CLI | `~/.gemini/settings.json` | `gemini` | `~/.gemini/skills/jolink-java/SKILL.md` | [MCP](https://geminicli.com/docs/tools/mcp-server/), [Skills](https://geminicli.com/docs/cli/skills/) |
| OpenCode | Active `opencode.json` / `opencode.jsonc` in the user config directory, normally `~/.config/opencode/`; respect explicit config overrides | `opencode` | `~/.config/opencode/skills/jolink-java/SKILL.md` | [Configuration](https://opencode.ai/docs/config/), [MCP](https://opencode.ai/docs/mcp-servers/) |
| Cline | CLI and newer extension (4.1 tested): `~/.cline/data/settings/cline_mcp_settings.json`, respecting `CLINE_MCP_SETTINGS_PATH`. Older extensions keep the file under editor `User/globalStorage`; discover and update that existing file, not a second copy | `basic` | `~/.cline/skills/jolink-java/SKILL.md` | [MCP](https://docs.cline.bot/mcp/mcp-overview), [Skills](https://docs.cline.bot/customization/skills) |
| Roo Code | Discover the editor extension's `mcp_settings.json` below; do not create project `.roo/mcp.json` for a user install | `basic` | `~/.roo/skills/jolink-java/SKILL.md` | [MCP](https://docs.roocode.com/features/mcp/using-mcp-in-roo), [Skills](https://docs.roocode.com/features/skills) |
| Windsurf / Cascade | Legacy: `~/.codeium/windsurf/mcp_config.json`. Newer Devin Desktop Cascade: `$XDG_CONFIG_HOME/devin/mcp_config.json` or `~/.config/devin/mcp_config.json`; Windows `%APPDATA%\\devin\\mcp_config.json`. Use the installed product's existing route, not all of them | `basic` | `~/.codeium/windsurf/skills/jolink-java/SKILL.md`; reuse recognized `~/.config/devin/skills/jolink-java/SKILL.md` if already active | [MCP](https://docs.windsurf.com/windsurf/cascade/mcp), [Skills](https://docs.windsurf.com/windsurf/cascade/skills) |
| Kiro IDE / CLI | `~/.kiro/settings/mcp.json` | `basic` | `~/.kiro/skills/jolink-java/SKILL.md` | [MCP](https://kiro.dev/docs/mcp/configuration/), [Skills](https://kiro.dev/docs/skills/) |

Do not create a higher-priority file that hides an existing CodeBuddy configuration.
Inspect same-name project/plugin entries if a user-level edit is being overridden.
Compatible clients may also load `.agents/skills` or another client's Skill folder:
update the recognized copy instead of installing duplicates.

### Discover an editor-managed config from the terminal

Use this only for an editor/profile route whose exact file is not known. After
step 2 makes uv available, save this block as `find_mcp.py` in the staging directory
using the agent's file tool. It only prints filenames; it does not inspect secrets,
write configuration, or select an arbitrary first match.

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

Run with the actual editor's user-data folder name, for example `Code`,
`Code - Insiders`, `Cursor`, `CodeBuddy`, or `Windsurf`. Example for CodeBuddy:

```sh
uv run --no-project --python 3.11 python "$jolink_stage/find_mcp.py" CodeBuddy
```

```powershell
uv run --no-project --python 3.11 python (Join-Path $JolinkStage "find_mcp.py") CodeBuddy
```

Read the matching client/profile file before selecting it. Multiple results require
identifying the active profile; zero results means the path is still unknown.
For a custom user-data directory, pass its absolute `User` path to this same command.
It searches only the selected editor directory, not the fixed home paths listed
for Cline or CodeBuddy. An empty result is not a reason to repeatedly reinstall.
For a fresh closed-source IDE/plugin without a documented file path or CLI,
report that component as needing the user's config-file path. Do not guess a path,
edit internal databases, install another client, or switch to project scope silently.

For a listed fixed-path client, an absent config is normal: the merge command can
create it. For a client not listed, establish its supported local stdio configuration
first, then use the same command and instruction files.

## 2. Make uvx available

No preinstalled Python or pip is required. Install uv with its standalone installer,
not `pip install uv`. uv supplies a compatible Python for the commands below.
[uv's automatic Python downloads](https://docs.astral.sh/uv/guides/install-python/#automatic-python-downloads)
are enabled by default; an existing installation does not need to be replaced.

Run:

```sh
uv --version
uvx --version
```

If both work, use the Python check below. Otherwise install uv using the appropriate
[official command](https://docs.astral.sh/uv/getting-started/installation/).

macOS/Linux:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Windows PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Confirm `uvx --version` works after installation. uvx will download and cache
joLink from PyPI and prepare its Python environment. Do not separately install
joLink globally, clone its repository, or locate a joLink executable.

Confirm that uv can run the helper interpreter before editing client files:

```console
uv run --no-project --python 3.11 python --version
```

If Python 3.11 is missing, uv downloads and manages it. This command does not
install a system-wide Python, change the user's default interpreter, or require
an administrator. If network policy or `UV_PYTHON_DOWNLOADS=never` prevents it,
report that precise blocker; do not repeatedly retry or override the policy.

If uvx was just installed but this shell cannot find it, use the executable path
reported by the installer, or add that directory to this shell's PATH only. Do not
block the installation on asking the user to open another terminal. For a GUI client's specific `uvx not found`
error, resolve it with `command -v uvx` (macOS/Linux) or
`(Get-Command uvx -CommandType Application).Source` (PowerShell), then use that
executable's absolute path as `command`. Keep its arguments separate; an executable
path containing spaces is one JSON string, without extra embedded shell quotes.
Do not add a `cmd /c` wrapper merely because the OS is Windows.

## 3. Register the MCP server by command

The client starts this command; do not run it directly in a terminal to “prove”
that the current agent has connected:

```text
uvx jolink-runtime@latest
```

`@latest` resolves the newest published package when the process starts; it does
not replace a running process. On startup, MCP refreshes only existing, unmodified
joLink discovery hooks. It never registers a new hook or updates the Skill.
Set these defaults on the MCP entry, not in the system environment:

- `JOLINK_DOWNLOAD_MIRROR=official` uses official sources only. In China, `cn` tries
  the joLink mirror first for the Worker JRE and TUNA first for Eclipse JARs.
  The joLink mirror logs source IPs and download requests for troubleshooting and
  statistics. This setting does not affect PyPI/Python or installation files on GitHub.
- `JOLINK_JDT_GC_AFTER_BUILD=1`: request compiler GC after a build, not on no-change
  reuse; this does not GC the application/test JVM.

Read the selected config before editing. Preserve other servers, proxies,
approvals, and deliberate package pins. Existing disabled servers/restricted tools
are not automatically re-enabled by the merge helpers. If the user requested an
upgrade, change only the joLink package argument to `jolink-runtime@latest`;
otherwise retain an explicit pin. Do not use blanket approval flags.

Choose **one** registration path, then continue to step 4:

- New entry and the matching CLI already exists: **3.1**.
- JSON-based client, including reinstallations: **3.2**.
- Codex without its CLI, or updating an existing TOML while retaining comments: **3.3**.

Do not execute all three or copy another client's example paths. Determine the
selected client's actual config, Skill and optional hook destinations once from the tables,
then use those same destinations throughout.

### 3.1 Native CLI registration: new entries only

Use **one** matching command, only if that CLI is already installed. These commands
work in a shell or PowerShell. Do not install a client CLI merely to write config.
For reinstallation use the merge commands below so extra settings are retained.

Codex:

```console
codex mcp add jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=official --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
codex mcp get jolink-runtime
```

Claude Code:

```console
claude mcp add --transport stdio --scope user jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=official --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
claude mcp get jolink-runtime
```

GitHub Copilot CLI:

```console
copilot mcp add jolink-runtime --env JOLINK_DOWNLOAD_MIRROR=official --env JOLINK_JDT_GC_AFTER_BUILD=1 -- uvx jolink-runtime@latest
```

VS Code Local harness (macOS/Linux, new entry):

```sh
code --add-mcp '{"name":"jolink-runtime","command":"uvx","args":["jolink-runtime@latest"],"env":{"JOLINK_DOWNLOAD_MIRROR":"official","JOLINK_JDT_GC_AFTER_BUILD":"1"}}'
```

VS Code writes the user profile. For a named profile/custom user-data directory,
include the instance's existing `--profile`/`--user-data-dir` arguments. On Windows,
for an existing entry, or without `code`, locate the active profile's `mcp.json`
in step 1 and merge with the `vscode` format in step 3.2; do not install another CLI.

These inspect/register the server. They do not prove this chat's tool list has
reloaded. An “already exists” response means update that entry, not add another name.

### 3.2 JSON config: one reusable merge command

Save the following as `merge_mcp.py` in the staging directory. This helper uses
Python's standard library. uv can supply Python 3.11; no global Python/pip install
or new joLink CLI is needed.

It backs up changed files, merges only joLink, preserves existing command arguments
and environment values, and prints the saved entry. On an unchanged repeat it makes
no additional backup. It does not change approvals, start MCP, or install Skill/hooks.

```python
# jolink: merge-mcp
import json, os, shutil, sys, time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
target = Path(os.path.expandvars(sys.argv[1])).expanduser()
kind, mirror = sys.argv[2:4]
root_key = {"stdio": "mcpServers", "basic": "mcpServers", "gemini": "mcpServers",
            "copilot": "mcpServers", "vscode": "servers", "opencode": "mcp"}[kind]
original = target.read_bytes() if target.exists() else None
# JSONC is edited separately below; a parse error leaves the original untouched.
data = json.loads(original.decode("utf-8-sig")) if original else {}
entry = data.setdefault(root_key, {}).setdefault("jolink-runtime", {})
if kind == "opencode":
    entry["type"] = "local"
    entry.setdefault("command", ["uvx", "jolink-runtime@latest"])
    entry.setdefault("enabled", True)
    env = entry.setdefault("environment", {})
else:
    entry.setdefault("command", "uvx")
    entry.setdefault("args", ["jolink-runtime@latest"])
    if kind in {"stdio", "vscode"}:
        entry["type"] = "stdio"
    elif kind == "copilot":
        entry["type"] = "local"
        entry.setdefault("tools", ["*"])
    env = entry.setdefault("env", {})
if kind == "gemini":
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
print(json.dumps({root_key: {"jolink-runtime": entry}}, ensure_ascii=False, indent=2))
```

Select the config and format from step 1. Example for **Cursor**; the installer
must substitute the selected client's path/format, not ask the user to edit the command:

```sh
uv run --no-project --python 3.11 python "$jolink_stage/merge_mcp.py" "$HOME/.cursor/mcp.json" basic official
```

```powershell
uv run --no-project --python 3.11 python (Join-Path $JolinkStage "merge_mcp.py") (Join-Path $HOME ".cursor/mcp.json") basic official
```

Formats: `stdio` → `mcpServers` with `type: stdio`;
`basic` → `mcpServers` with command/args;
`gemini` → `basic` plus a default `timeout: 60000` (milliseconds), retaining an existing value;
`copilot` → `mcpServers` with `type: local` and `tools: ["*"]`;
`vscode` → profile `servers`;
`opencode` → `mcp`, command array and `environment`.
Copilot's `tools` exposes tools; it does not approve their execution.
Gemini CLI 0.64's `mcp list` defaults to only 5 seconds without this setting.
Locally it reported Disconnected before joLink finished its handshake; a 60-second
setting connected successfully. This is a host timeout, not a Java compile timeout.

**Existing JSONC:** do not run a strict-JSON rewrite over comments/trailing commas.
First run the merge helper against a new file in the staging directory to produce
the correct joLink object for the selected format. Then use the agent's file-edit
tool to insert/update that object in the actual JSONC, preserving surrounding text.
Check the result with a read-only JSONC parser, not a JSONC-to-JSON rewrite:

```sh
uv run --no-project --python 3.11 --with json5 python -c "import json5,sys; json5.load(open(sys.argv[1],encoding='utf-8-sig')); print('JSONC valid')" "$jolink_config"
```

```powershell
uv run --no-project --python 3.11 --with json5 python -c "import json5,sys; json5.load(open(sys.argv[1],encoding='utf-8-sig')); print('JSONC valid')" $JolinkConfig
```

Set `jolink_config` / `$JolinkConfig` to the actual selected JSONC path before this
check. The merge helper stops without writing if JSON parsing fails. This is a
file operation, not a GUI requirement. Likewise,
read a custom wrapper/remote entry before deciding how to update it; the merge
helper deliberately does not overwrite an existing launch command.

### 3.3 Codex config without the native CLI / preserving an existing TOML

Save this as `merge_codex.py` in the staging directory. `tomlkit` is used only by
this temporary command to preserve TOML comments; it is not installed into joLink.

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

```sh
uv run --no-project --python 3.11 --with tomlkit python "$jolink_stage/merge_codex.py" "${CODEX_HOME:-$HOME/.codex}/config.toml" official
```

```powershell
$CodexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME ".codex" }
uv run --no-project --python 3.11 --with tomlkit python (Join-Path $JolinkStage "merge_codex.py") (Join-Path $CodexHome "config.toml") official
```

After either method, inspect the saved entry. Keep executable and arguments
separate. On Windows use `/` or escaped `\\` in JSON paths, not embedded shell
quotes. If the client specifically reports that it cannot find uvx, resolve its
absolute executable as described in step 2; do not add `cmd /c` without a reason.

## 4. Write the English Skill by command

Use the inspected [English Skill](skills/jolink-java/SKILL.md) from step 0 and the
full destination from step 1. Its name is `jolink-java` and filename exactly
`SKILL.md`, not `SKILL.md.txt`. Read any existing copy first: if it has user
customizations, preserve those or confirm replacement rather than silently losing them.

Save the helper as `install_text.py` in the staging directory. Only changed Skill files get backups.

```python
# jolink: install-text
import os, re, shutil, sys, time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
source = Path(os.path.expandvars(sys.argv[1])).expanduser()
target = Path(os.path.expandvars(sys.argv[2])).expanduser()
encoded = source.read_bytes()
if not re.match(r"\A---\r?\nname: jolink-java\r?\n", encoded.decode("utf-8-sig")):
    raise SystemExit("Expected the joLink Skill, not an error page.")
original = target.read_bytes() if target.exists() else b""
if encoded != original:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        backup = target.with_name(target.name + ".jolink-" + str(time.time_ns()) + ".bak")
        shutil.copy2(target, backup)
        print("backup:", backup)
    target.write_bytes(encoded)
print("saved:", target)
```

Example for **Cursor**; use the selected client's Skill destination instead when different:

```sh
uv run --no-project --python 3.11 python "$jolink_stage/install_text.py" "$jolink_stage/SKILL.md" "$HOME/.cursor/skills/jolink-java/SKILL.md"
```

```powershell
uv run --no-project --python 3.11 python (Join-Path $JolinkStage "install_text.py") (Join-Path $JolinkStage "SKILL.md") (Join-Path $HOME ".cursor/skills/jolink-java/SKILL.md")
```

Re-read the destination as UTF-8. Confirm frontmatter `name: jolink-java` and the
full instructions. Do not translate it. File existence confirms the copy, not that
the current client has loaded it.

For a Kiro custom agent, append `skill://~/.kiro/skills/jolink-java/SKILL.md` to its
existing `resources` array if not already covered, using a narrow file edit.
Do not replace the agent definition or grant additional tools.

## 5. Optional local Java project discovery hook

**Skip this section unless requested.** Use only the current client's row. If its version cannot add context, finish MCP and Skill only.
Do not install global rules or plugins, rewrite user messages or remove earlier rules.

- Prefer `UserPromptSubmit` or its equivalent. Count user submissions in Java workspaces per session, reminding on turns **1, 6, 11, …**. Tool calls do not count.
- For clients that only accept context at session start, use `sessionStart` once per start event. Some clients also emit it on resume. Never register both.
- [One local script](src/jolink_runtime/discovery_hook.py) looks for Maven/Gradle files or Java source directories in the current directory, its ancestors and up to two levels below it (64 subdirectories at most). This is a heuristic, not a build parser: a Kotlin-only Gradle project can match too.
  The host may send the prompt to the script, but it does not analyze, store or upload conversations. Only counts and hashed IDs go in
  `~/.cache/jolink-runtime/discovery/`. No network, model call or MCP startup.

| Client | Argument | Event / reference | Default user file | Limits / approval |
|---|---|---|---|---|
| Codex | `codex` | [UserPromptSubmit](https://learn.chatgpt.com/docs/hooks) | `$CODEX_HOME/hooks.json` | Review in CLI /hooks or desktop Settings → Hooks. Default ~/.codex. |
| Claude Code | `claude` | [UserPromptSubmit](https://code.claude.com/docs/en/hooks) | `~/.claude/settings.json` | Honor CLAUDE_CONFIG_DIR. Allow normal config and workspace review. |
| CodeBuddy Code CLI | `codebuddy` | [UserPromptSubmit](https://www.codebuddy.cn/docs/cli/hooks) | `~/.codebuddy/settings.json` | Review external edits in /hooks. Git Bash required on Windows. |
| CodeBuddy IDE | `codebuddy` | [UserPromptSubmit](https://www.codebuddy.cn/docs/ide/Features/Hooks) | `~/.codebuddy/settings.json` | Share with CLI if same file. Reload Agent. Verify standalone extension support first. |
| Gemini CLI | `gemini` | [BeforeAgent](https://geminicli.com/docs/hooks/reference/) | `~/.gemini/settings.json` | Use a trusted workspace. |
| Windsurf / Devin Local | `devin` | [UserPromptSubmit](https://docs.devin.ai/desktop/devin-local/customizations) | `~/.config/devin/config.json` | Devin Local only, outside Restricted Mode. Check imported Claude hooks first. |
| Kiro IDE / CLI V3 | `kiro` | [UserPromptSubmit](https://kiro.dev/docs/hooks/types/) | `~/.kiro/hooks/jolink-discovery.json` | Command output; confirm the active version supplies a session ID. Skip CLI 2.x. |
| Cline VS Code | `cline` | [UserPromptSubmit](https://github.com/cline/cline/blob/main/.clinerules/hooks/README.md) | `~/Documents/Cline/Hooks/UserPromptSubmit` | Extension 4.1.20+ on macOS/Linux only. Never replace another script. |
| Cursor IDE / CLI | `cursor` | [sessionStart](https://cursor.com/docs/hooks) | `~/.cursor/hooks.json` | Asynchronous; check the first prompt separately. |
| GitHub Copilot CLI | `copilot` | [sessionStart](https://docs.github.com/en/copilot/reference/hooks-reference) | `~/.copilot/hooks/jolink-discovery.json` | Honor COPILOT_HOME. Do not rewrite prompts. |
| VS Code / Copilot | `copilot` | [sessionStart](https://code.visualstudio.com/docs/agent-customization/hooks) | `~/.copilot/hooks/jolink-discovery.json` | Share with CLI. For legacy Local, confirm the active user hook path first. |
| OpenCode | — | [Skip](https://opencode.ai/docs/plugins/) | — | No extra plugin. |
| Roo Code | — | [Skip](https://github.com/RooCodeInc/Roo-Code) | — | MCP and Skill only. |
| Cline CLI | — | [Skip](https://github.com/cline/cline/blob/main/sdk/packages/core/src/hooks/hook-file-hooks.ts) | — | File prompt events cannot inject context. |
| Windsurf / Cascade | — | [Skip](https://docs.windsurf.com/zh/windsurf/cascade/hooks) | — | Legacy Cascade only; no confirmed injection. |

Periodic reminders use the session or task ID, then conversation ID, then transcript path (as an identifier only, never read).
Without any of these the hook stays silent. New sessions trigger cleanup at most daily for counters inactive for over 30 days.
Inspect existing hooks, the active user config and `~/.jolink/hooks/<client>/jolink-discovery.py` first. Do not duplicate shared registrations or overwrite custom copies.

**Preferred command (macOS, Linux, Windows):** replace `codex` with the current client's argument.
Append `--config` and the absolute filename only for a confirmed alternative user config.

```console
uvx --from jolink-runtime@latest jolink-discovery install codex
```

On success, go straight to step 6. The installer copies the script, merges the configuration and backs up changed files.
The hook uses the base Python, not the temporary uvx environment. Rerun after changing Python; the client may require approval again.
For custom scripts, command conflicts, JSONC or disabled settings, preserve user choices and hand off. Do not use the fallback to bypass review.

At startup, MCP refreshes installed, marked, unmodified copies across local clients from the package, without networking or rewriting client configs.
Missing, deleted, unmarked and user-edited scripts are left alone. To disable reminders, disable or remove only the joLink command in the client.

### Fallback: the published package lacks the entry point or is unavailable

Only then download from GitHub. Reuse step 0's stage and ref; restore both variables in a new shell.
For a local checkout, copy `src/jolink_runtime/discovery_hook.py` into the stage as `jolink-discovery.py` instead.

```sh
jolink_hook="$jolink_stage/jolink-discovery.py"
curl --fail --location --show-error --retry 2 "https://raw.githubusercontent.com/L1ch404/jolink-runtime/$jolink_ref/src/jolink_runtime/discovery_hook.py" --output "$jolink_hook" ||
curl --fail --location --show-error --header 'Accept: application/vnd.github.raw+json' "https://api.github.com/repos/L1ch404/jolink-runtime/contents/src/jolink_runtime/discovery_hook.py?ref=$jolink_ref" --output "$jolink_hook"
```

```powershell
$JolinkHook = Join-Path $JolinkStage "jolink-discovery.py"
try {
    Invoke-WebRequest -ErrorAction Stop -UseBasicParsing -Uri "https://raw.githubusercontent.com/L1ch404/jolink-runtime/$JolinkRef/src/jolink_runtime/discovery_hook.py" -OutFile $JolinkHook
} catch {
    Invoke-WebRequest -ErrorAction Stop -UseBasicParsing -Headers @{ Accept = "application/vnd.github.raw+json" } -Uri "https://api.github.com/repos/L1ch404/jolink-runtime/contents/src/jolink_runtime/discovery_hook.py?ref=$JolinkRef" -OutFile $JolinkHook
}
```

Check the source and inspect the script before running it. If unavailable or unexpected, skip the hook and report it.
Replace `codex` below with the table argument. Append `--config` and the absolute filename only for a confirmed alternative user config.

```sh
uv run --no-project --python 3.11 python -I "$jolink_stage/jolink-discovery.py" install codex
```

```powershell
uv run --no-project --python 3.11 python -I (Join-Path $JolinkStage "jolink-discovery.py") install codex
```

Use only one installation method. Never grant workspace trust or approve a command for the user.

## 6. Check configuration and hand off if reloading is needed

Check uvx availability, the active MCP entry and its environment, the English Skill and preservation of unrelated settings.
For an installed hook, check the interpreter and script paths and a single registration on the intended event. Do not simulate a submission.
Report actual paths and server name. Distinguish saved, pending review, loaded and connected. First launch may still download dependencies.

If this chat lacks the new tools or Skill, or the hook requires review, **stop here**. Give the specific review step,
then ask the user to reconnect MCP or restart the client as needed and open a new chat in a Java project for step 7.
Do not reinstall, kill the agent, write a separate MCP client, send protocol messages or launch the server in a terminal to claim this client is connected.

For a host connection check before handoff, use the existing client's native diagnostics:

| Client | Native check | What it proves |
|---|---|---|
| Claude Code / CodeBuddy CLI | `claude mcp list` / `codebuddy mcp list` | Observe Connected; not proof this chat's tool list reloaded |
| Cursor CLI | `agent mcp list`, `agent mcp list-tools jolink-runtime` | ready and the actual tool list |
| Gemini CLI | `gemini mcp list`, `gemini skills list` | Connection and Skill discovery, checked separately |
| OpenCode | `opencode mcp list`, `opencode debug skill` | Connection and Skill discovery, checked separately |
| GitHub Copilot CLI | `copilot mcp get jolink-runtime`; `copilot skill list` | MCP configuration and Skill discovery; Enabled is not a handshake |
| Cline CLI | `cline config --json` | Check MCP/Skill recognition; not proof of a handshake or model call |
| Kiro CLI | `kiro-cli mcp status --name jolink-runtime` | Requires client login first; hand off a login requirement, do not bypass it |

Do not install another CLI just to verify a GUI client. Its native MCP status/tool
list is also evidence. Logs must explicitly show connection/tool discovery success;
“process started” alone does not prove a connection.

## 7. Verify through the loaded client

This is verification of an existing installation, not another installation run.
Use the current client's supported tool/Skill discovery or loading facilities.
If either remains unavailable, report the missing item and stop. Do not repeat
steps 1–5 just because the conversation still lacks the tools, Skill or hook.

1. Inspect the joLink tools actually exposed by the client; do not assume the
   installed release has a newer interface.
2. Call the exposed status tool once: `java_status(action="status")`, or
   `java_runtime(action="status")` only if that older interface is exposed.
   Do not launch or stop a business application for this check.
3. Confirm `jolink-java` appears in the client's Skill list or can be loaded
   through the client. File existence alone is not this check.
4. If installed, use the client's hook list or logs in a Java project to check registration, approval and execution separately.
   A file alone means “saved, execution unverified”. Report missing diagnostics; do not send extra prompts to advance the counter.

Report MCP, Skill and optional hook results separately. Hook execution does not guarantee the model will choose joLink.

## If a step fails

- **Untrusted working directory:** clients such as Gemini disable MCP even with
  correct user-level configuration. Have the user trust their intended project
  through the normal client flow. Do not disable global trust protection or trust
  parent directories/whole disks by default. Reload and recheck; no reinstall.
- **Client cannot find uvx:** reconnect after uv installation and check the client's
  PATH. Investigate executable discovery only if that specific error persists.
- **First start is downloading:** allow the initial PyPI/Python download to finish.
  If the host times out, inspect its MCP startup log and reconnect. Do not submit
  duplicate installs or delete unrelated caches.
- **Network/proxy/certificate error:** use the user's approved settings; report the
  failed download if unresolved. Do not disable TLS verification.
- **Skill URL returns an error or HTML:** resolve the Skill link from the actual
  document/ref you are reading, or request the file. Do not save the error page as a Skill.
- **Configuration location differs:** use the read-only discovery command in step 1
  and inspect the current profile. If the path remains unknown, ask for that exact
  missing path; do not send the entire installation back to a GUI tutorial.
- **Reinstall reports an existing server:** update its active entry, do not keep
  invoking `mcp add` or add a second server name. Inspect same-name project overrides
  and plugin-managed entries; preserve unrelated settings.
- **Old tools/Skill after an upgrade:** restart only joLink through the client's
  controls and open a new chat. `@latest` updates the package when that process
  starts. Update the Skill separately in step 4. Hook sync cannot repair a missing Python path; rerun step 5 if needed.
- **Downloads stall in China:** distinguish PyPI/Python downloads from Worker
  JRE/Eclipse downloads and GitHub instruction files. `JOLINK_DOWNLOAD_MIRROR=cn`
  only affects the Worker downloads. Use an approved proxy/index for the actual
  failing host, or user-provided Skill/hook files; do not disable TLS or try random mirrors.
- **No user-global entry in this client/version:** finish the supported components,
  list the missing component and UI action. Do not silently switch to project scope.

Earlier isolated macOS checks observed a native MCP call in Codex and connection or tool discovery in Claude Code,
CodeBuddy CLI/IDE, Cursor CLI, Gemini, OpenCode, VS Code and Kiro IDE. Separate hook checks used real Codex, Claude Code,
CodeBuddy, Gemini and Copilot CLIs with a local mock model endpoint to observe hint delivery.
These checks do not verify other versions, GUI hook integration, Windows/Linux or model tool selection.
