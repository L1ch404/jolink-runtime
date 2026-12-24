"""Project restart compiles once, then chooses its application mechanism."""

import time
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jolink_runtime.adapters.java.jdwp_adapter import JavaRuntime, ProjectUpdatePlan
from jolink_runtime.adapters.java.jdwp_client import JDWPCommandOutcomeUnknown, JDWPCommandRejected
from jolink_runtime.core.dispatcher import parse_runtime_action
from jolink_runtime.core.models import RuntimeResult
from jolink_runtime.launch import project_restart
from jolink_runtime.launch.application_wait import application_waiter
from jolink_runtime.launch.configuration_inputs import build_configuration_stamps
from jolink_runtime.launch.jdt_compile_session import PersistentJdtCompileSession
from jolink_runtime.launch.project_session import JavaProjectSession
from jolink_runtime.launch.project_launcher import ProjectLaunchRequest


@pytest.mark.parametrize("args", [None, [], ["new", "with space"]])
@pytest.mark.parametrize("vm", [None, [], ["-Dvalue=new value"]])
def test_restart_request_preserves_omitted_and_clears_explicit_empty(tmp_path, args, vm):
    old = ProjectLaunchRequest(tmp_path, "App", 5505, 8080, 30,
                               app_args=("old",), vm_args=("-Dvalue=old",), build_java_home=tmp_path/"build-jdk")
    options = {"action": "restart"}
    if args is not None: options["app_args"] = args
    if vm is not None: options["vm_args"] = vm
    request = project_restart.restart_request(old, parse_runtime_action(options))
    assert request.app_args == (old.app_args if args is None else tuple(args))
    assert request.vm_args == (old.vm_args if vm is None else tuple(vm))
    assert request.jdwp_port == 5505 and request.ready_port == 8080
    assert request.build_java_home == old.build_java_home
    assert old.app_args == ("old",) and old.vm_args == ("-Dvalue=old",)


def test_restart_request_updates_jdk_and_explicit_ports(tmp_path):
    old = ProjectLaunchRequest(tmp_path, "App", 5505, 8080, 15)
    action = parse_runtime_action({"action":"restart", "java_home":str(tmp_path/"jdk"),
                                   "jdwp_port":5005, "ready_port":8081, "timeout":4})
    request = project_restart.restart_request(old, action)
    assert request.java_home == (tmp_path/"jdk").resolve()
    assert request.jdwp_port == 5005 and request.ready_port == 8081


@pytest.mark.parametrize("fallback", [True, False])
def test_both_restart_branches_receive_the_same_overrides(running, monkeypatch, fallback):
    runtime = running.runtime
    action = parse_runtime_action({"action":"restart", "app_args":["B"], "vm_args":["-Dvalue=B"]})
    monkeypatch.setattr(running.session, "refresh_compile_ready", lambda: not fallback)
    normal = Mock(return_value=RuntimeResult(ok=True))
    reprepare = Mock(return_value=RuntimeResult(ok=True))
    monkeypatch.setattr(runtime._jdt_reload_service, "start", normal)
    monkeypatch.setattr(runtime, "restart_project", reprepare)
    project_restart.start_project_restart(runtime, action)
    request = reprepare.call_args.args[1] if fallback else normal.call_args.kwargs["prepared"].request
    assert request.app_args == ("B",) and request.vm_args == ("-Dvalue=B",)
    assert request.project_path == runtime._last_project_request.project_path
    (normal if fallback else reprepare).assert_not_called()


@pytest.fixture
def running(tmp_path, monkeypatch):
    sources = tuple(tmp_path / f"Changed{i}.java" for i in range(20))
    output = tmp_path / "bin"
    output.mkdir()
    (output / "Changed.class").write_bytes(b"compiled bytecode")
    result = SimpleNamespace(
        compile_ok=True, elapsed_ms=12, jdt_build_ms=10, diagnostics_ms=0,
        compiled_source_count=20, actual_build_kind="INCREMENTAL", error_count=0,
        diagnostics=(), diagnostics_truncated=False, runtime_changed_classes=("Changed.class",),
        runtime_deleted_classes=(), runtime_changed_resources=(), runtime_deleted_resources=(),
    )
    compiler = object.__new__(PersistentJdtCompileSession)
    # Only the local coordination is mocked; the real MCP test exercises JDT/JDWP.
    monkeypatch.setattr(PersistentJdtCompileSession, "ready", property(lambda self: True))
    compiler.workspace_source_changes = Mock(return_value=sources)
    compiler.compile = Mock(return_value=result)
    compiler.class_file = lambda path: (path, output / path)
    compiler.mark_published = Mock()
    session = JavaProjectSession(root=tmp_path / "session", build_world_fingerprint="world")
    session.attach_compile_session(compiler)
    plan = SimpleNamespace(project_root=tmp_path, configuration_inputs=(),
        preparation_baseline={}, preparation_inputs=(), preparation_roots=(), preparation_resource_sets=(),
        configuration_stamps=build_configuration_stamps(tmp_path, "maven", ()))
    request = ProjectLaunchRequest(tmp_path, "fixture", 5005, 0, 30)
    prepared = ProjectUpdatePlan(attempt_directory=tmp_path, project_session=session,
                                 jdt_build_world_plan=plan, request=request)
    runtime = JavaRuntime()
    runtime._proc._process = SimpleNamespace(pid=1, is_alive=lambda: True)
    runtime._last_project_request = request
    runtime._project_sessions["active"] = session
    runtime._project_update_plans["active"] = prepared
    runtime._launch_controller = SimpleNamespace(snapshot=lambda: {"attempt_id": "active", "generation": 1})
    jdwp = SimpleNamespace(
        classes_by_signature=Mock(return_value=[SimpleNamespace(reference_type_id=10)]),
        redefine_classes=Mock(),
    )
    monkeypatch.setattr(runtime, "_connect", lambda: jdwp)
    monkeypatch.setattr(runtime, "_refresh_updated_breakpoints",
                        lambda *args: {"state": "complete", "stale": [], "warnings": []})
    replace = Mock(return_value=RuntimeResult(ok=True, data={
        "launch_phase": "runtime_active", "status": "process_started", "pid": 42,
    }))
    monkeypatch.setattr(project_restart, "restart_compiled", replace)
    return SimpleNamespace(runtime=runtime, session=session, compiler=compiler,
                           result=result, jdwp=jdwp, replace=replace, sources=sources)


def finish(running, **args):
    initial = running.runtime.restart(parse_runtime_action({"action": "restart", **args}))
    assert initial.ok and initial.data["status"] == "restart_started", initial
    wait = application_waiter(running.runtime, "restart", {"ok": True, **initial.data})
    deadline = time.monotonic() + 3
    while wait.pending():
        assert time.monotonic() < deadline
        time.sleep(.005)
    return wait.result()


def test_replaced_session_restart_remains_observable_only_for_its_launch(tmp_path):
    import logging
    from jolink_runtime.launch.jdt_reload_service import JdtReloadService
    session=JavaProjectSession(root=tmp_path/"session",build_world_fingerprint="world")
    attempt=session.begin_reload("",source_files=(),background=True)
    attempt.operation="restart"
    attempt.result_data={"attempt_id":"next-launch"}
    session.request_reload_cancel("PROJECT_SESSION_CLOSED")
    service=JdtReloadService(logging.getLogger(__name__))
    service._restart_attempt=(session,attempt)
    other={"attempt_id":"unrelated-launch"}
    assert service.observe_restart(dict(other))==other
    observed=service.observe_restart({"attempt_id":"next-launch","cancel_requested":False})
    assert observed["active_operation"]["reload_id"]==attempt.attempt_id
    assert observed["active_operation"]["cancel_requested"] is False
    current={"attempt_id":"next-launch","active_operation":{"cancel_requested":True}}
    assert service.observe_restart(current)["active_operation"]["cancel_requested"] is True
    session.record_reload_result(attempt,{"ok":True,"attempt_id":"next-launch"})
    session.finish_reload(applied=True,source_fingerprint_after="")
    completed=service.observe_restart({"attempt_id":"next-launch"})
    assert completed["last_reload"]["reload_id"]==attempt.attempt_id
    assert completed["last_reload"]["stage"]=="succeeded"
    assert "compile_ready" not in completed  # Never substitute the replaced compiler's state.


def test_restart_defaults_to_hotswap_and_scans_whole_workspace(running):
    result = finish(running)
    assert result["ok"] and result["apply_method"] == "hotswap"
    running.compiler.compile.assert_called_once_with(running.sources)
    running.compiler.mark_published.assert_called_once()
    running.replace.assert_not_called()
    assert result["framework_state_refreshed"] is False


@pytest.mark.parametrize("prefix", ["", "module_example/"])
def test_full_build_descriptor_is_not_queried_as_a_loaded_class(running, prefix):
    running.result.actual_build_kind = "FULL"
    running.result.runtime_changed_classes = (prefix + "Changed.class", prefix + "module-info.class")
    original = running.compiler.class_file
    running.compiler.class_file = lambda path: original(path.removeprefix(prefix))
    result = finish(running)
    assert result["ok"] and result["apply_method"] == "hotswap", result
    assert result["redefined_classes"] == ["Changed"]
    running.jdwp.classes_by_signature.assert_called_once_with("LChanged;")
    running.jdwp.redefine_classes.assert_called_once_with({10: b"compiled bytecode"})
    running.replace.assert_not_called()
    running.compiler.mark_published.assert_called_once()


def test_descriptor_only_output_does_not_send_an_empty_hotswap(running):
    running.result.runtime_changed_classes = ("module-info.class",)
    result = finish(running)
    assert result["ok"] and result["status"] == "no_changes", result
    running.replace.assert_not_called()
    running.jdwp.classes_by_signature.assert_not_called()
    running.jdwp.redefine_classes.assert_not_called()


@pytest.mark.parametrize("reason", ["forced", "no_changes", "deleted", "resource", "ambiguous", "rejected", "launch_args", "suspended", "process_exited"])
def test_compile_once_before_real_restart(running, reason):
    args = {}
    if reason == "forced": args["hotswap"] = False
    if reason == "no_changes":
        running.result.runtime_changed_classes = ()
        args["hotswap"] = False
    if reason == "deleted": running.result.runtime_deleted_classes = ("Old.class",)
    if reason == "resource": running.result.runtime_changed_resources = ("generated.txt",)
    if reason == "ambiguous": running.jdwp.classes_by_signature.return_value *= 2
    if reason == "rejected": running.jdwp.redefine_classes.side_effect = JDWPCommandRejected(
        64, command_set=1, command=18, operation="redefine_classes")
    if reason == "launch_args": args["vm_args"] = ["-Xmx512m"]
    if reason == "suspended": running.runtime._active_suspension = object()
    if reason == "process_exited": running.runtime._proc._process = None
    result = finish(running, **args)
    assert result["ok"] and result["applied"] and result["apply_method"] == "restart", result
    running.compiler.compile.assert_called_once_with(running.sources)
    running.replace.assert_called_once()
    if reason != "rejected": running.jdwp.redefine_classes.assert_not_called()


@pytest.mark.parametrize("prefix", ["", "upstream/"])
def test_unloaded_outputs_wait_for_first_load_without_redefinition(running, prefix):
    running.result.runtime_changed_classes = (prefix + "Changed.class",)
    original = running.compiler.class_file
    running.compiler.class_file = lambda path: original(path.removeprefix(prefix))
    running.jdwp.classes_by_signature.return_value = []
    result = finish(running)
    assert result["ok"] and result["applied"] and result["status"] == "updated", result
    assert result["apply_method"] == "class_output"
    assert result["redefined_classes"] == []
    assert result["deferred_classes"] == ["Changed"]
    assert result["deferred_class_count"] == 1
    assert result["code_revision"] == 0 and result["runtime_overlay_active"] is False
    assert result["breakpoint_refresh_state"] == "not_required"
    assert result["persistence"] == "jdt_workspace" and result["restart_loses_update"] is False
    running.jdwp.redefine_classes.assert_not_called()
    running.replace.assert_not_called()
    running.compiler.mark_published.assert_called_once()


def test_mixed_outputs_only_redefine_loaded_classes(running):
    running.result.runtime_changed_classes = ("New.class", "Changed.class", "Changed$Nested.class")
    running.jdwp.classes_by_signature.side_effect = lambda signature: (
        [SimpleNamespace(reference_type_id=10)] if signature == "LChanged;" else [])
    result = finish(running)
    assert result["ok"] and result["apply_method"] == "hotswap", result
    assert result["redefined_classes"] == ["Changed"]
    assert result["deferred_classes"] == ["Changed$Nested", "New"]
    assert result["deferred_class_count"] == 2
    assert result["code_revision"] == 1
    running.jdwp.redefine_classes.assert_called_once_with({10: b"compiled bytecode"})
    running.replace.assert_not_called()
    running.compiler.mark_published.assert_called_once()


@pytest.mark.parametrize("known_package", [True, False])
def test_named_module_package_membership_uses_the_current_jvm_snapshot(running, known_package):
    output = running.compiler.class_file("Changed.class")[1].parent
    running.result.runtime_changed_classes = ("Changed.class", "fresh/Added.class")
    running.jdwp.classes_by_signature.side_effect = lambda signature: (
        [SimpleNamespace(reference_type_id=10)] if signature == "LChanged;" else [])
    prepared = running.runtime._project_update_plans["active"]
    running.runtime._project_update_plans["active"] = replace(prepared,
        jvm_plan=SimpleNamespace(runtime_module_packages={output: ("fresh",) if known_package else ("example",)}))
    running.compiler.capture_runtime_module_packages = Mock(side_effect=AssertionError("no reload scan"))
    result = finish(running)
    assert result["ok"], result
    if known_package:
        assert result["apply_method"] == "hotswap"
        assert result["deferred_classes"] == ["fresh.Added"]
        running.replace.assert_not_called()
    else:
        assert result["apply_method"] == "restart" and result["restart_reason"] == "MODULE_PACKAGES_CHANGED"
        running.jdwp.redefine_classes.assert_not_called()
        running.compiler.mark_published.assert_not_called()
    running.compiler.capture_runtime_module_packages.assert_not_called()


def test_mixed_ambiguous_class_does_not_partially_redefine(running):
    running.result.runtime_changed_classes = ("Changed.class", "New.class", "Ambiguous.class")
    running.jdwp.classes_by_signature.side_effect = lambda signature: (
        [SimpleNamespace(reference_type_id=10)] if signature == "LChanged;" else
        [SimpleNamespace(reference_type_id=20), SimpleNamespace(reference_type_id=21)]
        if signature == "LAmbiguous;" else [])
    result = finish(running)
    assert result["restart_reason"] == "AMBIGUOUS_CLASS_LOADER", result
    running.jdwp.redefine_classes.assert_not_called()
    running.compiler.mark_published.assert_not_called()


@pytest.mark.parametrize("unknown", [False, True])
def test_mixed_redefinition_failure_does_not_publish_deferred_as_success(running, unknown):
    running.result.runtime_changed_classes = ("Changed.class", "New.class")
    running.jdwp.classes_by_signature.side_effect = lambda signature: (
        [SimpleNamespace(reference_type_id=10)] if signature == "LChanged;" else [])
    running.jdwp.redefine_classes.side_effect = (
        JDWPCommandOutcomeUnknown(packet_id=1, command_set=1, command=18,
                                 operation="redefine_classes", cause=TimeoutError()) if unknown else
        JDWPCommandRejected(64, command_set=1, command=18, operation="redefine_classes"))
    result = finish(running)
    if unknown:
        assert result["error_code"] == "HOT_SWAP_OUTCOME_UNKNOWN" and result["applied"] is None
        running.replace.assert_not_called()
    else:
        assert result["apply_method"] == "restart" and result["restart_reason"] == "HOT_SWAP_REJECTED"
    running.compiler.mark_published.assert_not_called()


def test_output_only_post_apply_failure_does_not_claim_jvm_redefinition(running):
    running.jdwp.classes_by_signature.return_value = []
    running.compiler.mark_published.side_effect = OSError("bookkeeping failed")
    result = finish(running)
    assert result["ok"] and result["applied"] and result["status"] == "updated", result
    assert result["apply_method"] == "class_output" and result["post_apply_state"] == "incomplete"
    assert result["diagnostic"]["outcome"] == "applied"
    assert not result["diagnostic"]["retryable"]
    assert "first loading" in result["warnings"][0] and "JVM accepted" not in result["warnings"][0]
    running.replace.assert_not_called()
    running.jdwp.redefine_classes.assert_not_called()


def test_compile_error_keeps_old_process_even_when_forced(running):
    running.result.compile_ok = False
    running.result.error_count = 1
    for args in ({}, {"hotswap": False}):
        result = finish(running, **args)
        assert not result["ok"] and result["error_code"] == "JDT_COMPILE_FAILED"
    running.replace.assert_not_called()
    running.jdwp.redefine_classes.assert_not_called()


def test_unknown_hotswap_is_not_treated_as_rejection(running):
    running.jdwp.redefine_classes.side_effect = JDWPCommandOutcomeUnknown(
        packet_id=1, command_set=1, command=18, operation="redefine_classes", cause=TimeoutError())
    result = finish(running)
    assert not result["ok"] and result["applied"] is None, result
    assert result["error_code"] == "HOT_SWAP_OUTCOME_UNKNOWN", result
    assert result["diagnostic"]["outcome"] == "unknown"
    assert result["diagnostic"]["applied"] is None and not result["diagnostic"]["retryable"]
    assert "java_restart_app" in result["suggested_next_step"]
    running.replace.assert_not_called()


def test_start_failure_is_reported_not_promoted(running):
    running.replace.return_value = RuntimeResult(ok=False, error="cannot start", data={"error_code": "JVM_START_FAILED"})
    result = finish(running, hotswap=False)
    assert not result["ok"] and not result["applied"], result
    assert result["error_code"] == "JVM_START_FAILED"


def test_hotswap_rejection_does_not_replace_early_restart_failure(running):
    running.jdwp.redefine_classes.side_effect = JDWPCommandRejected(
        64, command_set=1, command=18, operation="redefine_classes")
    # The launcher can also fail before there is a nested launch attempt.
    running.replace.return_value = RuntimeResult(
        ok=False, error="cannot start", data={"error_code": "JVM_START_FAILED"})
    result = finish(running)
    assert result["restart_reason"] == "HOT_SWAP_REJECTED" and result["jdwp_error_code"] == 64
    assert result["diagnostic"]["stage"] == "app_launch"
    assert "cannot start" in result["diagnostic"]["summary"]


def test_cancel_while_compiling_leaves_jvm_unmodified(running):
    entered, release = threading.Event(), threading.Event()
    def compile(sources):
        entered.set()
        assert release.wait(3)
        return running.result
    running.compiler.compile.side_effect = compile
    initial = running.runtime.restart(parse_runtime_action({"action": "restart"}))
    waiter = application_waiter(running.runtime, "restart", {"ok": True, **initial.data})
    try:
        assert entered.wait(2)
        assert waiter.pending()
        running.session.request_reload_cancel("stopped")
    finally:
        release.set()
    deadline = time.monotonic() + 3
    while waiter.pending():
        assert time.monotonic() < deadline
        time.sleep(.005)
    assert waiter.result()["error_code"] == "RELOAD_CANCELLED"
    running.replace.assert_not_called()
    running.jdwp.redefine_classes.assert_not_called()


def test_waiter_keeps_its_result_when_a_later_restart_finishes(running):
    initial = running.runtime.restart(parse_runtime_action({"action": "restart"}))
    waiter = application_waiter(running.runtime, "restart", {"ok": True, **initial.data})
    deadline = time.monotonic() + 3
    while waiter.pending():
        assert time.monotonic() < deadline
        time.sleep(.005)
    first = waiter.result()
    second = finish(running, hotswap=False)
    assert second["reload_id"] != first["reload_id"]
    assert second["apply_method"] == "restart"
    assert waiter.result() == first and first["apply_method"] == "hotswap"
