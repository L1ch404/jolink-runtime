"""One evidence collector per operation. Queries only project a finished report."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from . import store
from .logs import excerpt, redact_line

_current = ContextVar("operation_evidence", default=None)
_log = logging.getLogger(__name__)


@contextmanager
def operation(kind, operation_id):
    evidence = Evidence(kind, operation_id)
    token = _current.set(evidence)
    try:
        yield evidence
    finally:
        _current.reset(token)


def process_output(result, offset):
    """Track the exact invocation, including when several subprocesses append to one log."""
    evidence = _current.get()
    if evidence is not None:
        evidence.process = (result, offset)


def application_log(path):
    evidence = _current.get()
    if evidence is not None:
        evidence.app_log = path


def direct_exit(path, message, exit_code):
    """Direct jar/classpath launches have a console log but no project attempt."""
    evidence = Evidence("application", Path(path).stem if path else "jvm")
    evidence.app_log = path
    data = {"exit_code": exit_code} if exit_code is not None else {}
    evidence.attach(data, code="JVM_START_FAILED", message=message)
    return data


def worker_failed(path):
    """The JDT session removes its workspace on startup failure."""
    evidence = _current.get()
    if evidence is not None:
        try:
            evidence.worker_log = excerpt(path, encoding="utf-8")
        except OSError:
            pass


def recovered(details, failure):
    # Called only on the actual transition, never on replay of a cached backend choice.
    evidence = _current.get()
    if evidence is not None:
        evidence.attach({"error_code": failure["error_code"], "error": failure["message"]},
                        details, recovered=True)


def brief(diagnostic):
    """Keep polling small, including if the same failure is observed repeatedly."""
    return {k: diagnostic[k] for k in ("stage", "category", "outcome", "summary", "first_error", "last_output",
                                       "retryable", "suggested_next_step", "diagnostic_file")
            if k in diagnostic}


def _publish(kind, operation_id, outcome, code, diagnostic, facts, logs):
    """The caller selects evidence. Never serialize a whole MCP request or response."""
    snapshot = {"operation": kind, "outcome": outcome, "error_code": code,
                "diagnostic": diagnostic, **facts}
    if operation_id:
        snapshot["operation_id"] = operation_id
    try:
        return store.save(operation_id or kind, snapshot, logs)
    except Exception:
        _log.warning("Could not store %s evidence", kind, exc_info=True)
        return None


def event(kind, stage, code, summary, *, operation_id=None, category="unknown",
          outcome="failed", archive=True, facts=None, **fields):
    """For operations without build logs; fields must be safe for both MCP and disk."""
    diagnostic = {"stage": stage, "category": category, "outcome": outcome,
                  "summary": summary, **fields}
    if archive:
        index = _publish(kind, operation_id, outcome, code, diagnostic, facts or {}, {})
        if index:
            diagnostic["diagnostic_file"] = str(index)
    return diagnostic


def update_result(evidence, data, details):
    """Retain the outcome of the JVM command, distinct from any replacement launch."""
    code = data.get("error_code")
    if code == "HOT_SWAP_OUTCOME_UNKNOWN":
        outcome, stage = "unknown", "hotswap"
        summary = "The JVM did not confirm HotSwap. The new code may already be active."
    elif data.get("post_apply_state") == "incomplete":
        code, outcome, stage = "POST_APPLY_INCOMPLETE", "applied", "post_apply"
        summary = "The update was applied, but post-update bookkeeping failed. Verify behavior before retrying."
    elif data.get("reason_code") == "HOT_SWAP_REJECTED" or (
            data.get("restart_reason") == "HOT_SWAP_REJECTED" and data.get("applied")):
        code, stage = "HOT_SWAP_REJECTED", "hotswap"
        outcome = "recovered" if data.get("applied") else "rejected"
        summary = ("JVM rejected HotSwap; the change was applied by restart." if data.get("applied")
                   else "JVM rejected HotSwap. The change was not applied.")
    else:
        return False
    facts = {k: data[k] for k in ("attempt_id", "apply_method", "jdwp_error_code", "jdwp_error_name",
                                  "jdwp_error_reason", "cause_type",
                                  "post_apply_error_type", "compile_ms", "total_ms") if k in data}
    diagnostic = event(evidence.kind, stage, code, summary, operation_id=evidence.id, outcome=outcome,
                       facts={**facts, "compile_details": details or {}},
                       applied=data.get("applied"), retryable=False)
    if outcome == "recovered":
        if "diagnostic_file" in diagnostic:
            data["fallback_file"] = diagnostic["diagnostic_file"]
    else:
        data["diagnostic"] = diagnostic
    return True


def _classify(code, data):
    if code.startswith(("JVM_", "APPLICATION_")) or code == "READY_PORT_ALREADY_IN_USE":
        return "app_launch", "environment" if code == "READY_PORT_ALREADY_IN_USE" else "unknown"
    if code.startswith(("TEST_RUNNER_", "TEST_PROCESS_")) or code in {"TEST_TIMEOUT", "TEST_OUTPUT_LIMIT_EXCEEDED"}:
        return "test_runner", "unknown"
    if code.startswith(("JDT_WORKER", "JDT_CANDIDATE", "JDT_BUILD_ABORTED", "LOMBOK_AGENT")):
        return "worker", "unknown"
    if code in {"JAVA_TOOLCHAIN_NOT_FOUND", "FAST_TEST_BUILD_JDK_UNAVAILABLE", "MAVEN_NOT_FOUND",
                "TEST_JDK_TOOLCHAIN_UNAVAILABLE", "GRADLE_JAVA_TOOLCHAIN_UNAVAILABLE"}:
        return "toolchain", "environment"
    if code in {"FAST_TEST_FAILED", "LAUNCH_WORKER_FAILED", "RELOAD_BACKGROUND_FAILED"}:
        return "internal", "jolink"
    if code.startswith("JDT_"):
        return "jdt_compile", "unknown"
    if data.get("gradle_reason") in {"network_timeout", "unknown_host", "tls_failure",
            "offline_cache_miss", "repository_access_denied", "repository_credentials_missing"}:
        return "probe", "environment"
    return "probe", "unknown"


def environment_summary(details):
    env = details.get("environment", {})
    result = {name: {k: value[k] for k in ("major", "source", "started", "required_minimum") if k in value}
              for name, value in env.items() if name in
              ("build_jdk", "build_jvm", "worker_java", "test_jvm", "application_jvm")}
    for name in ("main", "test"):
        if name in env:
            result[name] = {k: v for k, v in env[name].items() if k not in ("compiler_home", "target_java_home")}
    return result


class Evidence:
    process = app_log = worker_log = None

    def __init__(self, kind, operation_id):
        self.kind = kind
        self.id = operation_id

    def attach(self, data, details=None, *, recovered=False, runner_log=None, code=None, message=None):
        """Best effort: collecting evidence must never change the operation's outcome."""
        try:
            self._attach(data, data.get("compile_details") or details or {}, recovered, runner_log,
                         str(code or data.get("error_code") or ""), message)
        except Exception:
            _log.warning("Diagnostic unavailable for %s", self.id, exc_info=True)

    def _attach(self, data, details, recovered, runner_log, code, message):
        if worker := data.get("worker_java"):
            # The preparation future is shared; never mix one project's JDK into another's report.
            details.setdefault("environment", {})["worker_java"] = worker
            if diagnostic := data.get("diagnostic"):
                data["diagnostic"] = {**diagnostic, "environment": environment_summary(details)}
        if not code or code.endswith("CANCELLED") or data.get("diagnostic"):
            return
        # Editable Java errors already have located diagnostics; no archive on each typo.
        if not recovered and not data.get("native_failure") and code in {
            "JDT_COMPILE_FAILED", "JDT_FULL_COMPILE_FAILED", "COMPILE_STATE_INVALID",
            "JDT_TEST_COMPILE_FAILED", "JDT_TEST_FULL_COMPILE_FAILED",
            "JDT_STARTUP_COMPILE_FAILED", "FAST_TEST_COMPILE_STATE_INVALID",
        }:
            return
        if code in {"INVALID_ARGUMENT", "INVALID_TEST_SELECTOR", "TEST_SELECTION_EMPTY",
                    "AMBIGUOUS_BUILD_MODULE", "BUILD_SYSTEM_AMBIGUOUS", "GRADLE_TEST_TASK_AMBIGUOUS"}:
            return
        stage, category = _classify(code, data)
        native = data.get("native_failure")
        path = encoding = None
        offset = 0
        name = "build.log"
        rc = data.get("return_code", data.get("exit_code"))
        if recovered:
            stage = "native_fallback"
        elif native or data.get("compile_log"):
            stage = "native_fallback" if native else "native_compile"
            path = data.get("compile_log")
            name = "gradle-compile.log" if (native or data)["error_code"].startswith("GRADLE") else "maven-compile.log"
            rc = (native or data).get("return_code")
        elif stage == "app_launch":
            path, name = self.app_log, "application.log"
        elif stage == "test_runner" and runner_log:
            path, name, encoding = runner_log.path, "test.log", runner_log.encoding
        elif self.worker_log:
            stage, name = "worker", "worker.stderr.log"
        elif self.process and not self.process[0].succeeded:
            result, offset = self.process
            path = result.output_capture
            rc = result.return_code
        logs, snippet = {}, {}
        if stage == "worker" and self.worker_log:
            logs[name], snippet = self.worker_log
            self.worker_log = None
        elif path:
            try:
                logs[name], snippet = excerpt(path, offset, encoding)
            except (OSError, LookupError):
                snippet = {"unavailable": True}
        summary = redact_line(str(message or data.get("error") or data.get("message") or code).split("\n")[0])[:240]
        if stage == "test_runner" and data.get("message"):
            summary = redact_line(str(data["message"]).split("\n")[0])[:240]
        section = "log"
        if native or stage == "native_compile":
            section = "native_failure"
            snippet["error_code"] = (native or data)["error_code"]
            if native:
                system = "Gradle" if name.startswith("gradle") else "Maven"
                summary = f"JDT failed ({code}); {system} fallback failed."
        if recovered:
            summary = "JDT failed; native compilation succeeded."
        if rc is not None:
            snippet["return_code"] = rc
            if f"code {rc}" not in summary:
                summary += f" Exit code: {rc}."
        diagnostic = {"stage": stage, "category": category, "summary": summary}
        if worker and data.get("suggested_next_step"):
            diagnostic["suggested_next_step"] = data["suggested_next_step"]
        if native and data.get("diagnostics"):
            first = data["diagnostics"][0]
            if isinstance(first, dict) and first.get("message"):
                location = Path(first.get("resource") or "").name
                diagnostic["first_error"] = redact_line(
                    f"{location}:{first.get('line', '?')}: {first['message']}")[:300]
        if "first_error" not in diagnostic and (errors := snippet.get("first_errors")):
            diagnostic["first_error"] = errors[0]
        elif "first_error" not in diagnostic and (tail := snippet.get("tail")):
            # Unstructured console output is not necessarily an error.
            diagnostic["last_output"] = tail[-1]
        if env := environment_summary(details):
            diagnostic["environment"] = env
        if snippet:
            diagnostic[section] = snippet
        facts = {"compile_details": details}
        for key in ("diagnostics", "error_count", "suggested_next_step", "gradle_reason",
                    "gradle_stage", "gradle_task", "failure_type", "error_type", "exit_code", "applied"):
            if key in data:
                facts[key] = data[key]
        if not recovered:
            data["diagnostic"] = diagnostic
        index = _publish(self.kind, self.id, "recovered" if recovered else "failed",
                         code, diagnostic, facts, logs)
        if index:
            if recovered:
                details["fallback_file"] = str(index)
            else:
                # Lead with the summary and durable path even on clients that clip tool results.
                data["diagnostic"] = {**brief(diagnostic), "diagnostic_file": str(index), **diagnostic}
                if name in logs and data.get("compile_log"):
                    data["compile_log"] = str(index.parent / name)
