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
        "suggested_next_step": "The operation may have taken effect. Check its state before retrying.",
        "diagnostic": event(operation, "mcp_dispatch", "MCP_DISPATCH_FAILED", summary,
                            category="jolink", facts={"frames": frames[-10:]}, error_type=kind, retryable=False),
    }


_CORRECTIONS = {
    "EVALUATION_COMPILE_FAILED": "The expression did not compile in the selected frame.",
    "EVALUATION_EXCEPTION": "The expression threw an exception in the application.",
    "NO_ACTIVE_SUSPENSION": "No active debug suspension.",
    "CLASS_NOT_FOUND": "No loaded class matched the breakpoint selector.",
    "AMBIGUOUS_CLASS_MATCH": "Multiple loaded classes matched the breakpoint selector.",
    "NO_EXECUTABLE_LOCATION_AT_LINE": "The loaded class has no executable location at the requested line.",
    "EXCEPTION_CLASS_NOT_LOADED": "The exception class is not loaded in the target JVM.",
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
        correction = payload["error"] + "."
    if unknown:
        summary = "The JVM did not confirm evaluation. The expression may have run; do not retry automatically."
        payload = {**payload, "retryable": False}
    elif action == "attach":
        summary = "Could not attach to the target JVM over JDWP."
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
