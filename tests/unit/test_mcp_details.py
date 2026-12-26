"""MCP details must add evidence, never replay work or expose a backend snapshot."""

import json
from copy import deepcopy


from jolink_runtime.server.requests import Request
from jolink_runtime.server.responses import present
import pytest


def project(name, data, detail=True, **args):
    request = Request(name, {"detail": detail, **args})
    original = deepcopy(data)
    result = present(data, request)
    assert data == original
    return result


@pytest.fixture
def build():
    return {
        "ok": True,
        "compile_details": {
            "backend": "jdt",
            "workspace_reused": True,
            "cache_reason": "memory",
            "probe_cache_reused": True,
            "environment": {
                "worker_java": {"home": "worker-private", "major": 21},
                "application_jvm": {
                    "major": 8,
                    "source": "idea",
                    "started": True,
                    "home": "runtime-private",
                },
                "main": {
                    "source": 8,
                    "target": 8,
                    "compiler_jdk": 17,
                    "compiler_home": "compiler-private",
                },
                "modules": [{"name": "unused"}] * 2000,
            },
            "timing_ms": {"workspace_save": 4.2, "jdt_compile": 2.0},
        },
        "compile_ms": 4,
        "compiled_source_count": 1,
        "total_ms": 24,
        "generation": 44,
        "operation_queue": ["private"],
        "product_timing_ms": {"source_manifest_after": None},
        "bootstrap_timeout_seconds": 900,
        "compiled_source_units": ["private"] * 4000,
    }


def test_successes_include_only_named_build_evidence(build):
    for name, fields in {
        "java_compile": dict(test_run_id="compile_1", status="compiled", compile_scope="main"),
        "java_run_tests": dict(test_run_id="t", status="completed", passed=True, failed_test_count=0),
        "java_start_app": dict(attempt_id="a", startup_state="ready", startup_elapsed_ms=100),
        "java_apply_changes": dict(reload_id="r", apply_method="hotswap", applied=True),
        "java_restart_app": dict(reload_id="r", apply_method="restart", applied=True),
    }.items():
        data = {**build, **fields}
        brief = project(name, data, False)
        full = project(name, data)
        assert all(full[k] == v for k, v in brief.items())
        assert full["elapsed_ms"] == 24 and full["compiled"] == 1
        assert full["environment"]["main"]["compiler_jdk"] == 17
        assert full["environment"]["application_jvm"]["major"] == 8
        assert full["environment"]["workspace_reused"]
        assert full["timing_ms"] == {"compile": 4, "jdt_compile": 2.0}
        assert "private" not in json.dumps(full) and "modules" not in full["environment"]
        assert (
            not {
                "compile_details",
                "compile_ms",
                "total_ms",
                "compiled_source_count",
                "failed_test_count",
                "product_timing_ms",
                "apply_method",
                "generation",
                "bootstrap_timeout_seconds",
            }
            & full.keys()
        )
        assert "environment" not in brief and "timing_ms" not in brief
        assert len(json.dumps(full)) < 1300


def test_status_has_one_app_one_test_and_one_update(build):
    state = {
        **build,
        "attempt_id": "first",
        "pid": 7,
        "startup_state": "ready",
        "fast_test": {"test_run_id": "t", "status": "completed", "passed": False},
        "last_reload": {
            "reload_id": "r",
            "apply_method": "hotswap",
            "applied": True,
            "redefined_classes": ["X"],
        },
    }
    overview = project("java_status", state)
    assert set(overview) == {"ok", "app", "test", "last_reload"}
    assert overview["app"]["pid"] == 7
    assert overview["test"]["next_action"]["arguments"] == {"test_run_id": "t"}
    assert overview["last_reload"]["method"] == "hotswap"
    selected = project("java_status", state, attempt_id="first")
    assert selected == overview["app"]
    assert not {"test", "fast_test", "last_reload", "app"} & selected.keys()


def test_failure_trace_is_complete_once_even_after_brief_truncation():
    trace = "at shop.CartTest.calculate(CartTest.java:24)\n" + "stack frame\n" * 100
    failures = [
        {"test": "shop.CartTest.calculate", "message": "bad value", "trace": trace} for _ in range(5)
    ]
    raw = dict(
        test_run_id="t",
        ok=True,
        status="completed",
        passed=False,
        failed_test_count=5,
        failed_tests=failures,
    )
    brief = project("java_run_tests", raw, False)
    assert len(brief["failures"]) == 3 and brief["failures_truncated"]
    assert brief["next_action"]["arguments"] == {"test_run_id": "t", "detail": True}
    full = project("java_status", raw, test_run_id="t")
    assert full["failed"] == 5 and len(full["failures"]) == 5
    assert (
        full["failures"][0]["trace"] == trace and full["failures"][0]["location"] == "CartTest.java:24"
    )
    assert "failed_tests" not in full and "next_action" not in full


def test_control_and_log_results_do_not_copy_internal_snapshots(build):
    stopped = project("java_stop_app", {**build, "status": "stopped", "pid": 3})
    assert not stopped["running"] and not {"environment", "timing_ms", "generation"} & stopped.keys()
    cancelled = project(
        "java_cancel_tests", dict(test_run_id="t", status="cancel_requested", settled=False, noise=42)
    )
    assert not cancelled["settled"] and cancelled["next_action"]["arguments"] == {"test_run_id": "t"}
    assert "noise" not in cancelled
    for source in ("test", "build", "application"):
        logs = project(
            "java_logs",
            {
                "output": "a\nb\n",
                "lines": ["a\n", "b\n"],
                "has_more_before": True,
                "log_file": "one.log",
                "raw": "never",
            },
            source=source,
        )
        assert logs["output"] == "a\nb\n" and logs["truncated"] and logs["returned_lines"] == 2
        assert logs["log_file"] == "one.log" and not {"lines", "raw", "has_more_before"} & logs.keys()
    procs = project(
        "java_list_processes",
        {
            "source": "jps",
            "processes": [
                {
                    "pid": 42,
                    "main_class": "shop.A -Dsecret=test",
                    "runtime": "Java 17",
                    "jvm_args": "secret",
                }
            ],
        },
    )
    assert procs["processes"] == [{"pid": 42, "main_class": "shop.A", "runtime": "Java 17"}]


def test_unknown_outcome_and_cleanup_failures_survive_details():
    for flag in (False, True):
        result = project(
            "java_apply_changes",
            {
                "ok": False,
                "error_code": "HOT_SWAP_OUTCOME_UNKNOWN",
                "reload_id": "r",
                "applied": None,
                "diagnostic": {"summary": "may have run", "diagnostic_file": "summary.json"},
            },
            flag,
        )
        assert result["applied"] is None and not result["retryable"] and result["status"] == "unknown"
        assert result["diagnostic"]["diagnostic_file"] == "summary.json" and "next_action" not in result
        evaluation = project(
            "java_debugger",
            dict(
                ok=False,
                error_code="EVALUATION_OUTCOME_UNKNOWN",
                execution_completed=None,
                retryable=False,
                diagnostic={"stage": "evaluate"},
            ),
            flag,
            action="evaluate",
        )
        assert evaluation["execution_completed"] is None and evaluation["retryable"] is False
        assert evaluation["diagnostic"]["stage"] == "evaluate"
        cleaned = project(
            "java_debugger",
            {
                "ok": True,
                "clear_failures": [{"code": 13}],
                "verification_state": "partial",
                "warnings": ["not cleared"],
            },
            flag,
            action="cleanup",
        )
        assert (
            cleaned["clear_failures"]
            and cleaned["warnings"]
            and cleaned["verification_state"] == "partial"
        )


def test_debugger_preserves_the_inspection_without_transport_details():
    raw = {
        "ok": True,
        "suspension_id": "s",
        "variables": [{"value": None}],
        "complete": False,
        "skipped_variables": [{"reason": "optimized out"}],
        "frame": {"index": 0},
        "thread_id": 1124,
        "jdwp": {"request_id": 1},
        "generation": 9,
        "created_at": "internal",
    }
    detail = project("java_debugger", raw, action="variables", suspension_id="s")
    assert detail["variables"] == raw["variables"] and not detail["complete"]
    assert detail["frame"] == raw["frame"] and detail["skipped_variables"] == raw["skipped_variables"]
    assert not {"jdwp", "thread_id", "created_at", "generation"} & detail.keys()
    assert "frame" not in project("java_debugger", raw, False, action="variables", suspension_id="s")


def test_configuration_detail_only_includes_saved_values_and_sources(tmp_path, monkeypatch):
    from jolink_runtime.launch import project_config

    monkeypatch.setattr(project_config, "jolink_cache_root", lambda: tmp_path / "cache")
    config = project_config.ProjectSettings()
    args = {
        "project_path": str(tmp_path),
        "scope": "session",
        "ready_port": 8080,
        "main_class": "example.A",
        "vm_args": ["-Dpassword=not-public"],
    }
    req = Request("java_project_config", {**args, "detail": True})
    detail = req.prepare(config, None)
    assert detail["config"] == {"ready_port": 8080, "main_class": "example.A"}
    assert set(detail["sources"].values()) == {"session"}
    assert "password" not in json.dumps(detail)


def test_launch_and_reload_use_the_same_backend_and_do_not_repeat_module_lists(build):
    regular = project("java_start_app", build)
    restarted = project(
        "java_restart_app",
        {
            "ok": True,
            "apply_method": "restart",
            "applied": True,
            "fast_update": {"strategy": "jdt_incremental", "build_system": "maven", "available": True},
        },
    )
    assert restarted["environment"]["backend"] == regular["environment"]["backend"] == "jdt"
    assert regular["environment"]["module_count"] == 2000
    assert "modules" not in regular["environment"]


def test_compiler_and_native_diagnostics_keep_location_task_and_archived_log_once(build):
    errors = [{"resource": "Demo.java", "line": 2, "message": "name cannot be resolved"}] * 8
    build["compile_details"]["jdt_failure"] = {"diagnostics": errors, "error_code": "JDT_COMPILE_FAILED"}
    build.update(
        ok=False,
        status="failed",
        test_run_id="t",
        error_code="JDT_COMPILE_FAILED",
        diagnostics=errors,
        error_count=8,
        native_failure={"gradle_task": ":compileJava", "return_code": 1},
        diagnostic={
            "summary": "Both failed",
            "diagnostic_file": "archive.json",
            "native_failure": {
                "first_errors": ["javac error"],
                "return_code": 1,
                "tail": ["build failed"],
            },
        },
    )
    detail = project("java_run_tests", build)
    assert detail["diagnostics"] == errors and "jdt_failure" not in detail
    assert "native_failure" not in detail
    assert detail["diagnostic"]["native_failure"] == {
        "first_errors": ["javac error"],
        "return_code": 1,
        "gradle_task": ":compileJava",
        "tail": ["build failed"],
    }
    assert detail["diagnostic"]["diagnostic_file"] == "archive.json"
    assert detail["environment"]["worker_java"]["major"] == 21
    brief = project("java_run_tests", build, False)
    assert brief["error_count"] == 8 and len(brief["diagnostics"]) == 5
    assert brief["next_action"]["arguments"] == {"test_run_id": "t", "detail": True}


def test_recovered_backend_stays_successful_without_replaying_the_old_failed_build(build):
    first = {"resource": "A.java", "message": "first error"}
    build["compile_details"].update(
        backend="maven_native",
        fallback_file="report.json",
        jdt_failure={
            "error_code": "JDT_COMPILE_FAILED",
            "error_count": 300,
            "diagnostics": [first] * 300,
        },
    )
    result = project(
        "java_run_tests", {**build, "status": "completed", "passed": True, "test_run_id": "test_1"}
    )
    assert result["ok"] and result["passed"] and "diagnostic" not in result
    assert result["jdt_failure"]["first_error"] == first and result["jdt_failure"]["error_count"] == 300
    assert "diagnostics" not in result["jdt_failure"] and result["fallback_file"] == "report.json"
