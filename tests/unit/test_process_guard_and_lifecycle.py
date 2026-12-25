"""Unit tests for owner-death guards, parent watcher, auto JDWP port, and session cleanup."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from jolink_runtime.adapters.java.jdwp_adapter import JavaRuntime
from jolink_runtime.launch.process_guard import ProcessDeathGuard, arm_managed_process_guard
from jolink_runtime.launch.process_tree import ProcessTreeHandle
from jolink_runtime.server.requests import Request
from jolink_runtime.launch.project_config import ProjectSettings
from jolink_runtime.transport import stdio as stdio_module


def test_auto_jdwp_port_avoids_ready_port_and_respects_explicit_override(tmp_path: Path) -> None:
    project = tmp_path / "app"
    project.mkdir()
    (project / "pom.xml").touch()
    settings = ProjectSettings()

    # Omitted jdwp_port allocates a free local port distinct from ready_port (even 5005).
    _, cmd1 = Request(
        "java_start_app",
        {"project_path": str(project), "main_class": "example.App", "ready_port": 5005},
    ).prepare(settings, None)
    assert isinstance(cmd1["jdwp_port"], int)
    assert cmd1["jdwp_port"] >= 1024
    assert cmd1["jdwp_port"] != 5005

    # Explicit jdwp_port is respected.
    _, cmd2 = Request(
        "java_start_app",
        {
            "project_path": str(project),
            "main_class": "example.App",
            "ready_port": 8080,
            "launch_options": {"jdwp_port": 5123},
        },
    ).prepare(settings, None)
    assert cmd2["jdwp_port"] == 5123

    # Explicit conflict with ready_port is still rejected.
    conflict = Request(
        "java_start_app",
        {
            "project_path": str(project),
            "main_class": "example.App",
            "ready_port": 5123,
            "launch_options": {"jdwp_port": 5123},
        },
    ).prepare(settings, None)
    assert conflict["ok"] is False
    assert conflict["issues"][0]["field"] == "ready_port"


def test_parent_has_exited_handles_dead_pid_and_access_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert stdio_module._parent_has_exited(0, None) is False
    assert stdio_module._parent_has_exited(1, None) is False

    if os.name != "nt":
        monkeypatch.setattr(stdio_module.os, "getppid", lambda: 1)
        assert stdio_module._parent_has_exited(99999, 123.0) is True
        monkeypatch.setattr(stdio_module.os, "getppid", lambda: 99999)

    class _NoProc:
        def __init__(self, _pid: int) -> None:
            raise psutil.NoSuchProcess(_pid)

    monkeypatch.setattr(stdio_module.psutil, "Process", _NoProc)
    assert stdio_module._parent_has_exited(99999, 123.0) is True

    class _DeniedProc:
        def __init__(self, _pid: int) -> None:
            raise psutil.AccessDenied(_pid)

    monkeypatch.setattr(stdio_module.psutil, "Process", _DeniedProc)
    assert stdio_module._parent_has_exited(99999, 123.0) is False

    class _RecycledProc:
        def __init__(self, _pid: int) -> None:
            pass

        def status(self) -> str:
            return psutil.STATUS_RUNNING

        def create_time(self) -> float:
            return 999.0

    monkeypatch.setattr(stdio_module.psutil, "Process", _RecycledProc)
    assert stdio_module._parent_has_exited(99999, 123.0) is True
    assert stdio_module._parent_has_exited(99999, 999.0) is False


def test_runtime_close_and_force_close_drain_all_project_sessions() -> None:
    for force in (False, True):
        runtime = JavaRuntime()
        closed: list[str] = []

        class _Session:
            def __init__(self, label: str) -> None:
                self.label = label

            def close(self) -> None:
                closed.append(self.label)

        runtime._project_sessions["a1"] = _Session("a1")
        runtime._project_sessions["a2"] = _Session("a2")
        if force:
            runtime.force_close()
        else:
            runtime.close()
        assert sorted(closed) == ["a1", "a2"]
        assert runtime._project_sessions == {}


@pytest.mark.skipif(os.name == "nt", reason="POSIX pipe-EOF guard test")
def test_posix_death_guard_disarm_and_eof_cleanup() -> None:
    # 1. Disarm leaves target running and exits guard cleanly.
    target = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    try:
        handle = ProcessTreeHandle.from_process(target)
        guard = arm_managed_process_guard(target, handle)
        assert isinstance(guard, ProcessDeathGuard)
        guard.disarm()
        time.sleep(0.1)
        assert target.poll() is None
    finally:
        target.kill()
        target.wait()

    # 2. Closing guard stdin without writing "ok\n" (simulating owner SIGKILL)
    #    terminates the guarded target process group.
    target2 = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    guard_proc = None
    try:
        handle2 = ProcessTreeHandle.from_process(target2)
        guard2 = arm_managed_process_guard(target2, handle2)
        assert isinstance(guard2, ProcessDeathGuard)
        guard_proc = guard2._proc
        assert guard_proc is not None and guard_proc.stdin is not None
        guard_proc.stdin.close()
        assert target2.wait(timeout=3.0) is not None
        assert guard_proc.wait(timeout=3.0) == 0
    finally:
        if target2.poll() is None:
            target2.kill()
            target2.wait()
        if guard_proc is not None and guard_proc.poll() is None:
            guard_proc.kill()
            guard_proc.wait()
