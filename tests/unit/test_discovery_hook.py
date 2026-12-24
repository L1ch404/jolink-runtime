"""Exercise the standalone hook with isolated user configs and actual subprocesses."""

import json
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import time
import venv
from pathlib import Path

import pytest
from test_distribution_docs import HOOK, HOOK_NAME

from jolink_runtime import discovery_hook


@pytest.fixture
def home(tmp_path, monkeypatch):
    directory = tmp_path / "joLink user's 目录"
    directory.mkdir()
    monkeypatch.chdir(directory)
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(directory))
    for var in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "CODEBUDDY_CONFIG_DIR",
                "COPILOT_HOME", "XDG_CONFIG_HOME", "APPDATA", "DEVIN_PROJECT_DIR"):
        monkeypatch.delenv(var, raising=False)
    return directory


def install(client, *args, check=True):
    return subprocess.run(
        [sys.executable, "-I", str(HOOK), "install", client, *args],
        capture_output=True, check=check, timeout=10,
    )


def invoke(command, payload):
    result = subprocess.run(
        command, shell=isinstance(command, str), input=json.dumps(payload).encode(),
        capture_output=True, check=True, timeout=10,
    )
    assert not result.stderr
    return result.stdout.decode().strip()


def run(client, **payload):
    return invoke([sys.executable, "-I", "-S", str(HOOK), "run", client], payload)


def host_command(client, entry, windows=os.name == "nt"):
    command = entry["command"]
    if "args" in entry:
        return [command, *entry["args"]]
    if windows and client in ("codex", "copilot", "cursor", "gemini"):
        return [shutil.which("pwsh") or "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
    if windows and client == "codebuddy":
        return ["bash", "-c", command]
    return command


@pytest.mark.parametrize("client,config,event", [
    ("codex", ".codex/hooks.json", "UserPromptSubmit"),
    ("claude", ".claude/settings.json", "UserPromptSubmit"),
    ("codebuddy", ".codebuddy/settings.json", "UserPromptSubmit"),
    ("devin", "AppData/Roaming/devin/config.json" if os.name == "nt" else ".config/devin/config.json", "UserPromptSubmit"),
    ("gemini", ".gemini/settings.json", "BeforeAgent"),
    ("kiro", ".kiro/hooks/jolink-discovery.json", "UserPromptSubmit"),
    ("cursor", ".cursor/hooks.json", "sessionStart"),
    ("copilot", ".copilot/hooks/jolink-discovery.json", "sessionStart"),
])
def test_installed_command_and_context_per_host(home, client, config, event):
    project = home / "java"
    project.mkdir()
    (project / "pom.xml").touch()
    install(client)
    target = home / config
    first = target.read_bytes()
    install(client)
    assert target.read_bytes() == first and not list(home.rglob("*.bak"))
    hooks = json.loads(first)["hooks"]
    if client == "kiro":
        item, = hooks
        assert item["trigger"] == event
        item = item["action"]
    else:
        assert set(hooks) == {event}
        item, = hooks[event]
        if "hooks" in item:
            item, = item["hooks"]
    command = host_command(client, item)
    script = home / ".jolink/hooks" / client / HOOK_NAME
    assert script.read_bytes().endswith(HOOK.read_bytes())
    payload = {"session_id": "session", "cwd": str(project)}
    if client == "cursor":
        payload = {"workspace_roots": [str(home), str(project)]}
    response = invoke(command, payload)
    if client == "kiro":
        hint = response
    elif client == "cursor":
        hint = json.loads(response)["additional_context"]
    elif client == "copilot":
        hint = json.loads(response)["additionalContext"]
    else:
        output = json.loads(response)["hookSpecificOutput"]
        assert output["hookEventName"] == event
        hint = output["additionalContext"]
    assert hint == discovery_hook.HINT
    assert all(tool in hint for tool in ("java_run_tests", "java_start_app", "java_apply_changes"))
    assert "jolink-java" not in hint
    second = invoke(command, payload)
    if event == "sessionStart":
        assert second == response and not (home / ".cache/jolink-runtime/discovery").exists()
    else:
        assert second == ("" if client == "kiro" else "{}")


def test_count_submissions_across_processes_not_replays_or_other_sessions(home):
    project = home / "repo"
    (project / "server/core/src/main/java").mkdir(parents=True)
    payload = dict(session_id="private-id", prompt="private-prompt", cwd=str(project))
    seen = []
    for turn in range(1, 12):
        payload["turn_id"] = f"private-turn-{turn}"
        if json.loads(run("codex", **payload)):
            seen.append(turn)
        if turn == 3:
            assert run("codex", **payload) == "{}"
            assert json.loads(run("codex", session_id="another", cwd=str(project)))
            assert json.loads(run("claude", **payload))
    assert seen == [1, 6, 11]
    states = [f for f in (home / ".cache/jolink-runtime/discovery").iterdir() if not f.name.startswith(".")]
    assert len(states) == 3
    assert all("private" not in f.name + f.read_text() for f in states)


def test_ignore_non_java_and_nested_repo_even_under_maven_parent(home):
    project = home / "repo"
    nested = project / "nested"
    (nested / ".git").mkdir(parents=True)
    (project / "pom.xml").touch()
    for ignored in ("target", "build", "node_modules", ".cache"):
        (nested / ignored).mkdir()
        (nested / ignored / "pom.xml").touch()
    assert run("codex", cwd=str(nested), session_id="id") == "{}"
    assert run("codex", cwd=str(home), session_id="id") == "{}"
    assert not (home / ".cache/jolink-runtime").exists()
    child = project / "module/src"
    child.mkdir(parents=True)
    assert json.loads(run("codex", cwd=str(child), session_id="id"))


def test_legacy_copilot_and_devin_project_directory(home, monkeypatch):
    repo = home / "project"
    repo.mkdir()
    (repo / "settings.gradle.kts").touch()
    response = run("copilot", hook_event_name="SessionStart", cwd=str(repo))
    assert json.loads(response)["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    monkeypatch.setenv("DEVIN_PROJECT_DIR", str(repo))
    event = dict(session_id="one", prompt_id="id")
    assert json.loads(run("devin", **event))
    assert run("devin", **event) == "{}"


@pytest.mark.skipif(os.name == "nt", reason="Cline file hooks require a POSIX shell")
def test_cline_uses_workspace_and_does_not_replace_a_custom_hook(home):
    root = home / "real workspace"
    root.mkdir()
    (root / "build.gradle").touch()
    install("cline")
    command = [str(home / "Documents/Cline/Hooks/UserPromptSubmit")]
    payload = {"workspaceRoots": [str(root)], "taskId": "task"}
    response = json.loads(invoke(command, payload))
    assert response["cancel"] is False and "joLink" in response["contextModification"]
    assert json.loads(invoke(command, payload)) == {"cancel": False}
    script = Path(command[0])
    script.write_text("custom")
    assert install("cline", check=False).returncode != 0
    assert script.read_text() == "custom"


def test_merge_keeps_existing_commands_and_respects_config_override(home, monkeypatch):
    active = home / "active"
    active.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(active))
    target = active / "settings.json"
    old = {"hooks": [{"type": "command", "command": "my-hook"}]}
    contents = json.dumps({"hooks": {"UserPromptSubmit": [old]}, "theme": "dark"}).encode()
    target.write_bytes(contents)
    install("claude")
    install("claude")
    saved = json.loads(target.read_bytes())
    assert saved["theme"] == "dark"
    before, after = saved["hooks"]["UserPromptSubmit"]
    assert before == old and HOOK_NAME in after["hooks"][0]["command"]
    backup, = active.glob("*.bak")
    assert backup.read_bytes() == contents
    assert not (home / ".claude").exists()


@pytest.mark.parametrize("content", [
    b'{// comment\n"hooks":{}}',
    b'{"hooks":{"UserPromptSubmit":[{"hooks":[{"command":"custom jolink-discovery.py"}]}]}}',
])
def test_do_not_overwrite_custom_hook_or_jsonc(home, content):
    target = home / "user.json"
    target.write_bytes(content)
    assert install("codex", "--config", str(target), check=False).returncode != 0
    assert target.read_bytes() == content and not (home / ".jolink").exists()


def test_invalid_input_or_unwritable_state_never_blocks_a_prompt(home):
    root = home / "project"
    root.mkdir()
    (root / "build.gradle.kts").touch()
    assert run("claude", cwd=str(root)) == "{}"
    assert run("cursor", workspace_roots=str(root)) == "{}"
    (home / ".cache").write_text("not a directory")
    assert run("claude", session_id="test", cwd=str(root)) == "{}"
    assert json.loads(run("cline", workspaceRoots=[str(root)], taskId="t")) == {"cancel": False}


def test_sync_no_install_no_rewrite_and_no_restore_after_removal(home, capsys):
    discovery_hook.sync_installed_hooks()
    assert not (home / ".jolink").exists()
    install("codex")
    script = home / ".jolink/hooks/codex" / HOOK_NAME
    os.utime(script, (1000000000, 1000000000))
    original = script.stat().st_mtime_ns
    discovery_hook.sync_installed_hooks()
    assert script.stat().st_mtime_ns == original
    script.unlink()
    discovery_hook.sync_installed_hooks()
    assert not script.exists() and not capsys.readouterr().out


@pytest.mark.parametrize("change", ["edit", "no-marker", "broken-marker"])
def test_custom_hook_survives_sync_and_reinstall(home, change):
    install("codex")
    script = home / ".jolink/hooks/codex" / HOOK_NAME
    data = script.read_bytes()
    if change == "no-marker":
        custom = b"# custom script\n"
    elif change == "broken-marker":
        custom = b"# joLink-managed: not-a-digest\n" + data
    else:
        custom = data + b"# my local change\n"
    script.write_bytes(custom)
    discovery_hook.sync_installed_hooks()
    assert script.read_bytes() == custom
    assert install("codex", check=False).returncode != 0
    assert script.read_bytes() == custom


def test_sync_failure_is_local_and_next_start_recovers(home, monkeypatch, capsys):
    root = home / ".jolink/hooks"
    scripts = [root / client / HOOK_NAME for client in ("codex", "claude")]
    old = discovery_hook._managed_copy(b"# previous release\n")
    for script in scripts:
        script.parent.mkdir(parents=True)
        script.write_bytes(old)
    replace = Path.replace

    def busy(path, target):
        if target == scripts[0]:
            raise PermissionError(target)
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", busy)
        discovery_hook.sync_installed_hooks()
    assert scripts[0].read_bytes() == old
    assert list(scripts[0].parent.iterdir()) == [scripts[0]]
    assert scripts[1].read_bytes().endswith(HOOK.read_bytes())
    discovery_hook.sync_installed_hooks()
    assert scripts[0].read_bytes() == scripts[1].read_bytes()
    assert not capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="symlink privileges vary on Windows")
def test_sync_skips_user_symlinks(home):
    outside = home / "external"
    outside.mkdir()
    script = outside / HOOK_NAME
    old = discovery_hook._managed_copy(b"# previous release\n")
    script.write_bytes(old)
    root = home / ".jolink/hooks"
    (root / "codex").mkdir(parents=True)
    (root / "codex" / HOOK_NAME).symlink_to(script)
    (root / "claude").symlink_to(outside, target_is_directory=True)
    discovery_hook.sync_installed_hooks()
    assert script.read_bytes() == old and (root / "codex" / HOOK_NAME).is_symlink()


@pytest.mark.parametrize("client", ["codex", "claude", "cursor", "copilot", "kiro", "cline"])
def test_reinstall_updates_only_our_old_python_path(home, client):
    if client == "cline" and os.name == "nt":
        pytest.skip("Cline file hooks are POSIX only")
    target = home / "custom location"
    script = home / ".jolink/hooks" / client / HOOK_NAME
    old = (home / ".venv" / "bin" / "python3").as_posix()
    args = [old, "-I", "-S", script.as_posix(), "run", client]
    command = shlex.join(args)
    if client == "copilot":
        command = "& " + " ".join("'" + a.replace("'", "''") + "'" for a in args)
    elif client == "cursor":
        command = f'"{old}" -I -S "{script.as_posix()}" run cursor'
    entry = {"type": "command", "command": command}
    if client == "cline":
        original = "#!/bin/sh\nexec " + command + "\n"
    elif client == "kiro":
        original = json.dumps({"version": "v1", "hooks": [
            {"name": "joLink Java discovery", "trigger": "UserPromptSubmit", "action": entry}]})
    elif client in ("cursor", "copilot"):
        original = json.dumps({"version": 1, "hooks": {"sessionStart": [entry]}})
    else:
        original = json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [entry]}]}})
    target.write_bytes(original.encode())
    install(client, "--config", str(target))
    updated = target.read_text(encoding="utf-8")
    assert ".venv" not in updated and updated.count(HOOK_NAME) == 1
    install(client, "--config", str(target))
    assert target.read_text(encoding="utf-8") == updated
    backup, = home.glob("*.bak")
    assert backup.read_bytes() == original.encode()


@pytest.mark.parametrize("edit", ["wrapper", "argument", "another-script", "disabled"])
def test_reinstall_never_claims_a_custom_command(home, edit):
    install("claude")
    target = home / ".claude/settings.json"
    config = json.loads(target.read_bytes())
    entry = config["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    if edit == "wrapper":
        entry["command"] = "/opt/user-wrapper " + entry["command"]
    elif edit == "argument":
        if "args" in entry:
            entry["args"].append("--custom")
        else:
            entry["command"] += " --custom"
    elif edit == "another-script":
        if "args" in entry:
            entry["args"][2] = "/custom/jolink-discovery.py"
        else:
            entry["command"] = entry["command"].replace(".jolink", "custom")
    else:
        entry["disabled"] = True
    original = json.dumps(config).encode()
    target.write_bytes(original)
    assert install("claude", check=False).returncode != 0
    assert target.read_bytes() == original and not list(home.rglob("*.bak"))


@pytest.mark.parametrize("key", ["conversation_id", "conversationId", "transcript_path", "transcriptPath"])
def test_session_aliases_are_private_and_do_not_override_primary_id(home, key):
    repo = home / "example"
    (repo / "src/test/java").mkdir(parents=True)
    event = {"cwd": str(repo), key: "private-session-A"}
    assert run("kiro", **event)
    assert not run("kiro", **event)
    assert run("kiro", session_id="stable", **event)
    event[key] = "private-session-B"
    assert not run("kiro", session_id="stable", **event)
    assert run("kiro", **event)
    states = home / ".cache/jolink-runtime/discovery"
    assert all("private" not in f.name + f.read_text() for f in states.iterdir())


def test_pruning_only_expires_owned_counters_once_per_day_on_new_sessions(home):
    repo = home / "example"
    repo.mkdir()
    (repo / "pom.xml").touch()
    cache = home / ".cache/jolink-runtime/discovery"

    def submit(session):
        return json.loads(run("codex", session_id=session, cwd=str(repo)))

    def age(path, days):
        then = time.time() - days * 86400
        os.utime(path, (then, then))

    assert submit("first")
    stamp = cache / ".last-cleanup"
    stale, recent, unrelated = cache / ("a" * 64), cache / ("b" * 64), cache / "notes"
    for item, days in ((stale, 31), (recent, 29), (unrelated, 31)):
        item.write_text("1 -")
        age(item, days)
    assert submit("second") and stale.exists()
    age(stamp, 2)
    assert not submit("first") and stale.exists()
    assert submit("third")
    assert not stale.exists() and recent.exists() and unrelated.exists()


def test_hook_survives_removal_of_installing_virtualenv(home):
    env = home / "temporary project" / ".venv"
    venv.EnvBuilder(with_pip=False).create(env)
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run([str(python), "-I", str(HOOK), "install", "codex"], check=True)
    entry = json.loads((home / ".codex/hooks.json").read_bytes())["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    shutil.rmtree(env)
    project = home / "other project"
    project.mkdir()
    (project / "pom.xml").touch()
    assert "java_run_tests" in invoke(host_command("codex", entry), {"cwd": str(project), "session_id": "next"})


@pytest.mark.parametrize("client", ["codex", "cursor", "copilot", "gemini", "claude", "codebuddy"])
def test_windows_invocation_with_quoted_paths(home, client):
    if client in ("codex", "cursor", "copilot", "gemini") and os.name != "nt" and not shutil.which("pwsh"):
        pytest.skip("requires PowerShell")
    script = home / "folder & $test" / HOOK_NAME
    script.parent.mkdir()
    shutil.copy2(HOOK, script)
    repo = home / "java"
    repo.mkdir()
    (repo / "build.gradle").touch()
    entry = runpy.run_path(str(HOOK))["hook_entry"](client, script, windows=True)
    output = invoke(host_command(client, entry, windows=True), {"cwd": str(repo), "session_id": "windows"})
    assert "java_run_tests" in output
