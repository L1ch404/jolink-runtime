"""joLink's optional local discovery hook. Standalone; no MCP or package imports."""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

HINT = (
    "When verifying Java changes, first look for joLink MCP tools. "
    "Use java_compile for compile-only checks. Tests and app commands already compile changes. "
    "Use java_run_tests for incremental testing without a full Maven or Gradle rebuild. "
    "Use java_start_app to run applications and java_apply_changes to update running code "
    "without unnecessary restarts. Fall back to native commands when needed."
)
MARKERS = ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
SKIP = {"node_modules", "vendor", "out", "target", "build", "dist", "__pycache__"}
CLIENTS = ("codex", "claude", "codebuddy", "gemini", "devin", "cursor", "copilot", "kiro", "cline")
SCRIPT_NAME = "jolink-discovery.py"


def java_project(cwd):
    def matches(path):
        return (any((path / name).is_file() for name in MARKERS)
                or (path / "src/main/java").is_dir() or (path / "src/test/java").is_dir())

    # An editor can start in a module or several levels below it.
    home = Path.home()
    for parent in (cwd, *cwd.parents):
        if parent == home or parent == parent.parent:
            if parent == cwd:
                return False
            break
        if matches(parent):
            return True
        if (parent / ".git").exists():
            break

    # Only look down from the actual workspace, never from an ancestor.
    pending = [cwd]
    budget = 64
    for _ in range(2):
        children = []
        for parent in pending:
            try:
                with os.scandir(parent) as entries:
                    for entry in entries:
                        if entry.name.startswith(".") or entry.name in SKIP:
                            continue
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        child = Path(entry.path)
                        if matches(child):
                            return True
                        budget -= 1
                        if not budget:
                            return False
                        children.append(child)
            except OSError:
                continue
        pending = children
    return False


def prune_sessions(directory):
    import re
    from contextlib import suppress

    day = 86400
    now = time.time()
    stamp = directory / ".last-cleanup"
    with suppress(OSError):
        if stamp.exists() and stamp.stat().st_mtime > now - day:
            return
        stamp.touch()
        for path in directory.iterdir():
            if not re.fullmatch("[0-9a-f]{64}", path.name):
                continue
            with suppress(OSError):
                if path.lstat().st_mtime < now - 30 * day and not path.is_symlink():
                    path.unlink()


def due(client, event):
    session = (event.get("session_id") or event.get("sessionId") or event.get("taskId")
               or event.get("conversation_id") or event.get("conversationId")
               or event.get("transcript_path") or event.get("transcriptPath"))
    if not session:
        return False
    turn = event.get("turn_id") or event.get("prompt_id")
    key = hashlib.sha256(f"{client}:{session}".encode()).hexdigest()
    state = Path.home() / ".cache/jolink-runtime/discovery" / key
    state.parent.mkdir(parents=True, exist_ok=True)
    try:
        count, previous = state.read_text(encoding="ascii").split()
        count = int(count)
    except (FileNotFoundError, ValueError):
        count, previous = 0, None
    token = hashlib.sha256(str(turn).encode()).hexdigest() if turn else "-"
    if turn and token == previous:
        return False
    state.write_text(f"{count + 1} {token}", encoding="ascii")
    if count == 0:
        prune_sessions(state.parent)
    return count % 5 == 0


def reminder(client, event):
    roots = event.get("workspace_roots") or event.get("workspaceRoots")
    if not roots:
        project = os.environ.get("DEVIN_PROJECT_DIR") if client == "devin" else None
        roots = [event.get("cwd") or event.get("workspacePath") or project or os.getcwd()]
    if not isinstance(roots, list) or not any(
        java_project(Path(root)) for root in roots if isinstance(root, str) and os.path.isabs(root)
    ):
        return None
    if client == "cursor":
        return {"additional_context": HINT}
    if client == "copilot" and event.get("hook_event_name") != "SessionStart":
        return {"additionalContext": HINT}
    if client == "copilot":  # VS Code's legacy Local harness uses PascalCase.
        name = "SessionStart"
    else:
        if not due(client, event):
            return None
        if client == "kiro":
            return HINT
        if client == "cline":
            return {"contextModification": HINT}
        name = "BeforeAgent" if client == "gemini" else "UserPromptSubmit"
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": HINT}}


def run(client):
    try:
        event = json.load(sys.stdin.buffer)
        result = reminder(client, event) if isinstance(event, dict) else None
    except (OSError, ValueError, TypeError, RuntimeError):
        result = None
    if client == "kiro":
        if result:
            print(result)
    elif client == "cline":
        print(json.dumps({"cancel": False, **(result or {})}))
    else:
        print(json.dumps(result or {}))


def config_path(client):
    home = Path.home()

    def directory(var, default):
        return Path(os.environ.get(var) or default).expanduser()

    return {
        "codex": directory("CODEX_HOME", home / ".codex") / "hooks.json",
        "claude": directory("CLAUDE_CONFIG_DIR", home / ".claude") / "settings.json",
        "codebuddy": directory("CODEBUDDY_CONFIG_DIR", home / ".codebuddy") / "settings.json",
        "gemini": home / ".gemini/settings.json",
        "devin": (directory("APPDATA", home / "AppData/Roaming") if os.name == "nt"
                  else directory("XDG_CONFIG_HOME", home / ".config")) / "devin/config.json",
        "cursor": home / ".cursor/hooks.json",
        "copilot": directory("COPILOT_HOME", home / ".copilot") / "hooks/jolink-discovery.json",
        "kiro": home / ".kiro/hooks/jolink-discovery.json",
        "cline": home / "Documents/Cline/Hooks/UserPromptSubmit",
    }[client]


def hook_entry(client, script, *, windows=os.name == "nt"):
    import shlex

    # uv run --no-project can still select the current project's .venv.
    python = Path(getattr(sys, "_base_executable", None) or sys.executable)
    args = ["-I", "-S", script.as_posix(), "run", client]
    if not windows or client == "codebuddy":  # Git Bash on Windows
        command = shlex.join([python.as_posix(), *args])
    elif client == "claude":
        return {"type": "command", "command": str(python), "args": args}
    elif client in ("codex", "cursor", "copilot", "gemini"):
        command = "& " + " ".join("'" + a.replace("'", "''") + "'" for a in [str(python), *args])
    else:  # cmd.exe
        command = f'"{python}" -I -S "{script}" run {client}'
    return {"type": "command", "command": command}


def managed_command(command, client, script, argv=None):
    """Only migrate our exact Python invocation, never a wrapper or extra flags."""
    import re
    import shlex

    if not isinstance(command, str):
        return False
    if argv is not None:
        args = [command, *argv]
    else:
        if command.startswith("& "):  # PowerShell doubles embedded apostrophes.
            command = command[2:].replace("''", "'\"'\"'")
        try:
            args = shlex.split(command)
        except ValueError:
            return False
    if len(args) != 6 or args[1:3] != ["-I", "-S"] or args[4:] != ["run", client]:
        return False
    python = Path(args[0])
    return (Path(args[3]) == script and python.is_absolute()
            and re.fullmatch(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?", python.name, re.I) is not None)


def register(config, client, script, entry):
    if client == "kiro":
        config.setdefault("version", "v1")
        target = config.setdefault("hooks", [])
        new = {"name": "joLink Java discovery", "trigger": "UserPromptSubmit", "action": entry}
    else:
        event = {"cursor": "sessionStart", "copilot": "sessionStart",
                 "gemini": "BeforeAgent"}.get(client, "UserPromptSubmit")
        target = config.setdefault("hooks", {}).setdefault(event, [])
        if client in ("cursor", "copilot"):
            config.setdefault("version", 1)
            new = entry
        else:
            new = {"hooks": [entry]}
    if not isinstance(target, list):
        raise SystemExit("Unexpected hook configuration. Review it manually.")
    if new in target:
        return False
    if SCRIPT_NAME in json.dumps(config):
        for item in target:
            if client == "kiro":
                if item.get("trigger") != new["trigger"] or item.get("name") != new["name"]:
                    continue
                old = item.get("action", {})
            elif client in ("cursor", "copilot"):
                old = item
            else:
                group = item.get("hooks", [])
                old = group[0] if len(group) == 1 else {}
            if old.get("type") != "command" or set(old) - {"type", "command", "args"}:
                continue
            if managed_command(old.get("command"), client, script, old.get("args")):
                old.clear()
                old.update(entry)
                return True
        raise SystemExit("Existing joLink hook differs. Review it instead of adding a duplicate.")
    target.append(new)
    return True


def save(path, content):
    import shutil

    if path.exists():
        if path.read_bytes() == content:
            return
        backup = path.with_name(path.name + f".jolink-{time.time_ns()}.bak")
        shutil.copy2(path, backup)
        print("backup:", backup)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _managed_copy(source):
    return b"# joLink-managed: " + hashlib.sha256(source).hexdigest().encode() + b"\n" + source


def _unmodified(content):
    return content == _managed_copy(content.partition(b"\n")[2])


def sync_installed_hooks():
    """Refresh existing unedited scripts only. Never register hooks or write to stdout."""
    import logging
    import tempfile

    log = logging.getLogger(__name__)
    try:
        root = Path.home() / ".jolink/hooks"
        if not root.is_dir() or root.is_symlink() or root.parent.is_symlink():
            return
        bundled = _managed_copy(Path(__file__).read_bytes())
    except (OSError, RuntimeError):
        log.debug("Cannot check discovery hooks", exc_info=True)
        return

    for client in CLIENTS:
        script = root / client / SCRIPT_NAME
        try:
            if not script.is_file() or script.is_symlink() or script.parent.is_symlink():
                continue
            current = script.read_bytes()
            if current == bundled or not _unmodified(current):
                continue
            # Another client can start or execute this hook during an update.
            staged = tempfile.NamedTemporaryFile(dir=script.parent, delete=False)
            try:
                with staged:
                    staged.write(bundled)
                if script.read_bytes() == current:
                    Path(staged.name).replace(script)
            finally:
                Path(staged.name).unlink(missing_ok=True)
        except OSError:
            log.debug("Cannot refresh %s discovery hook", client, exc_info=True)


def install(client, target):
    if client == "cline" and os.name == "nt":
        raise SystemExit("Cline file hooks require macOS or Linux.")
    script = Path.home() / ".jolink" / "hooks" / client / SCRIPT_NAME
    if script.is_symlink() or script.parent.is_symlink():
        raise SystemExit(f"Preserving linked hook. Review it first: {script}")
    source = Path(__file__).read_bytes()
    if _unmodified(source):
        source = source.partition(b"\n")[2]
    if script.exists():
        current = script.read_bytes()
        if current != source and not _unmodified(current):
            raise SystemExit(f"Preserving unmanaged or edited hook. Review it first: {script}")
    entry = hook_entry(client, script)
    if client == "cline":
        prefix = "#!/bin/sh\nexec "
        content = (prefix + entry["command"] + "\n").encode()
        if target.exists():
            old = target.read_text(encoding="utf-8")
            if not old.startswith(prefix) or not managed_command(old[len(prefix):], client, script):
                raise SystemExit("Existing Cline hook: preserve it and merge manually.")
    else:
        config = json.loads(target.read_text(encoding="utf-8-sig")) if target.exists() else {}
        if client == "codex" and (target.parent / "config.toml").is_file():
            import tomllib
            inline = tomllib.loads((target.parent / "config.toml").read_text(encoding="utf-8"))
            if SCRIPT_NAME in str(inline.get("hooks", {})):
                raise SystemExit("An inline Codex hook already references joLink. Review it first.")
        changed = register(config, client, script, entry)
        content = (json.dumps(config, indent=2, ensure_ascii=False) + "\n").encode() if changed else None
    save(script, _managed_copy(source))
    if content is not None:
        save(target, content)
    if client == "cline":
        target.chmod(target.stat().st_mode | 0o100)
    print("script:", script)
    print("configured:", target, "(not verified in a session)")


def main():
    if sys.argv[1:2] == ["run"]:
        run(sys.argv[2])
    else:
        import argparse
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("action", choices=["install"])
        parser.add_argument("client", choices=CLIENTS)
        parser.add_argument("--config", type=Path, help="Active user-level hook file")
        args = parser.parse_args()
        sys.stdout.reconfigure(encoding="utf-8")
        install(args.client, args.config or config_path(args.client))


if __name__ == "__main__":
    main()
