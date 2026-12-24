import base64
import errno
import hashlib
import io
import multiprocessing
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import anyio
import pytest

from jolink_runtime.launch import runtime_download, runtime_install, runtime_preparation
from jolink_runtime.launch.jdt_compile_session import JdtCandidate, JdtCompileError
from jolink_runtime.launch.runtime_install import PreparationCancelled, report_progress
from jolink_runtime.launch.runtime_preparation import RuntimePreparation
from jolink_runtime.server.mcp_server import RuntimeMCPBoundary


def _hold_install(root, ready):
    with runtime_install.install_lock(root / "install.lock", waiting_phase="waiting_for_jdt"):
        staging = runtime_install.install_staging(root / "candidate")
        (staging / "partial").write_bytes(b"unfinished")
        ready.set()
        threading.Event().wait(30)


def test_install_wait_can_cancel_and_recover_after_process_exit(tmp_path, monkeypatch):
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    owner = ctx.Process(target=_hold_install, args=(tmp_path, ready))
    owner.start()
    lock = tmp_path / "install.lock"
    preparation = RuntimePreparation()
    token = runtime_install.progress_context.set(preparation)
    try:
        assert ready.wait(10)
        # A cancelled waiter must not enter or delete another process's staging.
        preparation.update(state="preparing", current_artifact="old.jar", downloaded_bytes=42)

        def cancel_on_wait(_):
            assert preparation.snapshot() == {"state": "preparing", "phase": "waiting_for_jdt"}
            preparation.close()

        monkeypatch.setattr(runtime_install, "time", SimpleNamespace(sleep=cancel_on_wait))
        with pytest.raises(PreparationCancelled):
            with runtime_install.install_lock(lock, waiting_phase="waiting_for_jdt"):
                pytest.fail("entered an active install")
        assert list(tmp_path.rglob("partial"))
    finally:
        runtime_install.progress_context.reset(token)
        owner.kill()
        owner.join(10)
    assert owner.exitcode is not None
    with runtime_install.install_lock(lock, waiting_phase="waiting_for_jdt"):
        staging = runtime_install.install_staging(tmp_path / "candidate")
        assert not list(staging.iterdir())
        assert not list(tmp_path.rglob("partial"))


def test_windows_install_wait_outlasts_crt_retry_limit(tmp_path, monkeypatch):
    attempts = []

    def locking(fd, mode, size):
        attempts.append((mode, size))
        if len(attempts) <= 12:
            raise PermissionError(errno.EACCES, "locked")

    monkeypatch.setattr(runtime_install, "os", SimpleNamespace(name="nt"))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(LK_NBLCK=2, locking=locking))
    monkeypatch.setattr(runtime_install, "time", SimpleNamespace(sleep=lambda _: None))
    with runtime_install.install_lock(tmp_path / "install.lock", waiting_phase="waiting_for_jdt"):
        assert attempts == [(2, 1)] * 13


def test_install_lock_does_not_retry_an_io_error(tmp_path, monkeypatch):
    def fail(fd):
        raise OSError(errno.EIO, "lock I/O failure")

    monkeypatch.setattr(runtime_install, "_lock_nowait", fail)
    with pytest.raises(OSError, match="lock I/O failure"):
        with runtime_install.install_lock(tmp_path / "install.lock", waiting_phase="waiting_for_jdt"):
            pytest.fail("entered without lock")


def test_failed_batch_retains_verified_jars(tmp_path, monkeypatch):
    package = Path(__file__).resolve().parents[2] / "src/jolink_runtime/launch"
    worker = base64.b64decode((package / "jdt-product-worker.jar.b64").read_bytes())
    config = (package / "jdt-product-config.ini").read_bytes()
    lock = {
        "candidate_id": "cache-test",
        "repository_url": "https://download.eclipse.org/test",
        "worker_java_minimum": 17,
        "worker_class_major": 61,
        "artifacts": [
            {"filename": name, "sha256": hashlib.sha256(name.encode()).hexdigest()}
            for name in ("first.jar", "second.jar")
        ],
        "worker_artifact": {
            "filename": "worker.jar",
            "sha256": hashlib.sha256(worker).hexdigest(),
        },
        "equinox": {
            "launcher_filename": "first.jar",
            "configuration_sha256": hashlib.sha256(config).hexdigest(),
        },
    }
    root = tmp_path / "candidate" / "identity"
    requests = []
    fail = True

    def download(url, destination, *, artifact, expected_sha256):
        assert expected_sha256 == hashlib.sha256(artifact.encode()).hexdigest()
        requests.append(artifact)
        if artifact == "second.jar" and fail:
            raise URLError(TimeoutError("network timeout"))
        destination.write_bytes(artifact.encode())
        return hashlib.sha256(artifact.encode()).hexdigest()

    monkeypatch.setattr(
        JdtCandidate, "_download_product_artifact", staticmethod(download)
    )
    with pytest.raises(JdtCompileError):
        JdtCandidate._install_product_candidate(
            lock, product_root=root, legacy_roots=()
        )
    assert not root.exists()
    assert (root.parent / "plugins/first.jar").read_bytes() == b"first.jar"
    assert not list(root.parent.glob("*.tmp"))
    fail = False
    JdtCandidate._install_product_candidate(lock, product_root=root, legacy_roots=())
    assert requests == ["first.jar", "second.jar", "second.jar"]
    assert JdtCandidate._load_root(lock, root).root == root


def test_background_preparation_is_shared_and_ready_is_hidden(monkeypatch):
    monkeypatch.setattr(runtime_preparation, "ensure_agent", lambda: None)
    entered, release = threading.Event(), threading.Event()
    calls = []
    candidate = SimpleNamespace(select_worker_java=lambda: "jdk")

    def load():
        calls.append(1)
        report_progress(
            phase="download_jdt",
            current_artifact="core.jar",
            completed_files=0,
            total_files=26,
        )
        entered.set()
        assert release.wait(3)
        return candidate

    monkeypatch.setattr(JdtCandidate, "load_product", load)
    monkeypatch.setattr(runtime_preparation, "_active", None)
    preparation = RuntimePreparation()
    try:
        preparation.start()
        assert entered.wait(2)
        assert preparation.snapshot()["current_artifact"] == "core.jar"
        result = []
        waiter = threading.Thread(target=lambda: result.append(preparation.result()))
        waiter.start()
        assert preparation.snapshot()["state"] == "preparing"
        release.set()
        waiter.join(3)
        assert result == [(candidate, "jdk")]
        assert preparation.result() == (candidate, "jdk")
        assert calls == [1]
        assert preparation.snapshot() is None
    finally:
        release.set()
        preparation.close()


def test_failed_warmup_can_retry_on_request(monkeypatch):
    monkeypatch.setattr(runtime_preparation, "ensure_agent", lambda: None)
    calls = []
    candidate = SimpleNamespace(select_worker_java=lambda: "jdk")

    def load():
        calls.append(1)
        if len(calls) == 1:
            raise URLError(TimeoutError("connect timed out"))
        return candidate

    monkeypatch.setattr(JdtCandidate, "load_product", load)
    monkeypatch.setattr(runtime_preparation, "_active", None)
    preparation = RuntimePreparation()
    try:
        with pytest.raises(URLError):
            preparation.start().result(timeout=2)
        assert preparation.snapshot() is None
        assert "timed out" in preparation.snapshot(requested=True)["error"]["reason"]
        assert preparation.result() == (candidate, "jdk")
        assert preparation.snapshot() is None
    finally:
        preparation.close()


def test_lombok_prefetch_is_optional_and_does_not_hold_the_runtime(monkeypatch, caplog):
    candidate = SimpleNamespace(select_worker_java=lambda: "jdk")
    entered, release = threading.Event(), threading.Event()
    calls = []

    def prefetch():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        raise JdtCompileError("LOMBOK_AGENT_UNAVAILABLE", "offline")

    monkeypatch.setattr(JdtCandidate, "load_product", lambda: candidate)
    monkeypatch.setattr(runtime_preparation, "ensure_agent", prefetch)
    archived = []
    monkeypatch.setattr(runtime_preparation, "_preparation_failure", lambda *args: archived.append(args))
    monkeypatch.setattr(runtime_preparation, "_active", None)
    preparation = RuntimePreparation()
    try:
        future = preparation.start()
        assert entered.wait(2)
        assert future.result(timeout=1) == (candidate, "jdk")
        assert preparation.snapshot(requested=True) is None
        release.set()
        preparation._thread.join(3)
        assert "lombok.prefetch.failed" in caplog.text
        assert not archived
        assert preparation.result() == (candidate, "jdk")
        assert preparation.snapshot(requested=True) is None
        assert calls == [1]
    finally:
        release.set()
        preparation.close()


def test_closing_does_not_join_network_thread(monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def load():
        entered.set()
        release.wait(3)
        return SimpleNamespace(select_worker_java=lambda: "jdk")

    monkeypatch.setattr(JdtCandidate, "load_product", load)
    monkeypatch.setattr(runtime_preparation, "_active", None)
    preparation = RuntimePreparation()
    try:
        preparation.start()
        assert entered.wait(2)
        before = time.monotonic()
        preparation.close()
        assert time.monotonic() - before < 0.3
        with pytest.raises(PreparationCancelled):
            preparation.result()
    finally:
        release.set()
        preparation._thread.join(3)


def test_local_file_error_is_not_retried(tmp_path, monkeypatch, caplog):
    requests = []
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "official")

    def open_url(request, **kwargs):
        requests.append(request.full_url)
        return io.BytesIO(b"content")

    monkeypatch.setattr(runtime_download.urllib.request, "urlopen", open_url)
    target = tmp_path / "cannot-open"
    target.mkdir()
    with pytest.raises(OSError):
        runtime_download.download_file(
            "https://example.invalid/a.jar", target, mirror_path=None
        )
    assert len(requests) == 1
    assert "phase=open_local_file" in caplog.text and "errno" in caplog.text


def test_network_retry_records_reason_and_succeeds(tmp_path, monkeypatch, caplog):
    requests = []
    monkeypatch.setenv("JOLINK_DOWNLOAD_MIRROR", "official")

    def open_url(request, **kwargs):
        requests.append(request.full_url)
        if len(requests) == 1:
            raise URLError(TimeoutError("test connection timed out"))
        return io.BytesIO(b"whole")

    monkeypatch.setattr(runtime_download.urllib.request, "urlopen", open_url)
    actual = runtime_download.download_file(
        "https://example.invalid/a.jar", tmp_path / "a.jar", mirror_path=None
    )
    assert actual == hashlib.sha256(b"whole").hexdigest()
    assert len(requests) == 2
    assert "test connection timed out" in caplog.text


@pytest.mark.parametrize(("system", "mode"), [("posix", 0o700), ("nt", 0o777)])
def test_runtime_directory_passes_platform_mode(tmp_path, monkeypatch, system, mode):
    monkeypatch.setattr(runtime_install, "os", SimpleNamespace(name=system))
    original = Path.mkdir
    observed = []

    def mkdir(path, *args, **kwargs):
        observed.append(kwargs["mode"])
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    runtime_install.create_directory(tmp_path / "runtime")
    assert observed == [mode]


def test_windows_error_details_and_url_credentials():
    error = PermissionError(13, "access denied")
    error.winerror = 5
    wrapped = RuntimeError("installation failed")
    wrapped.__cause__ = error
    details = runtime_install.error_details(wrapped)
    assert details["errno"] == 13 and details["winerror"] == 5
    assert details["cause_type"] == "PermissionError"
    details = runtime_install.error_details(
        URLError("https://account:password@proxy.invalid/file?token=secret")
    )
    assert "password" not in str(details) and "secret" not in str(details)


def test_progress_does_not_replace_project_error_or_ready_reply(tmp_path):
    class Dispatcher:
        def __init__(self):
            self.payload = {
                "ok": False,
                "error_code": "PROJECT_ERROR",
                "suggested_next_step": "Fix project configuration.",
            }

        def dispatch(self, *args, **kwargs):
            return dict(self.payload)

    dispatcher = Dispatcher()
    preparation = RuntimePreparation()
    preparation.update(
        state="preparing", phase="download_jdt", current_artifact="core.jar"
    )
    boundary = RuntimeMCPBoundary(dispatcher, preparation=preparation)

    async def scenario():
        failed = await boundary.call_tool(
            "java_run_tests", {"project_path": str(tmp_path), "tests": ["example.Test"]}
        )
        assert "runtime_preparation" not in failed.structuredContent
        assert (
            failed.structuredContent["suggested_next_step"]
            == "Fix project configuration."
        )
        dispatcher.payload = {"ok": True, "status": "bootstrapping", "test_run_id":"test_1"}
        pending = await boundary.call_tool(
            "java_run_tests", {"project_path": str(tmp_path), "tests": ["example.Test"]}
        )
        assert pending.structuredContent["runtime_preparation"]["state"] == "preparing"
        preparation.update(state="ready")
        ready = await boundary.call_tool("java_status", {"action": "status"})
        assert "runtime_preparation" not in ready.structuredContent

    anyio.run(scenario)
