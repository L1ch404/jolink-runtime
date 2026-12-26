"""Bounded V2 responses. Project evidence, never rerun an operation to expand it."""

from __future__ import annotations

import re

from ..diagnostics.report import environment_summary
from ..launch.application_wait import DIRECT_WAIT_NEXT_STEP, WAIT_NEXT_STEP
from .requests import START, RUN, COMPILE, STOP, APPLY, RESTART

_PENDING = {"starting", "bootstrapping", "compiling", "running", "cancel_requested"}
_EVIDENCE = (
    "error",
    "error_code",
    "retryable",
    "diagnostic",
    "warnings",
    "cleanup_settled",
    "error_count",
    "diagnostics",
    "diagnostics_truncated",
    "failure_type",
    "exit_code",
    "ready_port",
    "skipped_compiler_checks",
    "skipped_build_steps",
    "not_applied_test_settings",
    "jdwp_error_code",
    "jdwp_error_name",
    "jdwp_error_reason",
    "runtime_preparation",
    "post_apply_state",
    "restart_reason",
    "deferred_class_count",
    "stale_breakpoint_ids",
    "source_rewrite",
    "argument",
    "validation_rule",
    "issues",
    "deferred",
)


def take(data, *names):
    return {k: data[k] for k in names if k in data and data[k] is not None}


def query(**kwargs):
    return {"tool": "java_status", "arguments": kwargs}


def pending(data, **ids):
    data["suggested_next_step"] = WAIT_NEXT_STEP if ids else DIRECT_WAIT_NEXT_STEP
    data["next_action"] = query(**ids)
    return data


def missing(key):
    return {
        "ok": False,
        "error_code": key.upper() + "_NOT_FOUND",
        "argument": key + "_id",
        "error": "The requested operation is not retained in this session.",
    }


def _details(data, request):
    """Select public evidence once; workspace internals stay in the runtime."""
    failure = data.get("launch_error") or {}
    details = failure.get("compile_details") or data.get("compile_details") or {}
    result = {}
    if request.config:
        result["config"] = request.config
        if sources := {k: v for k, v in request.sources.items() if k in request.config}:
            result["sources"] = sources

    environment = take(
        details,
        "probe_cache_reused",
        "cache_reason",
        "workspace_reused",
        "workspace_reason",
        "source_mirror_reused",
    )
    update = data.get("fast_update") or {}
    if backend := data.get("compile_backend") or details.get("backend") or update.get("strategy"):
        environment["backend"] = "jdt" if backend == "jdt_incremental" else backend
    if data.get("probe_cache_reused") is not None:
        environment["probe_cache_reused"] = data["probe_cache_reused"]
    if kind := data.get("build_kind") or data.get("jdt_bootstrap_build_kind"):
        environment["build_kind"] = kind
    if checks := details.get("lombok"):
        environment["lombok"] = take(checks, "project_versions", "agent_version", "warning", "warnings")
    if reasons := data.get("compile_backend_reasons"):
        environment["backend_reasons"] = reasons
    # Use the same target/compiler and JVM facts as archived diagnostics.
    env = environment_summary(details)
    if modules := details.get("environment", {}).get("modules"):
        environment["module_count"] = len(modules)
    environment.update(take(update, "build_system", "offline"))
    failed = bool(failure) or data.get("ok") is False
    if not failed:
        env.pop("worker_java", None)
    if not (failure.get("diagnostic") or data.get("diagnostic") or {}).get("environment"):
        environment.update(env)
    if environment:
        result["environment"] = environment

    stages = details.get("timing_ms") or {}
    times = (
        dict(stages)
        if failed
        else take(stages, "probe", "jdt_compile", "native_compile", "native_fallback", "publish_main")
    )
    for key in (
        "bootstrap",
        "freshness",
        "source_scan",
        "compile",
        "publish_main",
        "runner",
        "test",
        "apply",
        "post_test",
    ):
        if (value := data.get(key + "_ms")) is not None:
            times[key] = value
    if bootstrap := (data.get("product_timing_ms") or {}).get("jdt_bootstrap"):
        times["bootstrap"] = round(bootstrap, 2)
    if times:
        result["timing_ms"] = times
    if fallback := details.get("jdt_failure"):
        # A recovered cold failure can have many diagnostics. Its archive already holds them.
        if not failed:
            result["jdt_failure"] = take(fallback, "error_code", "message", "error_count", "lombok")
            if errors := fallback.get("diagnostics"):
                result["jdt_failure"]["first_error"] = errors[0]
        elif not fallback.get("diagnostics") or fallback["diagnostics"] != (failure or data).get(
            "diagnostics"
        ):
            result["jdt_failure"] = fallback
    result.update(take(details, "fallback_file"))
    return result


# Facts available only on specific failures, not a copy of every internal field.
_FAILURE_FIELDS = (
    "return_code",
    "error_type",
    "cause_type",
    "message",
    "reason",
    "cause",
    "native_failure",
    "jdt_failure",
    "maven_error_code",
    "gradle_error_code",
    "bootstrap_log_tail",
    "build_log_tail",
    "log_tail",
    "compile_log",
    "log_file",
    "diagnostic_file",
    "fallback_file",
    "report_file",
    "gradle_stage",
    "gradle_reason",
    "gradle_task",
    "gradle_dependency",
    "gradle_plugin",
    "gradle_timing_ms",
    "module",
    "module_root",
    "project_path",
    "build_system",
    "lombok_artifacts",
    "lombok",
    "candidates",
    "candidate_modules",
    "test_task_candidates",
    "expected",
    "actual",
    "conflicting_fields",
    "unresolved_argument_count",
    "working_compile_state",
    "main_compile_ok",
    "test_compile_ok",
    "test_execution_ids",
    "post_apply_error_type",
    "source_file",
    "resource",
    "line",
    "column",
    "stderr",
    "stdout",
    "stack_trace",
)


def evidence(data, request):
    fields = take(data, *_EVIDENCE)
    if request.detail and (data.get("ok") is False or data.get("error_code")):
        fields.update(take(data, *_FAILURE_FIELDS))
        fields.update({k: v for k, v in data.items() if k.startswith("unsupported_")})
    if data.get("error_code") and data.get("message"):
        fields.setdefault("error", data["message"])
    if not request.detail:
        if fields.get("diagnostics"):
            fields["diagnostics"] = fields["diagnostics"][:5]
            if len(data["diagnostics"]) > 5:
                fields["diagnostics_truncated"] = True
        if diagnostic := fields.get("diagnostic"):
            # Keep the two compilers' first errors and the permanent archive pointer.
            fields["diagnostic"] = dict(diagnostic)
            for key in ("native_failure", "runner", "probe"):
                if isinstance(diagnostic.get(key), dict):
                    fields["diagnostic"][key] = {k: v for k, v in diagnostic[key].items() if k != "tail"}
    if fields.get("native_failure") and (diagnostic := fields.get("diagnostic")):
        fields["diagnostic"] = {
            **diagnostic,
            "native_failure": {**fields.pop("native_failure"), **diagnostic.get("native_failure", {})},
        }
    if fields.get("message") == fields.get("error"):
        fields.pop("message", None)
    if step := data.get("suggested_next_step"):
        fields["suggested_next_step"] = step
    target = RUN if request.name == RUN or data.get("test_run_id") else START
    for key, field, tool in (
        ("candidate_modules", "project_path", COMPILE if data.get("compile_scope") else target),
        ("test_task_candidates", "gradle_test_task", "java_project_config" if data.get("compile_scope") else RUN),
        ("candidates", "launch_name", START),
    ):
        if candidates := data.get(key):
            fields["issues"] = [
                dict(
                    tool=tool,
                    field=field,
                    reason="ambiguous",
                    expected="Choose one candidate.",
                    candidates=[
                        dict(c, value=c.get("launch_name")) if isinstance(c, dict) else {"value": c}
                        for c in candidates
                    ],
                )
            ]
            fields.update(take(data, "conflicting_fields"))
    return fields


def _failure(failure):
    item = take(failure, "test", "exception", "message", "location")
    trace = str(failure.get("trace") or "")
    # The first frame is often Assert.java, not the project's failing assertion.
    for source, line in re.findall(r"\(([\w$]+)\.java:(\d+)\)", trace):
        if re.search(r"(?<![\w$])" + re.escape(source) + r"(?!\w)", str(item.get("test", ""))):
            item.setdefault("location", f"{source}.java:{line}")
            break
    if not item.get("message") and trace:
        item["message"] = trace.splitlines()[0]
    if item.get("message"):
        item["message"] = item["message"][:500]
    return item


def test_result(data, request):
    result = {
        "ok": data.get("ok", True),
        **take(data, "status", "test_run_id", "compile_id", "passed", "tests", "test_task"),
        **evidence(data, request),
    }
    if data.get("error_code") in {"COMPILE_ALREADY_RUNNING", "TEST_ALREADY_RUNNING"}:
        result["next_action"] = query(**take(result, "compile_id", "test_run_id"))
        result["suggested_next_step"] = "This request did not start. Wait for the active operation before retrying."
        return result
    for key, field in (
        ("total_ms", "elapsed_ms"),
        ("failed_test_count", "failed"),
        ("skipped_count", "skipped"),
        ("failed_container_count", "failed_containers"),
        ("compiled_source_count", "compiled"),
    ):
        if data.get(key) is not None:
            result[field] = data[key]
    if data.get("failed_tests"):
        failures = data["failed_tests"]
        result["failures"] = (
            [{**_failure(f), **f} for f in failures]
            if request.detail
            else [_failure(f) for f in failures[:3]]
        )
        if len(result["failures"]) < len(failures) or data.get("failed_tests_truncated"):
            result["failures_truncated"] = True
    if "failed" not in result and data.get("failed_count") is not None:
        result["failed"] = data["failed_count"]
    if request.detail:
        if request.name != "java_cancel_tests":
            result.update(_details(data, request))
        result.update(take(data, "framework", "passed_count", "settled"))
        if len(data.get("test_execution_ids") or ()) > 1:
            result["test_execution_ids"] = data["test_execution_ids"]
        for key in ("source_changes_pending", "build_world_changes_pending", "cancel_requested"):
            if data.get(key):
                result[key] = True
    if scope := data.get("compile_scope"):
        result["scope"] = scope
        result.pop("passed", None)
        result["compile_id"] = result.pop("test_run_id")
    if result.get("status") in _PENDING and result["ok"]:
        result["stage"] = result["status"]
        if result["status"] != "cancel_requested":
            result["status"] = "running"
        return pending(result, **take(result, "compile_id", "test_run_id"))
    if (
        result.get("diagnostics_truncated")
        or result.get("failures_truncated")
        or data.get("error_count")
        and not data.get("diagnostics")
    ) and not request.detail:
        result["next_action"] = query(**take(result, "compile_id", "test_run_id"), detail=True)
    return result


def application(data, request):
    failure = data.get("launch_error") or {}
    status = data.get("status")
    phase = data.get("launch_phase")
    method = data.get("apply_method")
    failed = (
        (not data.get("ok", True) or phase == "failed")
        and status != "cancelled"
        and not (request.name == STOP and data.get("ok", True))
    )
    result = {
        "ok": False if failed else data.get("ok", True),
        **take(
            data,
            "pid",
            "attempt_id",
            "reload_id",
            "running",
            "startup_state",
            "framework_state_refreshed",
            "verification_state",
        ),
        **evidence(data, request),
        **(evidence(failure, request) if failed else {}),
    }
    if request.detail:
        result.update(
            take(
                data,
                "previous_startup_ms",
                "process_state",
                "launch_phase",
                "debug_state",
                "ownership",
                "jdwp_port",
                "main_class",
                "compile_ready",
                "stage",
                "fallback_file",
                "restart_required",
                "breakpoint_refresh_state",
                "code_revision",
                "startup_wait_timed_out",
            )
        )
        if request.name != STOP:
            result.update(_details(data, request))
            if "main_class" in request.config:
                result.pop("main_class", None)
        for key in ("redefined_classes", "deferred_classes"):
            if key in data:
                result[key] = data[key][:20]
                if len(data[key]) > 20:
                    result[key + "_truncated"] = True
    if method:
        result["method"] = method
        if method == "hotswap":
            result["framework_state_refreshed"] = False
    if data.get("waiting_for"):
        result.update(take(data, "stage", "waiting_for"))
    if "applied" in data:
        result["applied"] = data["applied"]
    if data.get("compiled_source_count") is not None:
        result["compiled"] = data["compiled_source_count"]
    if data.get("total_ms") is not None:
        result["elapsed_ms"] = data["total_ms"]
    if data.get("startup_state") == "ready":
        port = (data.get("readiness") or {}).get("port")
        if port:
            result["ready_port"] = port
        if data.get("startup_elapsed_ms") is not None:
            result["startup_ms"] = data["startup_elapsed_ms"]
    if request.name == STOP and result["ok"]:
        result.update(status="already_stopped" if status == "not_running" else "stopped", running=False)
    elif status == "cancelled":
        result["status"] = status
    elif not result["ok"] or phase == "failed":
        result.update(ok=False, status="failed")

        if result.get("error_code") == "HOT_SWAP_OUTCOME_UNKNOWN":
            result.update(applied=None, status="unknown", retryable=False)
    elif status == "no_changes":
        result.update(status=status, applied=False)
    elif status == "completed" or phase == "completed":
        result.update(
            status="completed",
            running=False,
            **take(data, "log_file", "output", "output_tail", "output_truncated", "output_unavailable"),
        )
    elif phase in ("idle", "cancelled", "stopped") and not data.get("running"):
        result.update(status=phase, running=False)
    elif data.get("reload_id") and data.get("applied") is None:
        result.update(status="updating", **take(data, "previous_startup_ms"))
        return pending(result, reload_id=data["reload_id"])
    elif (
        status == "starting"
        or data.get("startup_state") == "starting"
        or (phase and phase not in ("runtime_active", "idle", "stopped"))
    ):
        result.update(status="starting", **take(data, "previous_startup_ms"))
        return pending(result, **take(data, "attempt_id"))
    elif method in ("class_output", "hotswap"):
        result["status"] = "applied"
    elif method == "restart" or status == "restarted":
        result["status"] = "restarted"
    else:
        result["status"] = data.get("startup_state") or status or phase or "idle"
    return result


def observe(data, request):
    args = request.args
    if "attempt_id" in args:
        if data.get("attempt_id") != args["attempt_id"]:
            return missing("attempt")
        return application(data, request)
    if not data.get("ok", True):
        return data
    app = application(data, request)
    test = data.get("fast_test") or {}
    summary = test_result(test, request) if test.get("test_run_id") else None
    if (
        summary
        and summary.get("status") == "completed"
        and summary.get("passed") is False
        and not summary.get("failures")
    ):
        summary["next_action"] = query(test_run_id=summary["test_run_id"])
    result = {
        "ok": True,
        "app": app,
        **take(data, "active_operation", "debug_state", "suspension_id", "runtime_preparation"),
    }
    if summary:
        result["compile" if "compile_id" in summary else "test"] = summary
    if last := data.get("last_reload"):
        result["last_reload"] = application(last, request)
    return result


def present(data, request):
    name = request.name
    if name in (RUN, COMPILE, "java_cancel_tests") or (name == "java_status" and ("test_run_id" in request.args or "compile_id" in request.args)):
        return test_result(data, request)
    if name == "java_status":
        return observe(data, request)
    if name in (START, RESTART, APPLY, STOP):
        return application(data, request)
    if name == "java_list_processes":
        if data.get("ok") is False:
            return data
        # Process discovery may fall back to ps. Never return a raw JVM command.
        rows = []
        for proc in data.get("processes", ()):
            item = take(proc, "pid")
            main = str(proc.get("main_class", "")).split()
            if main and not main[0].startswith("-"):
                item["main_class"] = main[0]
            if request.detail:
                item.update(take(proc, "runtime"))
            rows.append(item)
        result = {"ok": True, "processes": rows, "count": len(rows)}
        if request.detail:
            result.update(take(data, "source"))
        return result
    if name == "java_logs":
        if data.get("ok") is False:
            return data
        source = request.args.get("source", "application")
        result = {"ok": True, "source": source}
        result.update(take(data, "test_run_id", "output_unavailable"))
        result["output"] = data.get("output", "".join(data.get("lines", ())))
        result["truncated"] = bool(
            data.get("truncated") or data.get("has_more_before") or data.get("output_truncated")
        )
        if request.detail:
            result.update(
                take(
                    data,
                    "log_files",
                    "log_file",
                    "encoding",
                    "returned_bytes",
                    "growth_state",
                    "new_bytes_since_previous_read",
                )
            )
            result["returned_lines"] = len(result["output"].splitlines())
        return result
    if name == "java_debugger":
        return _debugger(data, request)
    return data


_DEBUG_FIELDS = """
    ok status pid running ownership jdwp_port main_class debug_state process_state
    suspension_id valid_while_suspended breakpoint_id matched_class source_file line method
    exception_id request_id exception_class caught uncaught exceptions remaining cleared_ids failed
    event_kind exception catch_location thread location threads frames count thread_count frame_count
    variable_count variables observation_state complete partial skipped_variables skipped_variable_count
    getvalues_error result execution_completed value_state elapsed_ms compile_reused
    wait_mode wait_handle wait_phase armed_breakpoint_ids armed_exception_ids result_ready expires_at
    timeout_seconds http_trigger http_trigger_sent invalidated_suspension_id resume_scope resumed
    resumed_active_suspension emergency_vm_resume cleared_breakpoint_ids cleared_exception_ids
    clear_failures verification_state warnings diagnostic next_action suggested_next_step truncated retryable
""".split()


def _debugger(data, request):
    # Keep inspected values and event identity. Transport bookkeeping isn't a result.
    if data.get("ok") is False:
        result = dict(data)
    else:
        result = take(data, *_DEBUG_FIELDS)
        if "breakpoints" in data:
            result["breakpoints"] = [
                take(
                    bp,
                    "breakpoint_id",
                    "matched_class",
                    "line",
                    "method",
                    "source_file",
                    "stale",
                    "stale_reason",
                )
                for bp in data["breakpoints"]
            ]
        if "value" in data:
            result["value"] = data["value"]
        if request.detail:
            result.update(
                take(
                    data,
                    "frame",
                    "timing_ms",
                    "is_proxy",
                    "proxy_type",
                    "method_signature",
                    "suspend_policy",
                    "suspend_policy_name",
                    "armed",
                    "drained_events",
                    "verification",
                    "jvm",
                )
            )
            if "compile_ms" in data:
                result["timing_ms"] = {"compile": data["compile_ms"]}
    if result.get("next_action") == "status":
        result["next_action"] = query()
    elif result.get("next_action") == "logs":
        result["next_action"] = {"tool": "java_logs", "arguments": {}}
    if isinstance(location := result.get("location"), dict):
        result.update(take(location, "line"))
        if location.get("class"):
            result["class_name"] = location["class"]
        if not request.detail and result.get("class_name") and "line" in result:
            result.pop("location")
    if "request_id" in result:
        result["exception_id"] = result.pop("request_id")
    if "exceptions" in result:
        result["exceptions"] = [dict(item) for item in result["exceptions"]]
        for item in result["exceptions"]:
            if "request_id" in item:
                item["exception_id"] = item.pop("request_id")
    if required := data.get("required_next_action"):
        result["required_next_action"] = {"tool": request.name, "arguments": required}
    if isinstance(data.get("suggested_next_actions"), dict):
        result["suggested_next_actions"] = [
            {"tool": request.name, "arguments": a} for a in data["suggested_next_actions"].values()
        ]
    return result
