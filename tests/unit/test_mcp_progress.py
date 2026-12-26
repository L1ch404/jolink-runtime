"""Progress is scoped to a single MCP call, independent of the worker's lifetime."""

from types import SimpleNamespace

import anyio
import pytest

from jolink_runtime.server import progress
from jolink_runtime.server.mcp_server import RuntimeMCPBoundary
from jolink_runtime.server.requests import Request
from test_application_wait import Dispatcher, request


def context(token, send):
    return SimpleNamespace(meta=SimpleNamespace(progressToken=token),
                           session=SimpleNamespace(send_progress_notification=send))


def test_download_throttle_and_switch_to_job_stages(monkeypatch):
    clock = [0.0]
    sent = []
    info = {"state": "preparing", "phase": "download_java_runtime", "total_bytes": 20 * 1048576}
    req = Request(*request("test"))

    def snapshot():
        if clock[0] < 6:
            return dict(info, downloaded_bytes=int(clock[0] * 1048576))
        if clock[0] < 8:
            return dict(info, phase="download_jdt", completed_files=2, total_files=10)
        return None

    async def sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 32:
            raise OSError("end of observation")
        req.stage = "compiling" if clock[0] < 9 else "running"

    async def send(token, value, *, total, message):
        sent.append((clock[0], token, value, message, total))

    monkeypatch.setattr(progress, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(progress, "anyio", SimpleNamespace(sleep=sleep, move_on_after=anyio.move_on_after))
    anyio.run(progress._notify, context(0, send), 0, req, SimpleNamespace(snapshot=snapshot))
    assert [s[0] for s in sent] == [1, 3, 5, 7, 8, 9]
    assert all(s[1] == 0 for s in sent)
    assert all(a[2] < b[2] for a, b in zip(sent, sent[1:]))
    assert all(s[4] is None for s in sent)
    assert "1.0 / 20.0 MiB" in sent[0][3]
    assert "2/10 files" in sent[3][3]
    assert "1/2" in sent[4][3] and "2/2" in sent[-1][3]
    assert all(word not in s[3] for s in sent for word in ("JDT", "Probe", "Worker", "elapsed"))


@pytest.mark.parametrize("token,seconds", [(None, 1.2), ("fast", 0)])
def test_no_token_or_fast_call_is_silent(token, seconds):
    sent = []

    async def send(*args, **kwargs):
        sent.append(args)

    async def scenario():
        boundary = RuntimeMCPBoundary(Dispatcher("test"))
        result = await boundary.call_tool(*request("test", timeout=seconds), context=context(token, send))
        assert result.structuredContent["status"] == "running"
        assert not sent

    anyio.run(scenario)


@pytest.mark.parametrize("broken", ["blocked", "closed"])
def test_progress_transport_cannot_hold_or_break_the_result(monkeypatch, broken):
    monkeypatch.setattr(progress, "_FIRST", .01)
    dispatcher = Dispatcher("test")
    boundary = RuntimeMCPBoundary(dispatcher)
    sent = []

    async def send(token, value, *, total, message):
        sent.append((token, value, total, boundary._call_lock.locked()))
        dispatcher.done.set()
        if broken == "closed":
            raise BrokenPipeError
        await anyio.sleep_forever()

    async def scenario():
        with anyio.fail_after(1):
            result = await boundary.call_tool(*request("test"), context=context("token", send))
        assert result.structuredContent["status"] == "completed"
        assert sent == [("token", 1, 2, False)]

    anyio.run(scenario)


@pytest.mark.parametrize("tool,id_field,stages,expected", [
    ("java_run_tests", "test_run_id", ("bootstrapping", "compiling", "running"), [
        (1, 2, "Preparing and compiling Java code"),
        (2, 2, "Running tests"),
    ]),
    ("java_compile", "compile_id", ("bootstrapping", "compiling"), [
        (1, 2, "Preparing the project"),
        (2, 2, "Compiling Java code"),
    ]),
    ("java_start_app", "attempt_id",
     ("importing_launch", "resolving_build", "preparing_code", "resolving_runtime", "starting_jvm", "waiting_readiness"), [
        (1, 3, "Preparing the project"),
        (2, 3, "Compiling Java code"),
        (3, 3, "Starting the application"),
    ]),
    ("java_apply_changes", "reload_id", ("preparing", "compiling", "applying_hotswap"), [
        (1, 2, "Compiling changes"),
        (2, 2, "Updating the running application"),
    ]),
    ("java_restart_app", "reload_id", ("preparing", "compiling", "restarting"), [
        (1, 2, "Compiling changes"),
        (2, 2, "Restarting the application"),
    ]),
])
def test_steps_follow_the_operation_not_the_notification_count(monkeypatch, tool, id_field, stages, expected):
    for req in (Request(tool, {}), Request("java_status", {id_field: "id"})):
        sent = []
        # Each internal state lasts well over the old heartbeat interval.
        states = iter(stage for stage in stages for _ in range(30))

        async def sleep(seconds):
            req.stage = next(states, None)
            if req.stage is None:
                raise OSError("end of observation")

        async def send(token, step, *, total, message):
            sent.append((step, total, message))

        monkeypatch.setattr(progress, "anyio", SimpleNamespace(sleep=sleep, move_on_after=anyio.move_on_after))
        anyio.run(progress._notify, context("token", send), "token", req, None)
        assert sent == expected


def test_direct_launch_has_no_project_or_compile_step():
    req = Request("java_start_app", {"jar_path": "example.jar"})
    req.stage = "waiting_readiness"
    assert progress._stage(req) == (1, None, "Starting the application")
    restart = Request("java_restart_app", {})
    restart.stage = "waiting_readiness"
    assert progress._stage(restart) == (1, None, "Restarting the application")
