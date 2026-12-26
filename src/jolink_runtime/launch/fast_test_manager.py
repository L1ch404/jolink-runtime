"""Persistent JDT Fast Test session for one headless Maven project."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Sequence

from ..diagnostics import report
from . import compile_observation as observation
from .contracts import BuildOperationSpec
from .controller import LaunchCancelled
from .compiler_profile import (
    compiler_check_warnings,
    parse_maven_memory_megabytes,
    skipped_compiler_checks,
)
from .fast_test import FastTestError, FastTestRunner
from .fast_test_cache import FastTestCache
from .configuration_inputs import maven_configuration_files, maven_environment_references
from .build_log import redacted_build_log_tail as _redacted_build_log_tail
from .gradle_native_session import GradleNativeSession
from .native_compile_session import NativeCompileSession
from .maven_native_session import maven_backend, maven_modules
from .maven_upstreams import prepare_upstreams as prepare_maven_upstreams, consumer_snapshot
from .maven_reactor_plugins import run_reactor_probe
from .maven_test_post import MavenTestPost
from .maven_compiler_policy import jdt_preference
from .lombok_capabilities import native_compiler_warnings
from .probe_configuration import ProbeConfiguration, ProbeConfigurationChanged
from .jdt_compilation import (
    test_compilation_configuration, open_compile_session, initialize_compile_session,
    accept_compile_session, indexed_tests_match, compile_session_identity, compile_project_changes,
)
from .main_outputs import MainOutputs, MainPublications, matches_main, shared_configuration
from .jdt_workspace_store import main_identity
from .jdt_modules import ModuleCompileSession
from .maven_reactor import maven_build_root
from .maven_module_world import compiler_environment, load_module_worlds, combine_effective_poms, skipped_preparation_steps
from .test_execution import execution_groups, run_test_executions
from .jpms_runtime import MergedTestModule
from .test_output import TestOutputLog, read_test_output
from .maven_compile_scope import probe_compiler_scope, compiler_parameters
from .module_configuration import main_module_fields, descriptor_inputs
from .processor_path import processor_path, jdt_processor_paths, processor_settings
from .idea_environment import IdeaEnvironmentImporter
from .build_environment import apply_build_preferences, maven_local_repository
from .jdt_compile_session import (
    SUPPORTED_JAVA_LEVELS,
    JdtCompileError,
    PersistentJdtCompileSession,
    resolve_compile_platform,
    select_target_system_home,
)
from .maven import MavenBuildSystemAdapter, MavenModule, MavenResolutionError, MavenWorkspace
from .maven_cli import maven_offline
from .maven_probe import MavenProbeError, ProductMavenProbe
from .gradle_diagnostics import run_gradle_probe
from .gradle_probe import (
    GradleProbeError,
    gradle_arguments,
    ProductGradleProbe,
    gradle_build_root,
    gradle_wrapper,
    gradle_configuration_environment_names,
    gradle_configuration_inputs,
)
from .gradle_module_world import GradleModuleError
from .gradle_backend import remember_choice
from .compiler_backend import backend_selection, compile_details, temporary_fallback, verify_backend
from .gradle_test_build_world import (
    GradleBuildWorldError,
    create_gradle_test_build_world,
)
from .process_supervisor import AttemptToken, ProcessSupervisor
from .toolchain import JavaToolchainCandidate, JavaToolchainResolver, MavenToolResolver
from .test_build_world import (
    GradleTestBuildWorldBootstrap,
    JavaTestBuildWorld,
    MavenTestBuildWorldBootstrap,
    TestBuildWorldBootstrap,
)


_DEFAULT_BOOTSTRAP_TIMEOUT_SECONDS = 900.0


class FastTestManagerError(RuntimeError):
    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.context = dict(context or {})


@dataclass(kw_only=True)
class _CompilationProject:
    build_system: str
    project_root: Path
    module_root: Path
    build_jdk: JavaToolchainCandidate
    compiler: PersistentJdtCompileSession | NativeCompileSession
    workspace_lease: Any
    configuration_snapshot: dict[str, Any] = field(default_factory=dict)
    compile_details: dict = field(default_factory=dict)
    compile_environment: dict = field(default_factory=dict)
    skipped_compiler_checks: tuple[str, ...] = ()
    published_main: tempfile.TemporaryDirectory | None = None
    test_attempts: list[tuple[Path, bool]] = field(default_factory=list)

    def close(self) -> bool:
        settled = self.compiler.close()
        self.workspace_lease.release(clean=settled)
        return settled


@dataclass
class _FastTestProject(_CompilationProject):
    test_java_executable: Path | None
    test_framework: str | None
    test_working_directory: Path
    runner_environment: dict[str, str | None]
    runner_jvm_arguments: tuple[str, ...]
    runtime_classpath: tuple[Path, ...]
    upstream_source_roots: tuple[Path, ...]
    runner_support_provenance: dict[str, Any]
    session_root: Path
    test_post: MavenTestPost | None = None
    merged_test_module: MergedTestModule | None = None
    skipped_build_steps: tuple[str, ...] = ()
    test_executions: tuple[dict[str, Any], ...] = ()
    framework_options: dict[str, str] = field(default_factory=dict)
    test_run_order: str = ""
    test_use_module_path: bool = False
    prepared_test_outputs: tuple[dict[str, str], ...] = ()


@dataclass
class TestAttempt:
    test_run_id: str
    generation: int
    owner: AttemptToken
    project_path: Path
    source_files: tuple[str, ...]
    tests: tuple[str, ...]
    timeout_seconds: float
    compile_scope: str | None = None
    build_system: str = ""
    java_home: str = ""
    build_java_home: str = ""
    maven_home: str = ""
    maven_settings: str = ""
    test_task: str = ""
    bootstrap_timeout_seconds: float = _DEFAULT_BOOTSTRAP_TIMEOUT_SECONDS
    state: str = "starting"
    started_at: float = field(default_factory=time.time)
    started_monotonic: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    total_ms: float | None = None
    bootstrap_ms: float | None = None
    freshness_ms: float | None = None
    source_scan_ms: float | None = None
    compile_ms: float | None = None
    runner_ms: float | None = None
    post_test_freshness_ms: float | None = None
    post_test_ms: float | None = None
    compiled_source_count: int | None = None
    compile_backend: str | None = None
    compile_details: dict = field(default_factory=dict)
    compiled_source_units: tuple[str, ...] = ()
    result: dict[str, Any] | None = None
    output_logs: tuple[TestOutputLog, ...] = ()
    cancel_requested: bool = False
    thread: threading.Thread | None = None
    done: threading.Event = field(default_factory=threading.Event)

    def record_compilation(self, result) -> None:
        """Count all builds in this attempt, including workspace initialization."""
        if result.actual_build_kind is None:
            if self.compile_ms is None:
                self.compiled_source_count = 0
            return
        self.compile_ms = round((self.compile_ms or 0.0) + result.elapsed_ms, 1)
        self.compiled_source_units = tuple(dict.fromkeys((
            *self.compiled_source_units, *result.compiled_source_units,
        )))
        self.compiled_source_count = (None if result.actual_build_kind in {"GRADLE_NATIVE", "MAVEN_NATIVE"} else len(self.compiled_source_units))

    def require_not_cancelled(self) -> None:
        if self.cancel_requested:
            raise FastTestManagerError(
                "TEST_CANCELLED",
                "The Fast Test attempt was cancelled.",
            )

    def summary(self) -> dict[str, Any]:
        """Small repeatable status observation."""
        payload: dict[str, Any] = {
            "ok": True,
            "status": self.state,
            "test_run_id": self.test_run_id,
            "project_path": str(self.project_path),
            "source_file_count": len(self.source_files),
            "selected_test_count": len(self.tests),
            "build_system": self.build_system or "auto",
            "bootstrap_timeout_seconds": self.bootstrap_timeout_seconds,
            "cancel_requested": self.cancel_requested,
            "runtime_unchanged": True,
        }
        for name in (
            "total_ms",
            "bootstrap_ms",
            "freshness_ms",
            "source_scan_ms",
            "compile_ms",
            "runner_ms",
            "post_test_freshness_ms",
            "post_test_ms",
            "compiled_source_count",
        ):
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        if self.compile_backend:
            payload["compile_backend"] = self.compile_backend
        if self.compile_scope:
            payload["compile_scope"] = self.compile_scope
        if self.result is not None:
            payload.update({
                key: value for key, value in self.result.items()
                if key in {
                    "ok", "passed", "error_code", "error_count",
                    "main_compile_ok", "test_compile_ok", "working_compile_state",
                    "framework", "tests", "passed_count", "failed_count",
                    "failed_test_count", "failed_container_count", "skipped_count",
                    "test_ms", "source_changes_pending", "build_world_changes_pending",
                    "skipped_compiler_checks", "skipped_build_steps",
                    "test_execution_ids", "not_applied_test_settings",
                    "compile_backend_reasons",
                    "test_task", "test_task_candidates",
                    "gradle_stage", "gradle_reason", "gradle_dependency", "gradle_plugin", "gradle_task",
                    "lombok_artifacts",
                }
            })
            if diagnostic := self.result.get("diagnostic"):
                payload["diagnostic"] = report.brief(diagnostic)
            if not self.compile_scope and payload.get("passed") is not True:
                payload["next_action"] = {
                    "tool": "java_fast_test",
                    "arguments": {"action": "result", "test_run_id": self.test_run_id},
                }
        return payload

    def run_response(self) -> dict[str, Any]:
        """Return compiler diagnostics directly to the caller who ran the test."""
        if (self.result is not None and self.result.get("ok") is False
                and ("diagnostics" in self.result or "source_rewrite" in self.result)):
            payload = self.snapshot()
            # Keep located errors inline; the complete build model remains on result.
            payload.pop("compile_details", None)
            if "diagnostic" in payload:
                payload.pop("native_failure", None)
                payload.pop("bootstrap_log_tail", None)
            return payload
        payload = self.summary()
        if self.result and "diagnostic" in self.result:
            payload["diagnostic"] = self.result["diagnostic"]
        if checks := payload.get("skipped_compiler_checks"):
            payload["warnings"] = list(compiler_check_warnings(checks))
        return payload

    def snapshot(self) -> dict[str, Any]:
        """Detailed result without the compiler's bulk source-file inventory."""
        payload = self.summary()
        payload.pop("next_action", None)
        if self.compile_details:
            payload["compile_details"] = self.compile_details
        if self.result is not None:
            payload.update(self.result)
        return payload


class FastTestManager:
    """Own one persistent Test Build World and one active TestAttempt."""

    def __init__(self) -> None:
        self._supervisor = ProcessSupervisor()
        self._runner = FastTestRunner(self._supervisor)
        self._cache = FastTestCache()
        self._maven = MavenBuildSystemAdapter()
        self._idea = IdeaEnvironmentImporter()
        self._java = JavaToolchainResolver()
        self._maven_tools = MavenToolResolver()
        self._bootstraps: tuple[TestBuildWorldBootstrap, ...] = (
            MavenTestBuildWorldBootstrap(),
            GradleTestBuildWorldBootstrap(),
        )
        self._project: _CompilationProject | None = None
        self.publications = MainPublications()
        self._initializing_compiler: PersistentJdtCompileSession | NativeCompileSession | None = None
        self._active: TestAttempt | None = None
        self._last: TestAttempt | None = None
        self._last_by_kind: dict[bool, TestAttempt] = {}
        self._generation = 0
        self._pending_roots: set[Path] = set()
        self._lock = threading.RLock()
        self._operation_lock = threading.Lock()
        self._workspace_owner = None
        self._closed = False

    def start(
        self,
        *,
        project_path: Path,
        source_files: Sequence[str],
        tests: Sequence[str],
        compile_scope: str | None = None,
        timeout_seconds: float = 300.0,
        build_system: str = "",
        java_home: str = "",
        build_java_home: str = "",
        maven_home: str = "",
        maven_settings: str = "",
        test_task: str = "",
        bootstrap_timeout_seconds: float = (
            _DEFAULT_BOOTSTRAP_TIMEOUT_SECONDS
        ),
        short_wait_seconds: float = 2.0,
    ) -> dict[str, Any]:
        root = project_path.expanduser().resolve(strict=True)
        timeout = min(max(float(timeout_seconds), 0.1), 600.0)
        bootstrap_timeout = min(
            max(float(bootstrap_timeout_seconds), 120.0),
            3600.0,
        )
        authority = str(build_system or "").strip().lower()
        if authority not in {"", "maven", "gradle"}:
            raise FastTestManagerError(
                "INVALID_ARGUMENT",
                "Fast Test build_system must be 'maven' or 'gradle'.",
                context={"argument": "build_system"},
            )
        with self._lock:
            if self._closed:
                raise FastTestManagerError(
                    "SERVER_SHUTTING_DOWN",
                    "The Fast Test manager is shutting down.",
                )
            if self._active is not None and not self._active.done.is_set():
                if self._active.compile_scope:
                    raise FastTestManagerError(
                        "COMPILE_ALREADY_RUNNING", "Another compilation is active.",
                        context={"compile_id": self._active.test_run_id},
                    )
                raise FastTestManagerError(
                    "TEST_ALREADY_RUNNING",
                    "Another Fast Test attempt is active.",
                    context={"test_run_id": self._active.test_run_id},
                )
            self._generation += 1
            test_run_id = ("compile_" if compile_scope else "test_") + uuid.uuid4().hex[:12]
            attempt = TestAttempt(
                test_run_id=test_run_id,
                generation=self._generation,
                owner=AttemptToken(test_run_id, self._generation),
                project_path=root,
                source_files=tuple(str(value) for value in source_files),
                tests=tuple(str(value) for value in tests),
                compile_scope=compile_scope,
                build_system=authority,
                java_home=java_home,
                build_java_home=build_java_home,
                maven_home=maven_home,
                maven_settings=maven_settings,
                test_task=test_task,
                timeout_seconds=timeout,
                bootstrap_timeout_seconds=bootstrap_timeout,
            )
            thread = threading.Thread(
                target=self._run_attempt,
                args=(attempt,),
                name=f"jolink-fast-test-{self._generation}",
                daemon=True,
            )
            attempt.thread = thread
            self._active = attempt
            thread.start()
        attempt.done.wait(min(max(short_wait_seconds, 0.0), timeout))
        return attempt.run_response()

    def status(self) -> dict[str, Any]:
        with self._lock:
            attempt = self._active or self._last
            project = self._project
            if attempt is None:
                return {
                    "ok": True,
                    "status": "idle",
                    "test_compile_ready": bool(
                        project is not None and project.compiler.ready
                    ),
                }
            result = attempt.summary()
            result["test_compile_ready"] = bool(
                project is not None and project.compiler.ready
            )
            return result

    def find_attempt(self, test_run_id: str | None, *, compile_only=False) -> TestAttempt:
        """Bind once so that a subsequent submission cannot replace a pending query."""
        with self._lock:
            for attempt in (self._active, self._last, self._last_by_kind.get(compile_only)):
                if attempt and bool(attempt.compile_scope) != compile_only:
                    continue
                if attempt is not None and (test_run_id is None or attempt.test_run_id == test_run_id):
                    return attempt
        if compile_only:
            raise FastTestManagerError("COMPILE_NOT_FOUND", "The requested compile is not retained in this MCP session.",
                                       context={"compile_id": test_run_id})
        raise FastTestManagerError(
            "TEST_RUN_NOT_FOUND",
            "The requested Fast Test result is not retained in this MCP session.",
            context={"test_run_id": test_run_id},
        )

    def result(self, test_run_id: str | None, *, output=True, tail=50, compile_only=False) -> dict[str, Any]:
        """Read an existing active/latest attempt, without starting any work."""
        with self._lock:
            attempt = self.find_attempt(test_run_id, compile_only=compile_only)
            payload = attempt.snapshot()
            logs = attempt.output_logs
        if output and logs:
            payload.update(read_test_output(logs, tail=tail))
        return payload

    def cancel(self, test_run_id: str) -> dict[str, Any]:
        with self._lock:
            attempt = self._active
            if (
                attempt is None
                or attempt.done.is_set()
                or attempt.test_run_id != test_run_id
            ):
                raise FastTestManagerError(
                    "TEST_RUN_NOT_FOUND",
                    "The requested active Fast Test was not found.",
                )
            attempt.cancel_requested = True
            owner = attempt.owner
            compiler = (
                self._project.compiler
                if self._project is not None
                else self._initializing_compiler
            )
            should_interrupt_compile = attempt.state in {
                "bootstrapping",
                "compiling",
            }
        if compiler is not None and should_interrupt_compile:
            compiler.interrupt("FAST_TEST_CANCELLED")
        self._supervisor.cancel(
            owner, deadline=time.monotonic() + 5.0
        )
        return {
            "ok": True,
            "status": "cancel_requested",
            "test_run_id": test_run_id,
            "settled": attempt.done.is_set(),
            "runtime_unchanged": True,
        }

    def _run_attempt(self, attempt: TestAttempt) -> None:
        with report.operation("fast_test", attempt.test_run_id) as evidence:
            # The runner reads these bins directly. Keep ownership through
            # execution and failure cleanup, not just JavaBuilder's write.
            with self._operation_lock:
                self._workspace_owner = {
                    "compile_id" if attempt.compile_scope else "test_run_id": attempt.test_run_id
                }
                try:
                    self._execute_attempt(attempt, evidence)
                finally:
                    self._workspace_owner = None

    def _execute_attempt(self, attempt, evidence):
        failure = None
        try:
            with observation.observe(attempt.compile_details):
                observation.record(probe_cache_reused=False, cache_reason="miss")
                observation.environment(test_jvm={"started": False})
                attempt.require_not_cancelled()
                ensure_started = time.monotonic()
                previous_project = self._project
                try:
                    project = self._ensure_project(attempt)
                except Exception:
                    attempt.bootstrap_ms = round((time.monotonic() - ensure_started) * 1000, 1)
                    raise
                attempt.compile_details.update(getattr(project, "compile_details", {}))
                if isinstance(project.compiler, (ModuleCompileSession, NativeCompileSession)):
                    project.compiler.main_only = attempt.compile_scope == "main"
                attempt.compile_backend = getattr(project.compiler, "strategy", None)
                ensure_ms = round(
                    (time.monotonic() - ensure_started) * 1000, 1
                )
                if previous_project is project and previous_project is not None:
                    attempt.freshness_ms = ensure_ms
                else:
                    attempt.bootstrap_ms = ensure_ms
                attempt.require_not_cancelled()
                source_scan_started = time.monotonic()
                selected_sources = self._resolve_sources(
                    project, attempt.source_files
                )
                attempt.require_not_cancelled()
                selected_sources = tuple(dict.fromkeys((
                    *selected_sources,
                    *project.compiler.workspace_source_changes(),
                )))
                attempt.source_scan_ms = round(
                    (time.monotonic() - source_scan_started) * 1000, 1
                )
                if selected_sources or getattr(project.compiler, "generation_pending", False):
                    if attempt.compile_backend in {"gradle_native", "maven_native"}:
                        attempt.compiled_source_count = None
                    attempt.state = "compiling"
                    attempt.require_not_cancelled()
                    compiled = compile_project_changes(project, selected_sources)
                    attempt.require_not_cancelled()
                    attempt.record_compilation(compiled)
                    if not compiled.main_compile_ok or not compiled.test_compile_ok:
                        attempt.state = "compile_failed"
                        attempt.result = {
                            "ok": False,
                            "passed": False,
                            "error_code": "JDT_COMPILE_FAILED" if attempt.compile_scope else "JDT_TEST_COMPILE_FAILED",
                            "main_compile_ok": compiled.main_compile_ok,
                            "test_compile_ok": compiled.test_compile_ok,
                            "error_count": compiled.error_count,
                            "diagnostics": list(compiled.diagnostics),
                            "diagnostics_truncated": compiled.diagnostics_truncated,
                        }
                        return
                elif attempt.compile_ms is None:
                    attempt.compiled_source_count = 0
                if project.compiler.working_compile_state != "valid":
                    attempt.state = "compile_failed"
                    attempt.result = {
                        "ok": False,
                        "passed": False,
                        "error_code": "COMPILE_STATE_INVALID" if attempt.compile_scope else "FAST_TEST_COMPILE_STATE_INVALID",
                        "working_compile_state": (
                            project.compiler.working_compile_state
                        ),
                        "error_count": (
                            project.compiler.last_compile_error_count
                        ),
                        "diagnostics": list(
                            project.compiler.last_compile_diagnostics
                        ),
                        "diagnostics_truncated": (
                            project.compiler.last_compile_error_count
                            > len(project.compiler.last_compile_diagnostics)
                        ),
                    }
                    return
                attempt.require_not_cancelled()
                if attempt.compile_scope:
                    attempt.state = "compiled" if attempt.compile_ms is not None else "up_to_date"
                    attempt.result = {"ok": True}
                    if checks := project.skipped_compiler_checks:
                        attempt.result["warnings"] = list(compiler_check_warnings(checks))
                    return
                if getattr(project, "test_post", None):
                    project.test_post.ensure(project, attempt, self._supervisor)
                attempt.state = "running"
                test_attempt = (
                    project.session_root
                    / f"test-attempt-{attempt.test_run_id}"
                )
                runner_started = time.monotonic()
                try:
                    result, execution_ids, adjustments = run_test_executions(
                        self._runner, project, attempt, test_attempt)
                except Exception:
                    if test_attempt.exists():
                        self._retain_test_attempt(
                            project, test_attempt, failed=True
                        )
                    raise
                self._retain_test_attempt(
                    project, test_attempt, failed=not result.passed
                )
                attempt.runner_ms = round(
                    (time.monotonic() - runner_started) * 1000, 1
                )
                attempt.require_not_cancelled()
                attempt.state = "completed"
                attempt.result = {
                    "ok": True,
                    "passed": result.passed,
                    "framework": result.framework,
                    "tests": result.tests,
                    "passed_count": result.passed_count,
                    "failed_count": result.failed_count,
                    "failed_test_count": result.failed_test_count,
                    "failed_container_count": result.failed_container_count,
                    "skipped_count": result.skipped_count,
                    "test_ms": result.duration_ms,
                    "failed_tests": list(result.failures),
                    "failed_tests_truncated": result.failures_truncated,
                    "source_changes_pending": False,
                    "build_world_changes_pending": False,
                    **({"native_compile_log": str(project.compiler.compile_log)}
                       if attempt.compile_backend in {"gradle_native", "maven_native"} else {}),
                }
                provenance = getattr(
                    project, "runner_support_provenance", {}
                )
                if provenance.get("test_task"):
                    attempt.result["test_task"] = provenance["test_task"]
                if reasons := native_compiler_warnings(getattr(project.compiler, "modules", ())):
                    attempt.result["compile_backend_reasons"] = list(reasons)
                if execution_ids:
                    attempt.result["test_execution_ids"] = execution_ids
                if adjustments:
                    attempt.result["not_applied_test_settings"] = adjustments
                checks = getattr(project, "skipped_compiler_checks", ())
                if checks:
                    attempt.result["skipped_compiler_checks"] = list(checks)
                    attempt.result["warnings"] = list(compiler_check_warnings(checks))
                steps = getattr(project, "skipped_build_steps", ())
                if steps:
                    attempt.result["skipped_build_steps"] = list(steps)
                if provenance:
                    attempt.result["test_runtime_support"] = dict(
                        provenance
                    )
        except (
            FastTestError,
            FastTestManagerError,
            JdtCompileError,
            GradleProbeError,
            GradleBuildWorldError,
            GradleModuleError,
            MavenProbeError,
            MavenResolutionError,
            ProbeConfigurationChanged,
        ) as error:
            if any(getattr(error, "context", {}).get(key) for key in ("gradle_error_code", "maven_error_code")):
                # Both compilers failed; the primary diagnostics are JDT's.
                attempt.compile_backend = None
            if getattr(error, "error_code", "") in {"GRADLE_NATIVE_COMPILE_FAILED", "MAVEN_NATIVE_COMPILE_FAILED",
                                                   "MAVEN_NATIVE_SOURCE_REMOVAL_REQUIRES_CLEAN"}:
                attempt.compile_backend = error.context["compile_backend"]
                attempt.compiled_source_count = None
            failure = {
                "ok": False,
                "passed": False,
                "error_code": getattr(
                    getattr(error, "error_code", "FAST_TEST_FAILED"),
                    "value",
                    getattr(error, "error_code", "FAST_TEST_FAILED"),
                ),
                "error": str(error),
                **dict(getattr(error, "context", {}) or {}),
            }
            if step := self._error_next_step(error):
                failure["suggested_next_step"] = step
            if self._project is not None and not self._project.compiler.ready:
                self._drop_project()
        except Exception as error:
            failure = {
                "ok": False,
                "passed": False,
                "error_code": "FAST_TEST_FAILED",
                "error": f"{type(error).__name__}: {error}",
            }
            self._drop_project()
        finally:
            if failure and not attempt.cancel_requested:
                evidence.attach(failure, attempt.compile_details,
                                runner_log=attempt.output_logs[-1] if attempt.output_logs else None)
            if failure or attempt.cancel_requested:
                self._cleanup_pending_roots()
            attempt.finished_at = time.time()
            attempt.total_ms = round(
                (time.monotonic() - attempt.started_monotonic) * 1000, 1
            )
            self._supervisor.release_owner(attempt.owner)
            with self._lock:
                if attempt.cancel_requested:
                    attempt.state = "cancelled"
                    attempt.result = {
                        "ok": False,
                        "passed": False,
                        "error_code": "TEST_CANCELLED",
                        "error": "Fast Test was cancelled by the caller.",
                    }
                elif failure:
                    attempt.result = failure
                    attempt.state = "failed"
                attempt.done.set()
                if self._active is attempt:
                    self._last = attempt
                    self._last_by_kind[bool(attempt.compile_scope)] = attempt
                    self._active = None

    def _open_compiler(self, system, model, configuration, candidate, worker_java, build_jdk, *, existing_only=False):
        # A reactor root and its module can be two entry points for one compiler.
        module = model.module_root
        return open_compile_session(configuration, store=self._cache.workspace_store(module, system),
            project_root=module, module_root=module, candidate=candidate, worker_java=worker_java,
            resource_modules=model.modules, build_java_home=build_jdk.home, existing_only=existing_only)

    def _restore_for_launch(self, prepared, identity, candidate, worker_java, request):
        plan = prepared.jdt_build_world_plan
        # Probe models belong to their request directory; one compiler belongs
        # to the resolved module, whichever entry point selected it.
        def entries():
            yield plan.project_root
            if plan.module_root != plan.project_root:
                yield plan.module_root
            else:
                root = (maven_build_root(plan.module_root) if prepared.build_system == "maven"
                        else gradle_build_root(plan.module_root))
                if root and root != plan.project_root:
                    yield root

        for entry in entries():
            preferences = prepared.build_preferences_identity
            if entry != plan.project_root and prepared.build_system == "maven":
                preferences = self._preferences(request, entry).cache_values()
            cached = self._cache.load(entry, prepared.build_system, build_preferences=preferences)
            if cached and cached[0].module_root == plan.module_root:
                break
        else:
            return None
        world, build_jdk = cached
        config = world.compilation_configuration
        if not config.get("options", {}).get("split_tests"):
            return None
        saved = compile_session_identity(config, candidate=candidate, worker_java=worker_java,
                                         build_java_home=build_jdk.home)
        if not matches_main(saved, identity, plan):
            return None
        pair = self._open_compiler(world.build_system, world, config, candidate, worker_java, build_jdk,
                                   existing_only=True)
        if not pair:
            return None
        workspace, compiler = pair
        try:
            compiler.start(reuse_workspace=True, build_on_reuse=False)
            self._project = self._project_from_world(world=world, build_jdk=build_jdk, compiler=compiler,
                workspace=workspace, configuration_snapshot=self._cache.model_snapshot(world),
                compile_backend=None, worker_java=worker_java)
        except Exception:
            compiler.close()
            workspace.release(clean=False)
            raise
        return self._project

    def _start_main(self, prepared, config, candidate, worker_java):
        plan = prepared.jdt_build_world_plan
        workspace, compiler = self._open_compiler(prepared.build_system, plan, config, candidate,
                                                 worker_java, prepared.build_jdk)
        project = _CompilationProject(build_system=prepared.build_system, project_root=plan.project_root,
            module_root=plan.module_root, workspace_lease=workspace, compiler=compiler,
            build_jdk=prepared.build_jdk, skipped_compiler_checks=plan.skipped_compiler_checks,
            compile_details=compile_details(config, plan.backend_selection),
            compile_environment={**plan.compile_environment, **observation.worker_environment(worker_java)},
            configuration_snapshot=self._cache.model_snapshot(plan,
                launch_preferences=prepared.build_preferences_identity or {}))
        try:
            compiler.main_only = True
            result = initialize_compile_session(compiler, reuse_workspace=workspace.reusable,
                reuse_source_mirror=workspace.source_mirror_reusable)
            if result.compile_ok:
                accept_compile_session(compiler, workspace)
                self._project = project
            return project, result
        finally:
            if self._project is not project:
                project.close()

    @contextmanager
    def application_workspace(self, session, check_cancelled):
        """Wait for the existing compiler without blocking MCP stop or status."""
        def check():
            if self._closed:
                raise LaunchCancelled("The shared workspace is shutting down.")
            check_cancelled()

        if not self._operation_lock.acquire(blocking=False):
            try:
                while True:
                    check()
                    session.waiting_for = self._workspace_owner
                    if self._operation_lock.acquire(timeout=0.05):
                        break
            finally:
                session.waiting_for = None
        try:
            check()
            yield check
        finally:
            self._operation_lock.release()

    def application_outputs(self, prepared, candidate, worker_java, request, session, check_cancelled):
        """Own main once; only test requests need to resolve the test model."""
        plan = prepared.jdt_build_world_plan
        config = shared_configuration(plan)
        if not candidate or not config:
            return None
        identity = compile_session_identity(config, candidate=candidate, worker_java=worker_java,
                                            build_java_home=prepared.build_jdk.home)
        if main_identity(identity) is None:
            return None
        with self.application_workspace(session, check_cancelled) as check:
            project = self._project
            if project and (project.build_system != prepared.build_system or
                            project.module_root != plan.module_root or not project.compiler.ready or
                            not matches_main(project.workspace_lease.identity, identity, plan)):
                self._drop_project()
                project = None
            if project is None:
                project = self._restore_for_launch(prepared, identity, candidate, worker_java, request)
                reason = "shared_main_disk"
            else:
                reason = "shared_main"
            if project is None:
                project, result = self._start_main(prepared, config, candidate, worker_java)
                reused = project.workspace_lease.reusable
            else:
                project.compiler.main_only = True
                result = compile_project_changes(project, project.compiler.workspace_source_changes())
                reused = True
                observation.record(workspace_reused=True, workspace_reason=reason)
            check()
            view = MainOutputs(self, project, plan)
            result = view.publish(result)
            view.mark_published()
            return view, result, reused

    def _ensure_project(self, attempt: TestAttempt) -> _CompilationProject:
        provider = self._select_bootstrap(attempt)
        preferences_root = (
            gradle_build_root(attempt.project_path) or attempt.project_path
            if provider.kind == "gradle" else attempt.project_path
        )
        preferences = self._preferences(attempt, preferences_root).cache_values()
        project = self._project
        if (
            project is not None
            and project.project_root == attempt.project_path
            and project.build_system == provider.kind
            and project.compiler.ready
            and not temporary_fallback(getattr(project, "compile_details", {}))
            and ((attempt.compile_scope == "main" and attempt.project_path == project.module_root)
                 or (isinstance(project, _FastTestProject) and self._test_task_matches(project, attempt)
                     and self._test_selection_in_module(project, attempt.tests)))
            and self._cache.snapshot_is_current(
                attempt.project_path, provider.kind, project.configuration_snapshot,
                build_preferences=preferences,
            )
        ):
            observation.record(probe_cache_reused=True, cache_reason="memory")
            observation.workspace_claimed(True, "live_session")
            observation.environment(**project.compile_environment)
            observation.build_selected(project.build_jdk, preferences)
            return project
        # Refresh Probe while the old compiler is still available. Only the
        # resulting compiler configuration decides whether it must be closed.
        if project is not None and (project.build_system != provider.kind or not project.compiler.ready):
            self._drop_project()
        attempt.state = "bootstrapping"
        cached = self._cache.load(attempt.project_path, provider.kind, build_preferences=preferences)
        if cached is not None:
            world, build_jdk = cached
            if self._test_task_matches(world, attempt) and self._test_selection_in_module(world, attempt.tests):
                observation.record(probe_cache_reused=True, cache_reason="disk")
                observation.build_selected(build_jdk, preferences)
                project = self._start_build_world(
                    attempt=attempt, world=world, build_jdk=build_jdk
                )
                self._project = project
                return project
        project = provider.bootstrap(self, attempt)
        self._project = project
        return project

    @staticmethod
    def _test_task_matches(world, attempt):
        if getattr(attempt, "compile_scope", None) and world.module_root != attempt.project_path:
            return False
        if world.build_system != "gradle":
            if getattr(attempt, "compile_scope", None):
                return True
            plugins = getattr(world, "runner_support_provenance", {}).get("maven_test_plugins")
            return plugins is None or set(plugins) == {execution["kind"] for execution, _ in execution_groups(world.test_executions, attempt.tests) if execution}
        provenance = getattr(world, "runner_support_provenance", {})
        if provenance.get("compile_only"):
            return attempt.compile_scope == "main"
        return provenance.get("requested_test_task", "") == getattr(attempt, "test_task", "")

    def _test_selection_in_module(self, project, tests):
        live = isinstance(project, _FastTestProject)
        model = project.compiler if live else project
        if live:
            gradle_native = isinstance(model, GradleNativeSession)
            jdt = isinstance(model, PersistentJdtCompileSession)
        else:
            config = model.compilation_configuration
            gradle_native = config.get("gradle_native", False)
            jdt = not (gradle_native or config.get("maven_native"))

        extensions = GradleNativeSession.source_suffixes if gradle_native else (".java",)
        missing = set()
        for test in tests:
            stem = test.partition("#")[0].split("$")[0].replace(".", "/")
            names = [stem + ext for ext in extensions]
            if gradle_native and stem.endswith("Kt"):
                names.append(stem[:-2] + ".kt")
            if not any((root / name).is_file() for root in model.test_source_roots for name in names):
                if not jdt:
                    return False
                missing.add(stem + ".java")
        if not missing:
            return True

        # Normal layouts never need to open a source index. A live compiler
        # owns its mapping even if a different session replaces the disk copy.
        store = None if live else self._cache.workspace_store(project.module_root, project.build_system)
        return indexed_tests_match(model, project.module_root, missing, store=store)

    def _bootstrap(self, attempt: TestAttempt) -> _FastTestProject:
        return self._select_bootstrap(attempt).bootstrap(self, attempt)

    def _select_bootstrap(
        self,
        attempt: TestAttempt,
    ) -> TestBuildWorldBootstrap:
        root = attempt.project_path
        matches = tuple(
            provider for provider in self._bootstraps if provider.detect(root)
        )
        requested = str(getattr(attempt, "build_system", "") or "")
        if requested:
            selected = tuple(
                provider for provider in matches if provider.kind == requested
            )
            if len(selected) == 1:
                return selected[0]
            raise FastTestManagerError(
                "BUILD_SYSTEM_NOT_FOUND",
                f"Fast Test did not find the requested {requested} build.",
                context={
                    "build_system": requested,
                    "detected_build_systems": [item.kind for item in matches],
                },
            )
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise FastTestManagerError(
                "BUILD_SYSTEM_AMBIGUOUS",
                "Fast Test found multiple supported build systems.",
                context={"build_systems": [item.kind for item in matches]},
            )
        raise FastTestManagerError(
            "BUILD_SYSTEM_NOT_FOUND",
            "Fast Test requires a Maven POM or Gradle Wrapper project.",
        )

    def _bootstrap_maven(self, attempt: TestAttempt) -> _FastTestProject:
        attempt.require_not_cancelled()
        session_root = Path(
            tempfile.mkdtemp(prefix="jolink-fast-test-session-")
        )
        with self._lock:
            self._pending_roots.add(session_root)
        bootstrap = session_root / "bootstrap"
        bootstrap.mkdir(mode=0o700)
        log = bootstrap / "maven-test-bootstrap.log"
        preferences = self._preferences(attempt, attempt.project_path)
        root = attempt.project_path.resolve(strict=True)
        build_root = maven_build_root(root)
        workspace = MavenWorkspace(root, build_root, build_root / "pom.xml", ())
        attempt.require_not_cancelled()
        build_jdk = self._select_build_jdk(
            preferences, workspace.build_root, log, attempt
        )
        maven = self._select_maven(
            preferences, workspace.build_root, build_jdk, log, attempt
        )
        attempt.require_not_cancelled()
        source_settings = preferences.user_settings_file
        if source_settings is None:
            default_settings = Path.home() / ".m2/settings.xml"
            source_settings = default_settings if default_settings.is_file() else None
        previous_inputs, choice = self._cache.probe_inputs(root, "maven")
        configuration = ProbeConfiguration.capture(root, "maven", (
            workspace.root_pom, source_settings or Path.home() / ".m2/settings.xml",
            *((maven.home / "conf/settings.xml",) if maven.home is not None else ()),
            *previous_inputs,
        ))
        local_repository = maven_local_repository(preferences, maven, source_settings)
        offline = maven_offline()
        probe = ProductMavenProbe.load()
        prepared_probe = probe.prepare(
            attempt_directory=bootstrap,
            source_settings=source_settings,
            local_repository=local_repository,
            offline=offline,
        )
        effective_pom = bootstrap / "effective-pom.xml"
        try:
            snapshot = self._run_maven_probe_bootstrap(
                attempt=attempt,
                probe=probe,
                prepared_probe=prepared_probe,
                maven=maven,
                preferences=preferences,
                workspace=workspace,
                build_jdk=build_jdk,
                local_repository=local_repository,
                offline=offline,
                effective_pom=effective_pom,
                log=log,
            )
        finally:
            prepared_probe.settings_file.unlink(missing_ok=True)
        attempt.require_not_cancelled()
        native = snapshot["project"]
        directory = Path(native["baseDirectory"])
        model = maven_backend(snapshot.get("moduleWorlds", ()), snapshot, build_jdk.home, prepared_probe.version, choice,
            target=directory, build_root=workspace.build_root,
            maven_argv=maven.argv_prefix, settings=source_settings, local_repository=local_repository,
            offline=offline, profiles=preferences.active_profiles, tests=True, test_plugins=snapshot.get("selectedTestPlugins"))
        module = MavenModule(
            relative_path=Path(os.path.relpath(directory, workspace.project_root)).as_posix(),
            directory=directory, pom_file=directory / "pom.xml",
            group_id=native["groupId"], artifact_id=native["artifactId"],
            name=native.get("name"), packaging=native["packaging"],
            output_directory=Path(snapshot["outputDirectory"]),
        )
        def execute(operation):
            result = self._supervisor.run(operation, owner=attempt.owner)
            attempt.require_not_cancelled()
            return result

        model = prepare_maven_upstreams(model, build_jdk.home, snapshot, prepared_probe.version, execute)

        def start(facts):
            return self._create_project_from_snapshot(
                attempt=attempt, session_root=session_root, workspace=workspace,
                module=module, build_jdk=build_jdk, preferences=preferences,
                effective_pom=effective_pom, source_settings=source_settings,
                snapshot=dict(consumer_snapshot(facts, snapshot), moduleWorlds=maven_modules(facts)), maven_home=maven.home,
                probe_configuration=configuration, backend_model=facts,
            )

        return verify_backend(model, start, attempt.require_not_cancelled)

    def _bootstrap_gradle(self, attempt: TestAttempt) -> _FastTestProject:
        attempt.require_not_cancelled()
        session_root = Path(
            tempfile.mkdtemp(prefix="jolink-gradle-fast-test-session-")
        )
        with self._lock:
            self._pending_roots.add(session_root)
        bootstrap = session_root / "bootstrap"
        bootstrap.mkdir(mode=0o700)
        log = bootstrap / "gradle-test-bootstrap.log"
        project = gradle_build_root(attempt.project_path) or attempt.project_path
        preferences = self._preferences(attempt, project)
        build_jdk = self._select_build_jdk(
            preferences, project, log, attempt
        )
        probe = ProductGradleProbe.load()
        wrapper = gradle_wrapper(project)
        if not wrapper.is_file():
            raise FastTestManagerError(
                "GRADLE_WRAPPER_UNAVAILABLE",
                "The Gradle Wrapper executable is unavailable.",
            )
        environment = JavaToolchainResolver.maven_environment(build_jdk)
        gradle_args = gradle_arguments(project)
        previous_inputs, choice = self._cache.probe_inputs(attempt.project_path, "gradle")
        configuration = ProbeConfiguration.capture(attempt.project_path, "gradle", (
            *gradle_configuration_inputs(attempt.project_path), *previous_inputs,
        ))
        prepared = probe.prepare(bootstrap)
        spec = BuildOperationSpec(
            argv=probe.command(wrapper=wrapper, prepared=prepared, arguments=gradle_args,
                               tests=attempt.tests, test_task=attempt.test_task,
                               main_only=attempt.compile_scope == "main",
                               target_directory=attempt.project_path),
            cwd=project, environment=environment,
            timeout_seconds=getattr(attempt, "bootstrap_timeout_seconds", _DEFAULT_BOOTSTRAP_TIMEOUT_SECONDS),
            output_capture=log, max_output_bytes=16 * 1024 * 1024,
            operation_name="gradle_fast_test_bootstrap",
        )

        def execute(operation):
            result = self._supervisor.run(operation, owner=attempt.owner)
            attempt.require_not_cancelled()
            return result

        model = run_gradle_probe(probe, prepared, spec, execute)
        configuration_inputs = gradle_configuration_inputs(project)
        configuration_environment_names = gradle_configuration_environment_names()

        def start(facts):
            world = create_gradle_test_build_world(
                model=facts, project_root=attempt.project_path,
                configuration_inputs=configuration_inputs, runner_environment=environment,
                configuration_environment_names=configuration_environment_names,
            )
            world = configuration.bind(replace(world, build_preferences=preferences.cache_values()), native=(facts,))
            return self._start_build_world(attempt=attempt, world=world, build_jdk=build_jdk)

        model = remember_choice(model, build_jdk.home, choice)
        from .gradle_upstreams import prepare_upstreams
        model = prepare_upstreams(model, build_jdk.home, execute)
        result = verify_backend(model, start, attempt.require_not_cancelled)
        shutil.rmtree(session_root, ignore_errors=True)
        with self._lock:
            self._pending_roots.discard(session_root)
        return result

    def _run_maven_probe_bootstrap(
        self,
        *,
        attempt: TestAttempt,
        probe: ProductMavenProbe,
        prepared_probe: Any,
        maven: Any,
        preferences: Any,
        workspace: Any,
        build_jdk: JavaToolchainCandidate,
        local_repository: Path,
        offline: bool,
        effective_pom: Path,
        log: Path,
        selected_plugins: tuple[str, ...] | None = None,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        attempt.require_not_cancelled()
        command = prepared_probe.reactor_command(
            maven.argv_prefix, workspace.root_pom, repository=local_repository,
            profiles=preferences.active_profiles, offline=offline, scope="test",
            target=attempt.project_path, tests=attempt.tests, source_files=attempt.source_files,
            test_plugins=selected_plugins,
        )
        if deadline is None:
            deadline = time.monotonic() + getattr(attempt, "bootstrap_timeout_seconds", _DEFAULT_BOOTSTRAP_TIMEOUT_SECONDS)
        try:
            operation = run_reactor_probe(
                prepared_probe, BuildOperationSpec(
                    argv=command,
                    cwd=workspace.build_root,
                    environment=JavaToolchainResolver.maven_environment(build_jdk),
                    timeout_seconds=max(0.1, deadline-time.monotonic()),
                    output_capture=log,
                    max_output_bytes=16 * 1024 * 1024,
                    operation_name="maven_fast_test_bootstrap",
                ),
                lambda spec: self._supervisor.run(spec, owner=attempt.owner),
                maven=maven.argv_prefix, repository=local_repository,
                profiles=preferences.active_profiles, offline=offline,
            )
            attempt.require_not_cancelled()
            if operation.timed_out:
                raise self._bootstrap_timeout_error(
                    operation,
                    attempt=attempt,
                    stage="maven_test_probe",
                    log=log,
                )
            if operation.output_limit_exceeded:
                raise FastTestManagerError(
                    "FAST_TEST_BOOTSTRAP_OUTPUT_LIMIT_EXCEEDED",
                    "The Maven Fast Test Bootstrap exceeded the 16 MiB log limit.",
                )
            if not operation.succeeded:
                prepared_probe.check_failure(tests=True, log=log)
                raise FastTestManagerError(
                    "FAST_TEST_BOOTSTRAP_FAILED",
                    "The Maven Test Build World Probe failed.",
                    context={
                        "return_code": operation.return_code,
                        "bootstrap_log_tail": _redacted_build_log_tail(log),
                    },
                )
            selection_file = prepared_probe.output_directory / "test-runtime.selection"
            if selected_plugins is None and selection_file.is_file():
                executions = json.loads(selection_file.read_text(encoding="utf-8"))
                selected_plugins = tuple(sorted({execution["kind"] for execution, _ in execution_groups(executions, attempt.tests) if execution}))
                return self._run_maven_probe_bootstrap(attempt=attempt, probe=probe, prepared_probe=prepared_probe,
                    maven=maven, preferences=preferences, workspace=workspace, build_jdk=build_jdk,
                    local_repository=local_repository, offline=offline, effective_pom=effective_pom, log=log,
                    selected_plugins=selected_plugins, deadline=deadline)
            module_root = prepared_probe.selected_module
            snapshot = probe.load_snapshot(prepared_probe, module_root=module_root)
            combine_effective_poms(prepared_probe.output_directory, effective_pom)
            worlds = load_module_worlds(
                prepared_probe.output_directory, module_root, build_jdk, tests=True
            )
            snapshot["moduleWorlds"] = worlds
            attempt.require_not_cancelled()
            return snapshot
        finally:
            prepared_probe.settings_file.unlink(missing_ok=True)

    def _create_project_from_snapshot(
        self,
        *,
        attempt: TestAttempt,
        session_root: Path,
        workspace: Any,
        module: Any,
        build_jdk: JavaToolchainCandidate,
        preferences: Any,
        effective_pom: Path,
        source_settings: Path | None,
        snapshot: dict[str, Any],
        maven_home: Path | None = None,
        probe_configuration: ProbeConfiguration | None = None,
        backend_model: dict | None = None,
    ) -> _FastTestProject:
        attempt.require_not_cancelled()
        target = next((m for m in snapshot.get("moduleWorlds", ()) if Path(m["module_root"]) == module.directory), {})
        if target:
            main_roots = tuple(map(Path, target["source_roots"]))
            test_roots = tuple(map(Path, target["test_source_roots"]))
        else:
            main_roots = self._paths(snapshot, "compileSourceRoots", module.directory)
            test_roots = self._paths(snapshot, "testCompileSourceRoots", module.directory)
        if not test_roots and not attempt.compile_scope:
            raise FastTestManagerError(
                "FAST_TEST_SOURCE_ROOTS_UNAVAILABLE",
                "The Maven Probe found no test Java source roots.",
                context={
                    "main_source_root_count": len(main_roots),
                    "test_source_root_count": len(test_roots),
                },
            )
        attempt.require_not_cancelled()
        main_output = Path(str(snapshot["outputDirectory"])).resolve(
            strict=False
        )
        test_output = Path(str(snapshot["testOutputDirectory"])).resolve(strict=False)
        main_classpath = self._paths(
            snapshot, "compileClasspathElements", module.directory
        )
        test_classpath = self._paths(
            snapshot, "testClasspathElements", module.directory
        )
        resource_roots = (
            *self._paths(
                snapshot, "preparedTestResourceDirectories" if "preparedTestResourceDirectories" in snapshot else "testResourceDirectories", module.directory
            ),
            *self._paths(snapshot, "preparedResourceDirectories" if "preparedResourceDirectories" in snapshot else "resourceDirectories", module.directory),
        )
        output_keys = {
            os.path.normcase(str(main_output)),
            os.path.normcase(str(test_output)),
        }
        main_dependencies = tuple(
            path
            for path in main_classpath
            if os.path.normcase(str(path)) not in output_keys
            and self._maven._jdt_dependency_facts(path)[0]
        )
        main_keys = {os.path.normcase(str(path)) for path in main_dependencies}
        test_dependencies = tuple(
            path
            for path in test_classpath
            if os.path.normcase(str(path)) not in output_keys
            and os.path.normcase(str(path)) not in main_keys
            and self._maven._jdt_dependency_facts(path)[0]
        )
        runtime_classpath = tuple(
            path
            for path in test_classpath
            if os.path.normcase(str(path)) not in output_keys
        )
        main_processing = snapshot.get("annotationProcessing")
        test_processing = snapshot.get("testAnnotationProcessing")
        test_runtime = snapshot.get("testRuntime")
        if not isinstance(main_processing, dict) or not isinstance(
            test_processing, dict
        ) or not isinstance(test_runtime, dict):
            raise FastTestManagerError(
                "FAST_TEST_PROCESSOR_MODEL_UNAVAILABLE",
                "The Probe omitted main/test Processor facts.",
            )
        runner_support = tuple(
            Path(str(value)).resolve(strict=True)
            for value in test_runtime.get(
                "runnerSupportClasspathElements", []
            )
        )
        runtime_classpath = tuple(
            dict.fromkeys((*runtime_classpath, *runner_support))
        )
        runner_support_provenance = {
            "maven_test_plugins": snapshot.get("selectedTestPlugins"),
            "selection_source": test_runtime.get(
                "runnerSupportSelectionSource"
            ),
            "selected_version": test_runtime.get(
                "runnerSupportSelectedVersion"
            ),
            "fallback_used": bool(
                test_runtime.get("runnerSupportFallbackUsed", False)
            ),
            "fallback_reason": test_runtime.get(
                "runnerSupportFallbackReason"
            ),
        }
        runner_support_provenance = {
            key: value
            for key, value in runner_support_provenance.items()
            if value is not None
        }
        effective_root = self._maven._read_effective_pom(effective_pom)
        effective_project = self._maven._select_effective_project(
            effective_root, module
        )
        main_scope = probe_compiler_scope(effective_project, snapshot)
        compiler_model, main_jdk, _ = compiler_environment(self._maven, main_scope, snapshot, build_jdk)
        if not compiler_model["native_legacy"] and (
            compiler_model["source_level"] not in SUPPORTED_JAVA_LEVELS
            or compiler_model["target_level"] not in SUPPORTED_JAVA_LEVELS
        ):
            raise FastTestManagerError(
                "FAST_TEST_JAVA_LEVEL_UNSUPPORTED",
                "Fast Test supports Java 8 through 26 source/target levels.",
                context={
                    "source_level": compiler_model["source_level"],
                    "target_level": compiler_model["target_level"],
                },
            )
        test_scope = probe_compiler_scope(effective_project, snapshot, test=True)
        test_model, test_jdk, _ = compiler_environment(self._maven, test_scope, snapshot, build_jdk, test=True)
        if not test_model["native_legacy"] and (
            test_model["source_level"] not in SUPPORTED_JAVA_LEVELS
            or test_model["target_level"] not in SUPPORTED_JAVA_LEVELS
        ):
            raise FastTestManagerError("FAST_TEST_JAVA_LEVEL_UNSUPPORTED",
                "The bundled JDT supports Java 8 through 26 test source/target levels.",
                context={"scope": "test", **test_model})
        for label, processing in (
            ("main", main_processing),
            ("test", test_processing),
        ):
            if processing.get("discoveryMode") not in {
                "DISABLED",
                "IMPLICIT_COMPILE_CLASSPATH",
                "EXPLICIT_PROCESSOR_PATH",
            }:
                if (processing.get("discoveryMode") == "EXECUTION_CONFIG_UNRESOLVED" and
                        snapshot.get(("compiler" if label == "main" else "testCompiler") + "NativeSourcePasses")):
                    continue  # Maven will execute the distinct source selections with their own processor settings.
                raise FastTestManagerError(
                    "FAST_TEST_PROCESSOR_MODEL_UNSUPPORTED",
                    f"Fast Test cannot reproduce the {label} Processor discovery mode.",
                    context={"scope": label, "discovery_mode": processing.get("discoveryMode")},
                )
        unsupported_test_compiler = test_runtime.get(
            "unsupportedTestCompilerConfigurationNames", []
        )
        unsupported_test_compiler = [
            value
            for value in unsupported_test_compiler
            if value not in {
                "testCompile.parameters", "testParameters", "testCompile.proc",
                "testCompile.enablePreview", "enablePreview",
                "testCompile.annotationProcessorPaths",
                "testCompile.annotationProcessorPathsUseDepMgmt",
                "testCompile.annotationProcessors",
                # Maven's stale-source selection does not configure JDT's builder.
                "testCompile.useIncrementalCompilation",
                "testCompile.skip",
                "testRelease", "testSource", "testTarget", "testEncoding",
                "testCompile.release", "testCompile.source", "testCompile.target", "testCompile.encoding",
                "testIncludes", "testExcludes", "testCompile.testIncludes", "testCompile.testExcludes",
                # TestCompilerMojo uses testIncludes/testExcludes, not these inherited main fields.
                "testCompile.includes", "testCompile.excludes",
            }
        ]
        unsupported_test_compiler = self._unshared_test_compiler_configuration(
            test_scope,
            unsupported_test_compiler,
            compiler_model=test_model,
        )
        (
            unsupported_test_compiler,
            worker_min_heap_mb,
            worker_max_heap_mb,
        ) = self._compiler_argument_compatibility(
            main_scope,
            unsupported_test_compiler,
            test_project=test_scope,
            native_maven=any(m.get("native_compile", {}).get("maven") for m in snapshot.get("moduleWorlds", ())),
        )
        if any(m.get("native_compile", {}).get("maven") for m in snapshot.get("moduleWorlds", ())):
            # The native session executes Maven's selected compiler configurations;
            # they no longer need a second JDT-specific interpretation here.
            unsupported_test_compiler = []
        if unsupported_test_compiler:
            raise FastTestManagerError(
                "FAST_TEST_COMPILER_CONFIGURATION_UNSUPPORTED",
                "Fast Test cannot reproduce this test compiler configuration.",
                context={
                    "unsupported_configuration_names": list(
                        unsupported_test_compiler
                    )[:16]
                },
            )
        local_outputs = tuple(
            m[key] for m in snapshot.get("moduleWorlds", ())
            for key in ("output_directory", "test_output_directory"))
        main_processor_paths = processor_path(main_processing, local_outputs=local_outputs,
                                              compiler_major=main_jdk.major_version)
        attempt.require_not_cancelled()
        processor_entries, lombok = jdt_processor_paths(main_processing, main_processor_paths, local_outputs=local_outputs)
        method_parameters = compiler_parameters(main_scope)
        target_level = snapshot.get("compilerHighestTarget") or int(compiler_model["target_level"])
        if target.get("target_java_home"):
            target_java_home = Path(target["target_java_home"])
            release_level = target.get("release_level")
        elif compiler_model["native_legacy"]:
            target_java_home, release_level = main_jdk.home, None
        else:
            try:
                target_java_home, release_level = resolve_compile_platform(
                    main_jdk.home,
                    compiler_major=main_jdk.major_version,
                    target_level=target_level,
                    release_level=compiler_model["release_level"],
                    preferred=tuple(
                        path for paths in preferences.jdk_homes_by_name.values() for path in paths
                    ),
                )
            except JdtCompileError as error:
                raise FastTestManagerError(
                    "FAST_TEST_TARGET_JDK_UNAVAILABLE",
                    str(error),
                    context={"target_level": target_level},
                ) from error
        # A newer toolchain may produce classes the Maven JVM cannot load.
        # Explicit Runner and Surefire choices still win in run_test_executions.
        runner = build_jdk
        if max(target_level, test_model["target_level"]) > (build_jdk.major_version or 0):
            runner = max((main_jdk, test_jdk), key=lambda jdk: jdk.major_version or 0)
        dependency_keys = {
            os.path.normcase(str(path))
            for path in (*main_dependencies, *test_dependencies)
        }
        upstream_source_roots = tuple(
            root
            for item in workspace.modules
            if item.directory != module.directory
            and os.path.normcase(str(item.output_directory)) in dependency_keys
            for root in (
                item.directory / "src/main/java",
                item.directory / "src/test/java",
            )
            if root.is_dir()
        )
        # Only original persistent configuration, not the temporary effective
        # POM or resource files used to construct the model.
        configuration_inputs = tuple(dict.fromkeys((
            workspace.root_pom, module.pom_file,
            *(item.pom_file for item in workspace.modules),
            *(Path(m["module_root"]) / "pom.xml" for m in snapshot.get("moduleWorlds", ())),
            source_settings if source_settings is not None else Path.home() / ".m2/settings.xml",
            *((maven_home / "conf/settings.xml",) if maven_home is not None else ()),
            *(workspace.build_root / ".mvn" / name for name in ("maven.config", "jvm.config", "extensions.xml")),
        )))
        executions = tuple(test_runtime.get("executions", ()))
        configuration_inputs += tuple(Path(path) for execution in executions for path in execution.get("configurationFiles", ()))
        world = JavaTestBuildWorld(
            build_system="maven",
            build_preferences=preferences.cache_values(),
            project_root=workspace.project_root,
            module_root=module.directory,
            main_source_roots=main_roots,
            test_source_roots=test_roots,
            main_output=main_output,
            test_output=test_output,
            main_dependencies=main_dependencies,
            test_dependencies=test_dependencies,
            test_runtime_classpath=runtime_classpath,
            resource_roots=tuple(resource_roots),
            target_java_home=target_java_home,
            source_encoding=self._maven._source_encoding(main_scope),
            source_level=compiler_model["source_level"],
            target_level=target.get("target_level", target_level),
            release_level=release_level,
            generated_source_directory=Path(snapshot["generatedSourceOutputDirectory"])
                if snapshot.get("generatedSourceOutputDirectory") else None,
            processor_source_roots=tuple(Path(p) for p in snapshot["compileSourceRoots"]),
            **main_module_fields(target),
            test_use_module_path=bool(snapshot.get("jpms", {}).get("main", {}).get("moduleName")) and
                all(e.get("useModulePath", True) for e in executions),
            method_parameters=method_parameters,
            processor_entries=processor_entries,
            **processor_settings(main_processing),
            lombok_entries=lombok,
            java_agents=(),
            extra_worker_jvm_arguments=(),
            test_java_executable=runner.java_executable,
            test_framework=None,
            test_working_directory=module.directory,
            test_classes_directories=(test_output,),
            runner_environment={},
            test_executions=executions,
            javac_executable=main_jdk.javac_executable,
            configuration_inputs=tuple(dict.fromkeys((*configuration_inputs, *descriptor_inputs(snapshot.get("moduleWorlds", ()))))),
            configuration_environment_names=maven_environment_references(
                maven_configuration_files(workspace.project_root, configuration_inputs)),
            upstream_source_roots=upstream_source_roots,
            worker_min_heap_mb=worker_min_heap_mb,
            worker_max_heap_mb=worker_max_heap_mb,
            runner_support_provenance=runner_support_provenance,
            modules=tuple(snapshot.get("moduleWorlds", ())),
            backend_selection=backend_selection(backend_model, target),
            skipped_compiler_checks=skipped_compiler_checks(
                snapshot.get("moduleWorlds", ()), include_tests=True
            ),
            skipped_build_steps=skipped_preparation_steps(snapshot.get("moduleWorlds", ())),
        )
        if world.modules:
            own_outputs = {str(main_output), str(test_output)}
            world = replace(world,
                main_source_roots=tuple(Path(p) for m in world.modules for p in m["source_roots"]),
                test_runtime_classpath=tuple(Path(p) for p in snapshot["testClasspathElements"] if p not in own_outputs) + runner_support,
                resource_roots=tuple(resource_roots),
            )
        if probe_configuration is not None:
            world = probe_configuration.bind(world, native=(snapshot,))
        result = self._start_build_world(
            attempt=attempt,
            world=world,
            build_jdk=build_jdk,
        )
        shutil.rmtree(session_root, ignore_errors=True)
        with self._lock:
            self._pending_roots.discard(session_root)
        return result

    def _start_build_world(
        self,
        *,
        attempt: TestAttempt,
        world: JavaTestBuildWorld,
        build_jdk: JavaToolchainCandidate,
    ) -> _FastTestProject:
        attempt.require_not_cancelled()
        if world.configuration_stamps is None:
            world = replace(world, configuration_stamps=self._cache.input_snapshot(world))
        fresh_model = not world.compilation_configuration
        if fresh_model:
            world = replace(world, compilation_configuration=test_compilation_configuration(world))
        observation.environment(**world.compile_environment)
        attempt.compile_details.update(compile_details(world.compilation_configuration, world.backend_selection))
        configuration_snapshot = self._cache.model_snapshot(world)
        from .runtime_preparation import prepared_runtime

        candidate = worker_java = None
        if world.compilation_configuration.get("gradle_native") or world.compilation_configuration.get("maven_native"):
            attempt.compile_backend = "maven_native" if world.compilation_configuration.get("maven_native") else "gradle_native"
        else:
            candidate, worker_java = prepared_runtime(
                (build_jdk.home, world.target_java_home),
                check_request=attempt.require_not_cancelled,
            )
            observation.worker_selected(worker_java)
        from .jdt_compilation import reuse_compile_session

        previous = self._project
        if previous is not None and reuse_compile_session(
            previous.workspace_lease, previous.compiler, world.compilation_configuration,
            candidate=candidate, worker_java=worker_java, resource_modules=world.modules,
            build_java_home=build_jdk.home,
        ):
            observation.workspace_claimed(True, "live_session")
            self._cache.save(world, build_jdk, configuration_snapshot=configuration_snapshot)
            project = self._project_from_world(world=world, build_jdk=build_jdk,
                compiler=previous.compiler, workspace=previous.workspace_lease,
                configuration_snapshot=configuration_snapshot, compile_backend=attempt.compile_backend,
                worker_java=worker_java)
            project.test_attempts = previous.test_attempts
            project.published_main = previous.published_main
            return project
        self._drop_project()
        workspace, compiler = self._open_compiler(world.build_system, world, world.compilation_configuration,
                                                 candidate, worker_java, build_jdk)
        return self._run_compiler_initialization_transaction(
            attempt=attempt,
            compiler=compiler,
            finish=lambda full: self._finish_build_world(
                attempt=attempt,
                full=full,
                compiler=compiler,
                world=world,
                build_jdk=build_jdk,
                workspace=workspace,
                configuration_snapshot=configuration_snapshot,
                worker_java=worker_java,
            ),
            reuse_workspace=workspace.reusable,
            reuse_source_mirror=workspace.source_mirror_reusable,
            **({"probe_refreshed": True} if fresh_model and attempt.compile_backend in {"gradle_native", "maven_native"} else {}),
        )

    def _run_compiler_initialization_transaction(
        self,
        *,
        attempt: TestAttempt,
        compiler: PersistentJdtCompileSession | NativeCompileSession,
        finish: Any,
        reuse_workspace: bool = False,
        reuse_source_mirror: bool = False,
        probe_refreshed: bool = False,
    ) -> _FastTestProject:
        published = False
        with self._lock:
            self._initializing_compiler = compiler
        try:
            if isinstance(compiler, (ModuleCompileSession, NativeCompileSession)):
                compiler.main_only = attempt.compile_scope == "main"
            # Reopened JDT projects enter the same scan/build path as a live
            # session. A source error there must not tear down a healthy Worker.
            if reuse_workspace and isinstance(compiler, ModuleCompileSession):
                full = compiler.start(reuse_workspace=True, build_on_reuse=False)
            else:
                attempt.state = "compiling"
                full = initialize_compile_session(compiler, reuse_workspace=reuse_workspace,
                                                 reuse_source_mirror=reuse_source_mirror,
                                                 **({"probe_refreshed": True} if probe_refreshed else {}))
            attempt.record_compilation(full)
            project = finish(full)
            with self._lock:
                attempt.require_not_cancelled()
                if self._initializing_compiler is not compiler:
                    raise FastTestManagerError(
                        "JDT_TEST_COMPILER_OWNERSHIP_LOST",
                        "The initializing JDT compiler ownership changed.",
                    )
                self._initializing_compiler = None
                published = True
            return project
        except JdtCompileError as error:
            if "lombok" in attempt.compile_details:
                error.context["lombok"] = attempt.compile_details["lombok"]
            raise
        finally:
            with self._lock:
                if self._initializing_compiler is compiler:
                    self._initializing_compiler = None
            if not published:
                compiler.close()

    def _finish_build_world(
        self,
        *,
        attempt: TestAttempt,
        full: Any,
        compiler: PersistentJdtCompileSession | NativeCompileSession,
        world: JavaTestBuildWorld,
        build_jdk: JavaToolchainCandidate,
        workspace: Any,
        configuration_snapshot: dict[str, Any],
        worker_java=None,
    ) -> _FastTestProject:
        attempt.require_not_cancelled()
        post = MavenTestPost.create(world, compiler, configuration_snapshot)
        if post:
            post.observe(full)
        if isinstance(compiler, ModuleCompileSession) and workspace.reusable:
            if workspace.refresh_tests:
                compiler.save_source_index()
            workspace.mark_initialized()
        elif not full.compile_ok:
            prefix = "JDT" if attempt.compile_scope else "JDT_TEST"
            raise FastTestManagerError(
                prefix + ("_COMPILE_FAILED" if workspace.reusable else "_FULL_COMPILE_FAILED"),
                "JDT compilation failed on reopen." if workspace.reusable else "The initial JDT FULL build failed.",
                context={
                    "error_count": full.error_count,
                    **({"lombok": attempt.compile_details["lombok"]} if "lombok" in attempt.compile_details else {}),
                    "diagnostics": list(full.diagnostics),
                    "diagnostics_truncated": full.diagnostics_truncated,
                },
            )
        else:
            accept_compile_session(compiler, workspace)
        if not temporary_fallback(world.backend_selection):
            self._cache.save(world, build_jdk, configuration_snapshot=configuration_snapshot)
        attempt.require_not_cancelled()
        return self._project_from_world(world=world, build_jdk=build_jdk, compiler=compiler,
            workspace=workspace, configuration_snapshot=configuration_snapshot, compile_backend=attempt.compile_backend,
            test_post=post, worker_java=worker_java)

    @staticmethod
    def _project_from_world(*, world, build_jdk, compiler, workspace, configuration_snapshot, compile_backend,
                            test_post=None, worker_java=None):
        post = test_post or MavenTestPost.create(world, compiler, configuration_snapshot)
        classpath = (
            *(compiler.runtime_classpath(world.resource_roots) if compile_backend in {"gradle_native", "maven_native"}
              else (path for path in world.resource_roots if path.is_dir())),
            *(compiler.runtime_classpath(world.test_runtime_classpath) if world.modules else world.test_runtime_classpath),
        )
        return _FastTestProject(
            build_system=world.build_system,
            project_root=world.project_root,
            module_root=world.module_root,
            build_jdk=build_jdk,
            test_java_executable=world.test_java_executable,
            test_framework=world.test_framework,
            test_working_directory=world.test_working_directory,
            runner_environment={**JavaToolchainResolver.maven_environment(build_jdk), **world.runner_environment},
            runner_jvm_arguments=world.test_jvm_arguments,
            test_use_module_path=world.test_use_module_path,
            prepared_test_outputs=tuple(output for module in world.modules
                                        for output in module.get("prepared_test_outputs", {}).values()),
            test_run_order=world.test_run_order,
            skipped_compiler_checks=world.skipped_compiler_checks,
            skipped_build_steps=world.skipped_build_steps,
            test_executions=world.test_executions,
            framework_options=world.framework_options,
            compiler=compiler,
            test_post=post,
            compile_details=compile_details(world.compilation_configuration, world.backend_selection),
            compile_environment={**world.compile_environment, **observation.worker_environment(worker_java)},
            runtime_classpath=post.classpath(classpath) if post else classpath,
            upstream_source_roots=world.upstream_source_roots,
            runner_support_provenance=dict(
                world.runner_support_provenance
            ),
            session_root=workspace.root,
            workspace_lease=workspace,
            configuration_snapshot=configuration_snapshot,
        )

    @staticmethod
    def _formal_resource_manifest(
        world: JavaTestBuildWorld,
    ) -> dict[str, str]:
        result: dict[str, str] = {}
        for prefix, root in (
            ("main", world.main_output),
            ("test", world.test_output),
        ):
            for path in sorted(root.rglob("*")):
                if path.is_file() and path.suffix != ".class":
                    result[
                        f"{prefix}/{path.relative_to(root).as_posix()}"
                    ] = hashlib.sha256(path.read_bytes()).hexdigest()
        return result


    def _select_build_jdk(
        self,
        preferences: Any,
        cwd: Path,
        log: Path,
        attempt: TestAttempt,
    ) -> JavaToolchainCandidate:
        for candidate in self._java.candidates(
            preferences=preferences,
            explicit_reference=None,
            for_build=True,
        ):
            if not candidate.has_runtime or not candidate.has_compiler:
                continue
            offset = log.stat().st_size if log.is_file() else 0
            result = self._supervisor.run(
                self._java.probe_spec(
                    candidate,
                    cwd=cwd,
                    output_capture=log,
                    operation_name="fast_test_java_probe",
                ),
                owner=attempt.owner,
            )
            if not result.succeeded:
                continue
            compiler_offset = log.stat().st_size if log.is_file() else 0
            compiler_result = self._supervisor.run(
                self._java.compiler_probe_spec(
                    candidate,
                    cwd=cwd,
                    output_capture=log,
                    operation_name="fast_test_javac_probe",
                ),
                owner=attempt.owner,
            )
            if not compiler_result.succeeded:
                continue
            java_output = self._read_log_segment(log, offset, compiler_offset)
            compiler_output = self._read_log_segment(
                log,
                compiler_offset,
                log.stat().st_size if log.is_file() else compiler_offset,
            )
            java_major = (
                JavaToolchainCandidate.parse_major_version_output(java_output)
                or candidate.major_version
            )
            compiler_major = (
                JavaToolchainCandidate.parse_compiler_major_version_output(
                    compiler_output
                )
                or candidate.compiler_major_version
            )
            if (
                java_major is not None
                and compiler_major is not None
                and java_major >= 8
                and compiler_major >= 8
            ):
                selected = replace(candidate, detected_major_version=java_major,
                                   detected_compiler_major_version=compiler_major)
                observation.build_selected(selected)
                return selected
        raise FastTestManagerError(
            "FAST_TEST_BUILD_JDK_UNAVAILABLE",
            "Fast Test requires a usable project build JDK.",
        )

    def _preferences(self, attempt, project):
        return apply_build_preferences(
            self._idea.import_preferences(project),
            build_java_home=attempt.build_java_home, maven_home=attempt.maven_home,
            maven_settings=attempt.maven_settings,
        )

    def _unshared_test_compiler_configuration(
        self,
        project: ET.Element,
        names: Sequence[str],
        *,
        compiler_model: dict[str, Any],
    ) -> list[str]:
        if not names:
            return []
        plugin = self._maven._find_build_plugin(
            project, "maven-compiler-plugin"
        )
        if plugin is None:
            return list(names)
        values: dict[str, list[str]] = {}
        direct = plugin.find("./{*}configuration")
        if direct is not None:
            for item in direct:
                field = self._maven._local_name(item.tag)
                value = (item.text or "").strip()
                if value:
                    values.setdefault(field, []).append(value)
                    values.setdefault(f"testCompile.{field}", []).append(value)

        source_level = int(compiler_model["source_level"])
        target_level = int(compiler_model["target_level"])
        expected_levels = {
            "testSource": source_level,
            "testTarget": target_level,
            "testCompile.source": source_level,
            "testCompile.target": target_level,
        }
        expected_encoding = self._maven._source_encoding(
            project, require_host_codec=False
        ).casefold()

        def shared(name: str) -> bool:
            observed = values.get(name, [])
            if jdt_preference(name, observed):
                return True
            if not observed:
                return False
            if name in expected_levels:
                expected = expected_levels[name]
                normalized: set[int] = set()
                for value in observed:
                    try:
                        normalized.add(
                            int(
                                value.split(".", 2)[1]
                                if value.startswith("1.")
                                else value.split(".", 1)[0]
                            )
                        )
                    except (ValueError, IndexError):
                        return False
                return normalized == {expected}
            if name in {"testEncoding", "testCompile.encoding"}:
                return {value.casefold() for value in observed} == {
                    expected_encoding
                }
            if name in {"testOptimize", "testCompile.optimize"}:
                return {
                    value.casefold() for value in observed
                } <= {"true", "false"}
            if name in {"testFork", "testCompile.fork"}:
                return {
                    value.casefold() for value in observed
                } <= {"true", "false"}
            if name == "testShowWarnings":
                # Development compilation collects errors only and always
                # retains debug attributes, independently of native preferences.
                return {value.casefold() for value in observed} <= {"true", "false"}
            if name in {"testCompile.generatedSourcesDirectory", "testCompile.generatedTestSourcesDirectory"}:
                # The Probe exports each active goal's resolved generated output
                # directory; both compilation paths use it for source origins.
                return True
            if name in {
                "testMaxmem",
                "testCompile.maxmem",
                "testMeminitial",
                "testCompile.meminitial",
            }:
                return all(
                    parse_maven_memory_megabytes(value) is not None
                    for value in observed
                )
            return False

        return [name for name in names if not shared(str(name))]


    def _compiler_argument_compatibility(
        self,
        project: ET.Element,
        unsupported_test_configuration: Sequence[str],
        *,
        test_project: ET.Element,
        native_maven: bool = False,
    ) -> tuple[list[str], int, int]:
        compiler = self._maven._find_build_plugin(
            project, "maven-compiler-plugin"
        )
        main_profile = self._maven._compiler_argument_profile(
            self._maven._compiler_configurations(compiler)
        )
        test_compiler = self._maven._find_build_plugin(test_project, "maven-compiler-plugin")
        test_configurations = self._maven._compiler_configurations(test_compiler)
        test_profile = self._maven._compiler_argument_profile(test_configurations)
        remaining = list(unsupported_test_configuration)
        argument_configuration_names = {
            "testCompile.compilerArgs",
            "testCompile.compilerArgument",
            "testCompile.compilerArguments",
        }
        if native_maven or (test_profile.decisions and not test_profile.unresolved_arguments):
            remaining = [
                value
                for value in remaining
                if value not in argument_configuration_names
            ]
        unresolved = (
            *main_profile.unresolved_arguments,
            *test_profile.unresolved_arguments,
        )
        if unresolved and not native_maven:
            raise FastTestManagerError(
                "FAST_TEST_COMPILER_ARGUMENT_UNSUPPORTED",
                "Fast Test cannot reproduce one or more compiler arguments.",
                context={
                    "unresolved_argument_count": len(unresolved),
                    "argument_categories": ["compiler_extension"],
                },
            )
        worker_min_heap_mb = max(
            main_profile.worker_min_heap_mb,
            test_profile.worker_min_heap_mb,
        )
        worker_max_heap_mb = max(
            main_profile.worker_max_heap_mb,
            test_profile.worker_max_heap_mb,
        )
        compiler = self._maven._find_build_plugin(
            project, "maven-compiler-plugin"
        )
        main_structured = self._maven._structured_compiler_heap(
            self._maven._compiler_configurations(compiler)
        )
        test_structured = self._maven._structured_compiler_heap(
            test_configurations
        )
        worker_min_heap_mb = max(
            worker_min_heap_mb,
            main_structured[0],
            test_structured[0],
        )
        worker_max_heap_mb = max(
            worker_max_heap_mb,
            main_structured[1],
            test_structured[1],
        )
        if worker_min_heap_mb > worker_max_heap_mb:
            raise FastTestManagerError(
                "FAST_TEST_COMPILER_ARGUMENT_UNSUPPORTED",
                "Compiler JVM Xms exceeds Xmx.",
                context={
                    "unresolved_argument_count": 0,
                    "argument_categories": ["compiler_process_memory"],
                },
            )
        return remaining, worker_min_heap_mb, worker_max_heap_mb

    @staticmethod
    def _read_log_segment(path: Path, start: int, end: int) -> str:
        try:
            with path.open("rb") as stream:
                stream.seek(max(0, start))
                return stream.read(max(0, end - start)).decode(
                    "utf-8", errors="replace"
                )
        except OSError:
            return ""

    @staticmethod
    def _select_target_java(
        preferences: Any,
        build_jdk: JavaToolchainCandidate,
        *,
        target_level: int,
    ) -> Path:
        candidates: list[Path] = [build_jdk.home]
        for homes in preferences.jdk_homes_by_name.values():
            candidates.extend(homes)
        try:
            return select_target_system_home(candidates, target_level)
        except JdtCompileError as error:
            if error.error_code != "JDT_TARGET_PLATFORM_UNAVAILABLE":
                raise
            raise FastTestManagerError(
                "FAST_TEST_TARGET_JDK_UNAVAILABLE", str(error), context=error.context,
            ) from error

    def _select_maven(
        self,
        preferences: Any,
        root: Path,
        build_jdk: JavaToolchainCandidate,
        log: Path,
        attempt: TestAttempt,
    ) -> Any:
        environment = JavaToolchainResolver.maven_environment(build_jdk)
        for candidate in self._maven_tools.candidates(
            project_root=root, preferences=preferences,
            explicit_home=preferences.custom_maven_home if attempt.maven_home else None,
        ):
            result = self._supervisor.run(
                self._maven_tools.probe_spec(
                    candidate,
                    cwd=root,
                    environment=environment,
                    output_capture=log,
                ),
                owner=attempt.owner,
            )
            if result.succeeded:
                return candidate
        raise FastTestManagerError(
            "MAVEN_NOT_FOUND",
            "No usable Maven installation was found for Fast Test.",
        )

    @staticmethod
    def _paths(
        snapshot: dict[str, Any],
        field: str,
        module_root: Path,
    ) -> tuple[Path, ...]:
        values = snapshot.get(field)
        if not isinstance(values, list) or not all(
            isinstance(value, str) and value for value in values
        ):
            raise FastTestManagerError(
                "MAVEN_PROBE_OUTPUT_INVALID",
                f"The Probe field {field} is invalid.",
            )
        paths: list[Path] = []
        for value in values:
            path = Path(value)
            if not path.is_absolute():
                path = module_root / path
            resolved = path.expanduser().resolve(strict=False)
            if resolved.exists():
                paths.append(resolved)
        return tuple(dict.fromkeys(paths))

    @staticmethod
    def _freeze_sources(destination: Path, roots: Sequence[Path]) -> tuple[Path, ...]:
        frozen: list[Path] = []
        for index, root in enumerate(roots):
            target = destination / str(index)
            target.mkdir(parents=True, exist_ok=False)
            for source in sorted(root.rglob("*.java")):
                relative = source.relative_to(root)
                output = target / relative
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, output)
            frozen.append(target)
        return tuple(frozen)

    @staticmethod
    def _freeze_trees(
        destination: Path, roots: Sequence[Path]
    ) -> tuple[Path, ...]:
        frozen: list[Path] = []
        for index, root in enumerate(roots):
            target = destination / str(index)
            target.mkdir(parents=True, exist_ok=False)
            if root.is_dir():
                for source in sorted(root.rglob("*")):
                    if not source.is_file():
                        continue
                    output = target / source.relative_to(root)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, output)
            frozen.append(target)
        return tuple(frozen)

    @staticmethod
    def _resolve_sources(
        project: _FastTestProject,
        requested: Sequence[str],
    ) -> tuple[Path, ...]:
        if len(requested) > 16:
            raise FastTestManagerError(
                "INVALID_SOURCE_FILES",
                "One Fast Test accepts at most 16 explicit source files.",
            )
        result: list[Path] = []
        allowed = (
            *project.compiler.source_roots,
            *project.compiler.test_source_roots,
        )
        if isinstance(project.compiler, ModuleCompileSession):
            allowed = project.compiler.workspace_source_roots()
        upstream_roots = tuple(
            getattr(project, "upstream_source_roots", ())
        )
        for value in requested:
            source = (project.project_root / value).resolve(strict=False)
            is_target_source = any(
                source.is_relative_to(root) for root in allowed
            )
            is_upstream_source = any(
                source.is_relative_to(root)
                for root in upstream_roots
            )
            if (
                source.suffix not in getattr(project.compiler, "source_suffixes", (".java",))
                or not (is_target_source or is_upstream_source)
            ):
                raise FastTestManagerError(
                    "SOURCE_OUTSIDE_TEST_BUILD_WORLD",
                    "A Fast Test source is outside the target/upstream Test Build World.",
                )
            if source.is_symlink():
                raise FastTestManagerError(
                    "SOURCE_LINK_UNSUPPORTED",
                    "A Fast Test source may not be a symbolic link.",
                )
            if is_target_source:
                result.append(source)
        return tuple(dict.fromkeys(result))

    def _drop_project(self) -> None:
        project = self._project
        self._project = None
        if project is not None:
            project.close()

    @staticmethod
    def _retain_test_attempt(
        project: _FastTestProject,
        directory: Path,
        *,
        failed: bool,
    ) -> None:
        project.test_attempts.append((directory, failed))
        failures = [item for item in project.test_attempts if item[1]]
        successes = [item for item in project.test_attempts if not item[1]]
        retained = set(failures[-8:] + successes[-1:])
        next_items: list[tuple[Path, bool]] = []
        for item in project.test_attempts:
            if item in retained:
                next_items.append(item)
            else:
                shutil.rmtree(item[0], ignore_errors=True)
        project.test_attempts[:] = next_items

    @staticmethod
    def _error_next_step(error: BaseException) -> str | None:
        code = str(getattr(error, "error_code", ""))
        if hint := getattr(error, "context", {}).get("suggested_next_step"):
            return hint
        if isinstance(error, ProbeConfigurationChanged):
            return error.suggested_next_step
        if code == "GRADLE_TEST_TASK_AMBIGUOUS":
            return "Select a gradle_test_task from the reported candidates."
        if code in {
            "MAVEN_PROBE_INTEGRITY_MISMATCH",
            "JDT_CANDIDATE_INTEGRITY_MISMATCH",
            "JDT_CANDIDATE_INSTALL_FAILED",
        }:
            return (
                "Repair or reinstall the bundled joLink build assets, then "
                "retry without changing the project or test input."
            )
        return None

    @staticmethod
    def _bootstrap_timeout_error(
        operation: Any,
        *,
        attempt: TestAttempt,
        stage: str,
        log: Path,
    ) -> FastTestManagerError:
        termination = getattr(operation, "termination", None)
        return FastTestManagerError(
            "FAST_TEST_BOOTSTRAP_TIMEOUT",
            "The one-time Fast Test Build World Bootstrap timed out.",
            context={
                "stage": stage,
                "timed_out": True,
                "timeout_ms": round(
                    float(
                        getattr(
                            attempt,
                            "bootstrap_timeout_seconds",
                            _DEFAULT_BOOTSTRAP_TIMEOUT_SECONDS,
                        )
                    )
                    * 1000
                ),
                "termination_forced": bool(
                    getattr(termination, "forced", False)
                ),
                "remaining_process_count": len(
                    getattr(termination, "remaining_pids", ())
                ),
                "bootstrap_log_tail": _redacted_build_log_tail(log),
            },
        )

    def _cleanup_pending_roots(self) -> None:
        with self._lock:
            roots = tuple(self._pending_roots)
            self._pending_roots.clear()
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)

    def close(self, *, deadline: float | None = None) -> bool:
        effective_deadline = (
            deadline if deadline is not None else time.monotonic() + 5.0
        )
        with self._lock:
            self._closed = True
            active = self._active
            compiler = (
                self._project.compiler
                if self._project is not None
                else self._initializing_compiler
            )
            if active is not None and not active.done.is_set():
                active.cancel_requested = True
        if compiler is not None and active is not None and not active.done.is_set():
            compiler.interrupt("FAST_TEST_SHUTDOWN")
        if active is not None and not active.done.is_set():
            self._supervisor.cancel(
                active.owner, deadline=effective_deadline
            )
            active.done.wait(max(0.0, effective_deadline - time.monotonic()))
        if active is not None and not active.done.is_set():
            return False
        self._drop_project()
        self._cleanup_pending_roots()
        return self._runner.close(deadline=effective_deadline)


__all__ = [
    "FastTestManager",
    "FastTestManagerError",
    "TestAttempt",
]
