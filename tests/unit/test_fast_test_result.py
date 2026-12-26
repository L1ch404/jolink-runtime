"""Status is an overview; result reads the retained attempt, never reruns it."""

import json
import threading
from copy import deepcopy
from types import SimpleNamespace

import anyio
import pytest

from jolink_runtime.core.dispatcher import Dispatcher
from jolink_runtime.launch.application_wait import application_waiter
from jolink_runtime.launch.fast_test_manager import TestAttempt as Attempt
from jolink_runtime.launch.process_supervisor import AttemptToken
from jolink_runtime.server.mcp_server import RuntimeMCPBoundary


def attempt(tmp_path, run_id="test_result", **kwargs):
    return Attempt(
        test_run_id=run_id, generation=1, owner=AttemptToken(run_id, 1),
        project_path=tmp_path, source_files=(), tests=("example.Test",),
        timeout_seconds=300, **kwargs,
    )


@pytest.fixture
def product():
    dispatcher = Dispatcher()
    manager = dispatcher.sessions.get_runtime()._fast_tests
    yield RuntimeMCPBoundary(dispatcher), manager
    dispatcher.close_session()


def test_status_stays_small_while_compile_failure_run_and_result_include_diagnostics(tmp_path, product):
    boundary, manager = product
    errors = [{"resource": f"example/Case{i}.java", "line": 1,
               "message": "cannot resolve value", "severity_name": "ERROR"} for i in range(26)]
    stored = {
        "ok": False, "passed": False, "error_code": "JDT_TEST_COMPILE_FAILED",
        "error_count": 26, "diagnostics": errors, "diagnostics_truncated": False,
        "bootstrap_log_tail": ["private build detail"],
        "error": "large error " * 1000,
    }
    finished = attempt(tmp_path, state="compile_failed", compiled_source_count=281,
                       compiled_source_units=tuple(f"test-src/Case{i}.java" for i in range(281)),
                       result=deepcopy(stored))
    finished.done.set()
    manager._last = finished

    async def scenario():
        for _ in range(2):
            response = await boundary.call_tool("java_status", {"action": "status"})
            assert not response.isError
            summary = response.structuredContent["test"]
            assert summary["error_count"] == 26
            assert summary["compiled"] == 281
            assert summary["status"] == "compile_failed"
            assert not {"diagnostics", "compiled_source_units", "bootstrap_log_tail", "error"} & summary.keys()
            assert len(response.content[0].text) < 2000
            hint = summary["next_action"]
            detail = await boundary.call_tool(hint["tool"], hint["arguments"])
            assert detail.isError
            assert detail.structuredContent["diagnostics"] == errors
            assert detail.structuredContent["bootstrap_log_tail"] == stored["bootstrap_log_tail"]
            assert "compiled_source_units" not in detail.structuredContent
            assert json.loads(detail.content[0].text) == detail.structuredContent
        assert finished.result == stored  # Neither read consumes or edits the result.
        assert manager._active is None

    anyio.run(scenario)
    runtime = SimpleNamespace(_fast_tests=manager)
    waiter = application_waiter(runtime, "test", {"ok": True, "test_run_id": finished.test_run_id})
    assert not waiter.pending()
    assert waiter.result() == finished.snapshot()
    assert waiter.result()["diagnostics"] == errors
    assert "compiled_source_units" not in waiter.result()
    assert "next_action" not in waiter.result()


@pytest.mark.parametrize("state,code", [
    ("compile_failed", "JDT_TEST_COMPILE_FAILED"),
    ("failed", "JDT_TEST_FULL_COMPILE_FAILED"),
    ("compile_failed", "FAST_TEST_COMPILE_STATE_INVALID"),
])
def test_already_failed_compilation_is_returned_directly_by_start(tmp_path, product, monkeypatch, state, code):
    _, manager = product
    diagnostics = [{"resource": "src/Example.java", "line": 3, "message": "cannot resolve value"}]

    def fail(current):
        current.state = state
        current.result = {"ok": False, "passed": False, "error_code": code,
                          "error_count": 200, "diagnostics": diagnostics, "diagnostics_truncated": True}
        current.done.set()

    monkeypatch.setattr(manager, "_run_attempt", fail)
    response = manager.start(project_path=tmp_path, source_files=(), tests=("example.Test",), short_wait_seconds=2)
    assert response["ok"] is False
    assert response["diagnostics"] == diagnostics
    assert response["error_count"] == 200 and response["diagnostics_truncated"] is True
    assert "diagnostics" not in manager.status()
    assert manager.result(response["test_run_id"])["diagnostics"] == diagnostics


@pytest.mark.parametrize("state,result,expected_error", [
    ("completed", {"ok": True, "passed": True, "tests": 3, "passed_count": 3}, False),
    ("completed", {"ok": True, "passed": False, "failed_count": 1,
                   "failed_tests": [{"message": "assertion", "stack": "stack trace"}]}, False),
    ("failed", {"ok": False, "error_code": "FAST_TEST_FAILED", "error": "setup failed",
                "unsupported_configuration_names": ["jdkToolchain", "useSystemClassLoader"]}, True),
    ("cancelled", {"ok": False, "error_code": "TEST_CANCELLED", "error": "cancelled"}, True),
    ("compiling", None, False),
])
def test_result_keeps_outcome_semantics_without_starting_work(
    tmp_path, product, monkeypatch, state, result, expected_error
):
    boundary, manager = product
    current = attempt(tmp_path, state=state, result=result)
    manager._last = current
    current.done.set()

    def unexpected(*args, **kwargs):
        raise AssertionError("A result read must not start, cancel, or prepare a test")

    for name in ("start", "cancel", "_ensure_project"):
        monkeypatch.setattr(manager, name, unexpected)
    monkeypatch.setattr(manager._runner, "run", unexpected)

    async def scenario():
        response = await boundary.call_tool("java_status", {"detail":True, "test_run_id": current.test_run_id})
        assert response.isError is expected_error
        assert response.structuredContent.get("stage", response.structuredContent["status"]) == state
        for key, value in (result or {}).items():
            name = {"failed_count":"failed", "failed_tests":"failures"}.get(key,key)
            assert response.structuredContent[name] == value
        summary = manager.status()
        assert current.run_response() == current.summary()
        assert "failed_tests" not in summary
        assert ("next_action" in summary) == (result is not None and result.get("passed") is not True)

    anyio.run(scenario)


@pytest.mark.parametrize("surface", ["mcp", "dispatcher", "legacy"])
def test_result_ignores_run_arguments_without_launch_parsing_or_execution(tmp_path, product, monkeypatch, surface):
    boundary, manager = product
    saved = attempt(tmp_path, state="completed", result={"ok": True, "passed": True, "tests": 3})
    saved.done.set()
    manager._last = saved

    def unexpected(*args, **kwargs):
        pytest.fail("result must not launch, compile, rerun or cancel anything")

    for name in ("start", "cancel", "_ensure_project"):
        monkeypatch.setattr(manager, name, unexpected)
    runtime = boundary.dispatcher.sessions.get_runtime()
    monkeypatch.setattr(runtime, "run", unexpected)
    monkeypatch.setattr(runtime, "run_project", unexpected)
    extra = {"project_path": "c:/unrelated/project", "tests": ["WrongTest"],
             "timeout": "unused", "java_home": [], "build_java_home": False}

    async def scenario():
        if surface == "mcp":
            response = await boundary.call_tool("java_status", {"detail":True, "test_run_id": saved.test_run_id, **extra,
            })
            payload = dict(response.structuredContent)
            assert payload.pop("ignored_arguments") == sorted(extra)
        else:
            payload = boundary.dispatcher.dispatch(
                "java_runtime" if surface == "legacy" else "java_fast_test", {
                    "action": "test_result" if surface == "legacy" else "result",
                    "test_run_id": saved.test_run_id, **extra,
                })
        if surface == "mcp":
            assert payload == {"ok": True,"test_run_id":saved.test_run_id,"status":"completed","passed":True,"tests":3}
        else:
            assert payload == manager.result(saved.test_run_id)
        assert manager._last is saved and manager._active is None
    anyio.run(scenario)


def test_cancel_uses_only_the_explicit_run_id(tmp_path, product, monkeypatch):
    boundary, manager = product
    current = attempt(tmp_path, "active", state="running")
    manager._active = current
    monkeypatch.setattr(manager, "start", lambda **kw: pytest.fail("cancel must not start work"))
    extra = {"project_path": "c:/unrelated", "tests": ["WrongTest"], "timeout": {}, "build_system": "not-used"}

    async def scenario():
        wrong = await boundary.call_tool("java_cancel_tests", { "test_run_id": "other", **extra})
        assert wrong.structuredContent["error_code"] == "TEST_RUN_NOT_FOUND"
        assert wrong.structuredContent["ignored_arguments"] == sorted(extra)
        assert not current.cancel_requested
        right = await boundary.call_tool("java_cancel_tests", { "test_run_id": "active", **extra})
        assert not right.isError and right.structuredContent["status"] == "cancel_requested"
        assert right.structuredContent["test_run_id"] == "active"
        assert right.structuredContent["ignored_arguments"] == sorted(extra)
        assert current.cancel_requested and manager._active is current
    try:
        anyio.run(scenario)
    finally:
        current.done.set()


def test_invalid_run_arguments_do_not_name_an_unrelated_tool(tmp_path, product, monkeypatch):
    boundary, manager = product
    monkeypatch.setattr(manager, "start", lambda **kw: pytest.fail("invalid run must not execute"))

    async def scenario():
        result = await boundary.call_tool("java_run_tests", {
            "project_path": str(tmp_path), "tests": ["Test"], "gradle_test_task": "", "extra": True,
        })
        assert result.isError and result.structuredContent["argument"] == "gradle_test_task"
        assert "java_application" not in str(result.structuredContent)
        assert result.structuredContent["ignored_arguments"] == ["extra"]
    anyio.run(scenario)


def test_active_and_last_results_are_addressed_by_id_not_silently_replaced(tmp_path, product):
    boundary, manager = product
    previous = attempt(tmp_path, "test_previous", state="completed", result={"ok": True, "passed": True})
    previous.done.set()
    active = attempt(tmp_path, "test_active", state="running")
    manager._last, manager._active = previous, active
    try:
        async def scenario():
            for expected in (previous, active):
                response = await boundary.call_tool("java_status", {"detail":True, "test_run_id": expected.test_run_id, "wait_seconds":0})
                assert response.structuredContent["test_run_id"] == expected.test_run_id
                assert response.structuredContent["status"] == expected.state
            manager._last = active
            manager._active = None
            missing = await boundary.call_tool("java_status", {"detail":True, "test_run_id": previous.test_run_id})
            assert missing.isError
            assert missing.structuredContent["error_code"] == "TEST_RUN_NOT_FOUND"
        anyio.run(scenario)
    finally:
        manager._active = None


@pytest.mark.parametrize("scope,key", [(None, "test_run_id"), ("main", "compile_id")])
def test_status_wait_is_bound_to_original_operation_and_releases_control_lock(tmp_path, product, scope, key):
    boundary, manager = product
    original = attempt(tmp_path, "first", state="compiling", compile_scope=scope)
    manager._active = original

    async def scenario():
        replies = []

        async def wait():
            replies.append((await boundary.call_tool("java_status", {key: "first"})).structuredContent)

        with anyio.fail_after(2):
            async with anyio.create_task_group() as group:
                group.start_soon(wait)
                await anyio.sleep(.1)
                assert not replies
                immediate = (await boundary.call_tool("java_status", {key: "first", "wait_seconds": 0})).structuredContent
                assert immediate[key] == "first" and immediate["status"] == "running"
                assert (await boundary.call_tool("java_status", {})).structuredContent["ok"]
                original.state = "compiled" if scope else "completed"
                original.result = {"ok": True}
                original.done.set()
                manager._active = None
                manager._last = attempt(tmp_path, "other", state="failed", compile_scope=scope)
            assert replies[0][key] == "first" and replies[0]["status"] == original.state
            assert "next_action" not in replies[0]

    try:
        anyio.run(scenario)
    finally:
        manager._active = None


@pytest.mark.parametrize("scope,code", [
    (None, "FAST_TEST_COMPILE_STATE_INVALID"),
    ("main", "COMPILE_STATE_INVALID"),
    ("test", "COMPILE_STATE_INVALID"),
])
def test_invalid_state_retains_diagnostics_for_each_intent(tmp_path, product, monkeypatch, scope, code):
    _, manager = product
    errors = [{"resource": "Example.java", "line": 3, "message": "cannot resolve type"}]
    compiler = SimpleNamespace(
        working_compile_state="failed", workspace_source_changes=lambda: (),
        source_roots=(), test_source_roots=(), last_compile_error_count=1, last_compile_diagnostics=errors,
    )
    monkeypatch.setattr(manager, "_ensure_project", lambda _: SimpleNamespace(compiler=compiler))
    current = attempt(tmp_path, compile_scope=scope)
    manager._run_attempt(current)
    assert current.result["error_code"] == code
    assert current.result["diagnostics"] == errors


def test_result_with_no_retained_attempt_reports_not_found(product):
    boundary, _ = product
    async def scenario():
        response = await boundary.call_tool("java_status", {"detail":True, "test_run_id": "missing"})
        assert response.isError
        assert response.structuredContent["error_code"] == "TEST_RUN_NOT_FOUND"
    anyio.run(scenario)


def test_result_preserves_diagnostic_truncation_and_total_error_count(tmp_path, product):
    boundary, manager = product
    errors = [{"message": "compile error"} for _ in range(128)]
    manager._last = attempt(tmp_path, state="compile_failed", result={
        "ok": False, "passed": False, "error_count": 300,
        "diagnostics": errors, "diagnostics_truncated": True,
    })
    manager._last.done.set()
    async def scenario():
        summary = manager.status()
        assert summary["error_count"] == 300 and "diagnostics" not in summary
        detail = await boundary.call_tool("java_status", {"detail":True, "test_run_id": summary["test_run_id"],
        })
        assert detail.structuredContent["error_count"] == 300
        assert len(detail.structuredContent["diagnostics"]) == 128
        assert detail.structuredContent["diagnostics_truncated"] is True
    anyio.run(scenario)


@pytest.mark.parametrize("compile_failed", [False, True])
def test_synchronous_wait_returns_original_result_even_after_a_new_run(tmp_path, compile_failed):
    first = attempt(tmp_path, "first", state="running")
    manager = SimpleNamespace(_lock=threading.Lock(), _active=first, _last=None)
    waiter = application_waiter(SimpleNamespace(_fast_tests=manager), "test", first.summary())
    assert waiter.pending()
    first.state = "completed"
    first.result = {"ok": True, "passed": False, "failed_count": 1, "failed_tests": [{"message": "failure"}]}
    if compile_failed:
        first.state = "compile_failed"
        first.result = {"ok": False, "diagnostics": [{"resource": "First.java", "line": 1, "message": "compile error"}]}
    first.done.set()
    manager._active = attempt(tmp_path, "replacement")
    assert not waiter.pending()
    assert waiter.result()["test_run_id"] == "first"
    assert waiter.result().get("failed_tests") == first.result.get("failed_tests")
    if compile_failed:
        assert waiter.result()["diagnostics"] == first.result["diagnostics"]


def test_background_compilation_failure_remains_available_via_result(tmp_path, product, monkeypatch):
    boundary, manager = product
    current = attempt(tmp_path, state="compiling")

    def start(**kwargs):
        manager._active = current
        return current.run_response()

    monkeypatch.setattr(manager, "start", start)

    async def scenario():
        pending = await boundary.call_tool("java_run_tests", {
            "project_path": str(tmp_path), "tests": ["example.Test"], "wait_seconds": 0,
        })
        assert pending.structuredContent["stage"] == "compiling"
        assert "diagnostics" not in pending.structuredContent
        current.state = "compile_failed"
        current.result = {"ok": False, "diagnostics": [{"resource": "Example.java", "line": 2, "message": "compile error"}]}
        current.done.set()
        assert "diagnostics" not in manager.status()
        result = await boundary.call_tool("java_status", {"detail":True, "test_run_id": current.test_run_id,
        })
        assert result.isError
        assert result.structuredContent["diagnostics"] == current.result["diagnostics"]
        assert pending.structuredContent["stage"] == "compiling"

    anyio.run(scenario)


@pytest.mark.parametrize("detail", [False, True])
def test_only_the_overview_of_a_failed_test_suggests_the_exact_run(tmp_path, product, detail):
    boundary, manager = product
    current = attempt(tmp_path)
    current.state = "completed"
    current.result = {"ok":True, "passed":False, "tests":1, "failed_test_count":1,
                      "failed_tests":[{"test":"example.Test", "message":"wrong value"}]}
    current.done.set()
    manager._last = current
    async def scenario():
        summary = (await boundary.call_tool("java_status", {"detail":detail})).structuredContent["test"]
        assert "failures" not in summary
        hint = summary["next_action"]
        assert hint == {"tool":"java_status","arguments":{"test_run_id":current.test_run_id}}
        failed = (await boundary.call_tool(hint["tool"],hint["arguments"])).structuredContent
        assert failed["failures"][0]["message"] == "wrong value" and "next_action" not in failed
        current.result = {"ok":True, "passed":True, "tests":1}
        assert "next_action" not in (await boundary.call_tool("java_status",{})).structuredContent["test"]
    anyio.run(scenario)


def test_compile_query_preserves_diagnostics_and_cannot_read_a_test(tmp_path, product):
    boundary, manager = product
    errors = [{"resource": "src/App.java", "line": 7, "message": "Missing cannot be resolved"}]
    compile_attempt = attempt(tmp_path, "compile_1", compile_scope="main", state="compile_failed",
                              result={"ok": False, "passed": False, "error_count": 1,
                                      "error_code": "JDT_COMPILE_FAILED", "diagnostics": errors})
    manager._last = compile_attempt
    compile_attempt.done.set()

    async def scenario():
        failed = (await boundary.call_tool("java_status", {"compile_id": "compile_1"})).structuredContent
        assert failed["compile_id"] == "compile_1" and failed["scope"] == "main"
        assert failed["diagnostics"] == errors and not failed["ok"]
        assert "test_run_id" not in failed and "passed" not in failed
        overview = (await boundary.call_tool("java_status", {})).structuredContent
        assert overview["compile"]["next_action"]["arguments"] == {"compile_id": "compile_1", "detail": True}
        wrong = (await boundary.call_tool("java_status", {"test_run_id": "compile_1"})).structuredContent
        assert wrong["error_code"] == "TEST_RUN_NOT_FOUND"
        manager._last = attempt(tmp_path)
        other = (await boundary.call_tool("java_status", {"compile_id": "test_result"})).structuredContent
        assert other["error_code"] == "COMPILE_NOT_FOUND"

    anyio.run(scenario)


@pytest.mark.parametrize("tool", ["java_run_tests", "java_compile"])
@pytest.mark.parametrize("scope", [None, "main", "test"])
def test_busy_id_and_next_action_belong_to_the_active_operation(tmp_path, product, scope, tool):
    boundary, manager = product
    manager._active = attempt(tmp_path, "active", state="compiling", compile_scope=scope)
    args = {"project_path": str(tmp_path)}
    if tool == "java_run_tests":
        args["tests"] = ["example.Test"]

    async def scenario():
        rejected = (await boundary.call_tool(tool, args)).structuredContent
        key = "compile_id" if scope else "test_run_id"
        assert not rejected["ok"] and rejected[key] == "active"
        assert rejected["error_code"] == ("COMPILE_ALREADY_RUNNING" if scope else "TEST_ALREADY_RUNNING")
        assert rejected["next_action"] == {"tool": "java_status", "arguments": {key: "active"}}
        state = (await boundary.call_tool("java_status", {key: "active", "wait_seconds": 0})).structuredContent
        assert state["status"] == "running" and state[key] == "active"

    try:
        anyio.run(scenario)
    finally:
        manager._active = None
