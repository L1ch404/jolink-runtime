"""Published classes outlive compiler switches, but not the owning MCP."""
import os
from pathlib import Path
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from jolink_runtime.launch.controller import LaunchCancelled
from jolink_runtime.launch.fast_test_manager import FastTestManager
from jolink_runtime.launch.main_outputs import MainOutputs, MainPublications, cleanup_abandoned_publications
from jolink_runtime.launch.project_session import JavaProjectSession


def test_shutdown_only_releases_own_views(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    first, second = MainPublications(), MainPublications()
    # Keep references throughout: cleanup must work without a GC pass.
    a, b, other = first.create(), first.create(), second.create()
    first.close()
    assert not Path(a.name).exists() and not Path(b.name).exists()
    assert Path(other.name).is_dir()
    second.close()


def test_recovery_skips_live_and_unmarked_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    publications = MainPublications()
    live = publications.create()
    unmarked = tmp_path / "jolink-main-12345-unrelated"
    unmarked.mkdir()
    monkeypatch.setattr("psutil.pid_exists", lambda pid: pid == os.getpid())
    cleanup_abandoned_publications()
    assert Path(live.name).is_dir() and unmarked.is_dir()
    publications.close()


@pytest.mark.parametrize("reason", ["shutdown", "stop"])
def test_workspace_rechecks_cancellation_on_handoff(tmp_path, reason):
    manager = FastTestManager()
    session = JavaProjectSession(root=tmp_path, build_world_fingerprint="test")
    waiting = threading.Event()
    cancelled = threading.Event()

    def check():
        waiting.set()
        if cancelled.is_set():
            raise LaunchCancelled()

    def launch():
        with manager.application_workspace(session, check):
            pytest.fail("cancelled launch acquired the compiler")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with manager._operation_lock:
            future = pool.submit(launch)
            assert waiting.wait(2)
            if reason == "shutdown":
                manager.close()
            else:
                cancelled.set()
        with pytest.raises(LaunchCancelled):
            future.result(timeout=2)
    assert not manager._operation_lock.locked()
    assert not session.workspace_wait()


def test_cancel_during_shared_compile_leaves_delta_for_next_publication(tmp_path, monkeypatch):
    manager = FastTestManager()
    session = JavaProjectSession(root=tmp_path, build_world_fingerprint="test")
    compiler = SimpleNamespace(ready=True, _main_projects={"app"}, workspace_source_changes=lambda: ())
    project = manager._project = SimpleNamespace(compiler=compiler, published_main=None)
    view = MainOutputs(manager, project, SimpleNamespace(modules=[]))
    cancelled = False

    def compile_changes(project, sources):
        nonlocal cancelled
        cancelled = True

    def check():
        if cancelled:
            raise LaunchCancelled()

    monkeypatch.setattr("jolink_runtime.launch.main_outputs.compile_project_changes", compile_changes)
    monkeypatch.setattr(view, "publish", lambda _: pytest.fail("cancelled build was published"))
    with pytest.raises(LaunchCancelled):
        view.compile_update(session, None, check)
    assert not manager._operation_lock.locked()
