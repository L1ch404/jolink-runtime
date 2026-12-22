"""Debugger and MCP boundary evidence. Never persist an expression, value or tool arguments."""
from __future__ import annotations

import logging
from pathlib import Path

from ..launch import JavaToolchainCandidate, LaunchErrorCode
from .report import event


def explicit_jdk_failure(tool, arguments):
    """Check only caller-supplied homes, before starting a task or stopping a JVM."""
    build_key = "build_java_home"
    if tool == "java_fast_test" and build_key not in arguments:
        build_key = "java_home"
    for key in ("build_java_home", "java_home"):
        if key not in arguments:
            continue
        value = arguments[key]
        required = "java and javac" if key == build_key else "java"
        try:
            jdk = JavaToolchainCandidate.from_home(Path(value).expanduser(), key)
            if value.strip() and jdk.has_runtime and (key != build_key or jdk.has_compiler):
                continue
        except (OSError, RuntimeError, ValueError):
            pass  # Unresolvable home, e.g. ~unknown or a symlink loop.
        code = LaunchErrorCode.JAVA_TOOLCHAIN_NOT_FOUND
        summary = f"{key} must point to a Java home containing {required} in bin."
        return {
            "ok": False, "error_code": code, "argument": key, "error": f"{summary} Got: {value}",
            "retryable": True, "suggested_next_step": f"Correct {key} or omit it to use the default selection.",
            "diagnostic": event(tool, "toolchain", code, summary, category="environment", archive=False),
        }
    return None


def dispatch_failure(error, operation="mcp"):
    # Include our call sites, not arbitrary exception text, source lines, locals or paths.
    frames = []
    tb = error.__traceback__
    while tb:
        frame = tb.tb_frame
        module = frame.f_globals.get("__name__", "")
        if module.startswith("jolink_runtime."):
            frames.append(f"{module}:{frame.f_code.co_name}:{tb.tb_lineno}")
        tb = tb.tb_next
    kind = type(error).__name__
    summary = f"{kind} in {operation}."
    if frames:
        summary += " " + frames[-1]
    logging.getLogger(__name__).error("mcp.dispatch.failed %s", summary)
    return {
        "ok": False, "error_code": "MCP_DISPATCH_FAILED", "error": summary, "retryable": False,
        "suggested_next_step": "Check the current operation state before retrying. Keep the diagnostic for an issue.",
        "diagnostic": event(operation, "mcp_dispatch", "MCP_DISPATCH_FAILED", summary,
                            category="jolink", facts={"frames": frames[-10:]}, error_type=kind, retryable=False),
    }


_BREAKPOINT = "Check the loaded class and executable line in this JVM before setting the breakpoint."
_CORRECTIONS = {
    "EVALUATION_COMPILE_FAILED": "Correct the expression using the selected frame and compiler diagnostics.",
    "EVALUATION_EXCEPTION": "The expression threw an exception in the application. Inspect it before evaluating again.",
    "NO_ACTIVE_SUSPENSION": "No live suspension. Wait for a breakpoint or exception before inspecting a frame.",
    "CLASS_NOT_FOUND": _BREAKPOINT,
    "AMBIGUOUS_CLASS_MATCH": _BREAKPOINT,
    "NO_EXECUTABLE_LOCATION_AT_LINE": _BREAKPOINT,
    "EXCEPTION_CLASS_NOT_LOADED": "Check the exception type and wait until its class is loaded.",
    "ACTIVE_SUSPENSION_EXISTS": "Inspect or resume the current suspension first.",
    "ACTIVE_DEBUG_REQUESTS_REMAIN": "Inspect or clear existing debug requests before continuing.",
}


def debugger_failure(action, payload):
    """Do not archive routine corrections or observation timeouts."""
    code = str(payload.get("error_code") or "").upper()
    if payload.get("diagnostic") or code in {
        "INVALID_ARGUMENT", "INVALID_WAIT_ARGUMENTS", "ACTIVE_WAITER_EXISTS", "WAIT_CANCELLED",
        "WAIT_HANDLE_NOT_FOUND", "WAIT_HANDLE_IN_USE", "WAIT_TIMEOUT", "SERVER_SHUTTING_DOWN",
        "RUNTIME_ALREADY_RUNNING", "APPLICATION_NOT_READY",
    }:
        return payload
    unknown = code == "EVALUATION_OUTCOME_UNKNOWN"
    correction = _CORRECTIONS.get(code)
    if not code and payload.get("error") in {"No application running", "No breakpoints set"}:
        correction = payload["error"] + ". Check the current application and debug state."
    if unknown:
        summary = "The JVM did not confirm evaluation. The expression may have run; do not retry automatically."
        payload = {**payload, "retryable": False}
    elif action == "attach":
        summary = "Could not attach to the JVM. Verify the running process and its local JDWP port."
    else:
        summary = correction or (f"Debugger {action} failed" + (f" ({code})." if code else "."))
    fields = {k: payload[k] for k in ("retryable", "execution_completed", "valid_while_suspended",
                                      "debug_state", "jdwp_error_code", "jdwp_error_name",
                                      "jdwp_error_reason", "cause_type") if k in payload}
    operation = "java_application" if action in {"attach", "detach"} else "java_debugger"
    diagnostic = event(operation, "evaluate" if action == "evaluate" else "debugger",
                       code or "DEBUGGER_FAILED", summary, action=action, archive=not correction,
                       category="request" if correction and code != "EVALUATION_EXCEPTION" else "unknown",
                       outcome="unknown" if unknown else "failed", **fields)
    return {**payload, "diagnostic": diagnostic}
