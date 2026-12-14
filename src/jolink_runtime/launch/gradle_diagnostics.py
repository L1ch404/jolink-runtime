"""Bounded Gradle diagnostics shared by runtime, Fast Test and native compilation."""

import logging
import re
import time
from dataclasses import replace

from .build_log import redacted_build_log_tail
from .gradle_probe import GradleProbeError

log = logging.getLogger(__name__)
_PHASES = {"settings", "projects_loading", "configuration", "task_graph", "target_selection",
           "dependency_resolution", "producer_selection", "preparation_tasks", "native_tasks",
           "model_export", "model_exported"}
_COORD = re.compile(r"(?:Could not (?:resolve|find) |No cached version of |Could not download [^()]+\()([\w.-]+:[\w.-]+:[\w.+-]+)")
_PLUGIN = re.compile(r"Plugin \[id: ['\"]([\w.-]+)['\"](?:, version: ['\"]([\w.+-]+)['\"])?[^\]]*\] was not found")
_TASK = re.compile(r"(?:> Task |Execution failed for task ')(:[\w.:-]+)")


def gradle_cause(lines, stage):
    """Read both 'What went wrong' and nested causes. Never echo arbitrary log text."""
    cause = {}
    for line in lines:
        if match := _TASK.search(line):
            cause["gradle_task"] = match[1]
        if match := _PLUGIN.search(line):
            cause["gradle_plugin"] = ":".join(p for p in match.groups() if p)
        if match := _COORD.search(line):
            cause["gradle_dependency"] = match[1].rstrip(".")
        if "available for offline" in line.lower():
            cause["gradle_reason"] = "offline_cache_miss"
        elif "waiting for exclusive access to file" in line and stage.startswith("wrapper_"):
            cause["gradle_reason"] = "wrapper_lock_timeout"
        elif "GRADLE_TARGET_PROJECT_UNRESOLVED:" in line:
            cause.setdefault("gradle_reason", "target_unresolved")
        elif "SocketTimeoutException" in line or "Read timed out" in line or "Connect timed out" in line:
            cause.setdefault("gradle_reason", "network_timeout")
        elif any(s in line for s in ("PKIX path building failed", "SSLHandshakeException", "Remote host terminated the handshake")):
            cause.setdefault("gradle_reason", "tls_failure")
        elif "UnknownHostException" in line:
            cause.setdefault("gradle_reason", "unknown_host")
        elif any(msg in line for msg in ("Username must not be null", "Password must not be null",
                                          "credentials required for this build could not be resolved")):
            cause.setdefault("gradle_reason", "repository_credentials_missing")
        elif "status code 401" in line or "status code 403" in line:
            cause.setdefault("gradle_reason", "repository_access_denied")
        elif any(text in line for text in ("requires JVM runtime version", "requires Java ",
                                           "Unsupported class file major version", "No matching toolchains",
                                           "Cannot find a Java installation", "JAVA_HOME is set to an invalid")):
            cause.setdefault("gradle_reason", "java_version_or_toolchain")
    if "gradle_plugin" in cause:
        cause.setdefault("gradle_reason", "plugin_resolution")
    elif "gradle_dependency" in cause:
        cause.setdefault("gradle_reason", "dependency_resolution")
    elif stage == "wrapper_download":
        cause.setdefault("gradle_reason", "wrapper_download")
    return cause


def gradle_next_step(context):
    return {
        "offline_cache_miss": "Populate the missing Gradle dependency in this Gradle user home or retry with offline mode disabled.",
        "dependency_resolution": "Check the dependency coordinate and Gradle repositories. Use GRADLE_ARGS=-I <file> for an approved repository init script.",
        "plugin_resolution": "Check the plugin version and pluginManagement repositories. Use GRADLE_ARGS=-I <file> for an approved init script.",
        "network_timeout": "Check Gradle download access and the configured proxy before retrying.",
        "unknown_host": "Check DNS and the Gradle repository or distribution host.",
        "repository_access_denied": "Check repository permissions and the project's Gradle settings.",
        "repository_credentials_missing": "Configure the repository credentials expected by the build in the Gradle user home or MCP process environment, then retry.",
        "tls_failure": "Check repository access and the build JDK's TLS trust configuration.",
        "wrapper_download": "Check access to the distribution URL in gradle-wrapper.properties.",
        "wrapper_lock_timeout": "Wait for the other Wrapper download in this Gradle user home, then retry.",
        "java_version_or_toolchain": "Check the project's Gradle version, build JDK and requested toolchain.",
        "target_unresolved": "Check that the entry class belongs to a Java source set of the selected Gradle build.",
    }.get(context.get("gradle_reason"))


class GradleProgress:
    """Follow one invocation, not earlier builds appended to the same log."""

    def __init__(self, prepared):
        self.marker = "jolink.phase " + prepared.request_id + " "
        self.stage = "wrapper_startup"
        self.ms = {}
        self.pending = b""
        self.task = None

    def _mark(self, stage, now):
        self.ms[self.stage] = self.ms.get(self.stage, 0) + max(0, now - self.stamp)
        self.stamp = now
        self.stage = stage
        if stage == "finished":
            log.info("gradle.phase operation=%s stage=finished timing_ms=%s", self.operation, self.ms)
        else:
            log.info("gradle.phase operation=%s stage=%s elapsed_ms=%s", self.operation, stage, sum(self.ms.values()))

    def poll(self, final=False):
        try:
            with self.path.open("rb") as stream:
                stream.seek(self.offset)
                data = stream.read(16 * 1024 * 1024)
                self.offset = stream.tell()
        except OSError:
            return
        lines = (self.pending + data).split(b"\n")
        self.pending = b"" if final else lines.pop()[-1024:]
        previous = self.task
        for line in lines:
            text = line.decode("utf-8", "replace").strip()
            if text.startswith(self.marker):
                stamp, _, name = text[len(self.marker):].partition(" ")
                if name in _PHASES and stamp.isascii() and stamp.isdigit() and len(stamp) <= 14:
                    self._mark(name, int(stamp))
            elif self.stage == "wrapper_startup" and text.startswith("Downloading ") and "gradle-" in text:
                self.stage = "wrapper_download"
                log.info("gradle.phase operation=%s stage=%s", self.operation, self.stage)
            elif match := _TASK.match(text):
                self.task = match[1]
        if self.task != previous:
            log.info("gradle.task operation=%s last_observed=%s", self.operation, self.task)

    def run(self, spec, execute):
        self.operation = spec.operation_name
        self.path = spec.output_capture
        self.offset = self.start = self.path.stat().st_size if self.path.is_file() else 0
        self.stamp = int(time.time() * 1000)
        log.info("gradle.phase operation=%s stage=%s", self.operation, self.stage)
        observe = log.isEnabledFor(logging.INFO)
        if observe:
            spec = replace(spec, progress=self.poll)
        result = execute(spec)
        if observe or not result.succeeded:
            self.poll(final=True)
            self.last = self.stage
            self._mark("finished", int(time.time() * 1000))
        return result

    def failure(self):
        context = {"gradle_stage": self.last, "gradle_timing_ms": self.ms}
        try:
            with self.path.open("rb") as stream:
                stream.seek(self.start)
                # A long stack trace can push the actual reason out of the tail.
                context.update(gradle_cause(stream.read(16 * 1024 * 1024).decode("utf-8", "replace").splitlines(), self.last))
        except OSError:
            pass
        if self.task:
            context.setdefault("gradle_task", self.task)
        log.info("gradle.failure operation=%s details=%s", self.operation, context)
        return context


def run_gradle_probe(probe, prepared, spec, execute):
    """Preserve explicit model errors; classify failures before model publication."""
    trace = GradleProgress(prepared)
    try:
        result = trace.run(spec, execute)
        if result.succeeded or (not result.timed_out and prepared.output_file.is_file()):
            model = probe.load_model(prepared)
            if result.succeeded:
                return model
        details = trace.failure()
        runtime = prepared.scope == "runtime"
        if result.timed_out:
            code = "BUILD_TIMEOUT" if runtime else "FAST_TEST_BOOTSTRAP_TIMEOUT"
            message = "Gradle preparation timed out."
            details.update(timed_out=True, stage=trace.last, timeout_ms=round(spec.timeout_seconds * 1000),
                           termination_forced=bool(getattr(result.termination, "forced", False)),
                           remaining_process_count=len(getattr(result.termination, "remaining_pids", ())))
        elif result.output_limit_exceeded:
            code = "BUILD_FAILED" if runtime else "FAST_TEST_BOOTSTRAP_OUTPUT_LIMIT_EXCEEDED"
            message = "Gradle preparation exceeded the build log limit."
        else:
            reason = details.get("gradle_reason")
            code = {
                "offline_cache_miss": "GRADLE_OFFLINE_CACHE_MISS",
                "dependency_resolution": "GRADLE_DEPENDENCY_RESOLUTION_FAILED",
                "plugin_resolution": "GRADLE_PLUGIN_RESOLUTION_FAILED",
                "java_version_or_toolchain": "GRADLE_JAVA_TOOLCHAIN_UNAVAILABLE",
                "network_timeout": "GRADLE_NETWORK_TIMEOUT",
                "unknown_host": "GRADLE_NETWORK_UNAVAILABLE",
                "tls_failure": "GRADLE_TLS_FAILED",
                "repository_access_denied": "GRADLE_REPOSITORY_ACCESS_DENIED",
                "repository_credentials_missing": "GRADLE_REPOSITORY_CREDENTIALS_MISSING",
                "wrapper_download": "GRADLE_WRAPPER_DOWNLOAD_FAILED",
                "wrapper_lock_timeout": "GRADLE_WRAPPER_BUSY",
                "target_unresolved": "GRADLE_TARGET_PROJECT_UNRESOLVED",
            }.get(reason, "BUILD_FAILED" if runtime else "FAST_TEST_BOOTSTRAP_FAILED")
            stage = trace.last.replace("_", " ")
            problem = ": " + reason.replace("_", " ") if reason else ""
            message = f"Gradle preparation failed during {stage}{problem}."
        details["return_code"] = result.return_code
        if not runtime:
            details["bootstrap_log_tail"] = redacted_build_log_tail(spec.output_capture)
        raise GradleProbeError(code, message, context=details)
    finally:
        probe.cleanup(prepared)
