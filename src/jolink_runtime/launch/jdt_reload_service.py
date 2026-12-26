"""Background Runtime reload: changed sources, JavaBuilder delta, JDWP apply."""

from __future__ import annotations

import logging
import time
from typing import Any

from ..core.models import RuntimeAction, RuntimeResult
from ..adapters.java.jdwp_client import JDWPCommandOutcomeUnknown, JDWPCommandRejected
from . import compile_observation as observation
from .controller import LaunchCancelled
from .jdt_compile_session import JdtCompileError
from .main_outputs import MainOutputs
from .compiler_profile import compiler_check_warnings
from .project_session import JavaProjectSession, ProjectSessionError, ReloadStage
from .reload_coordinator import BackgroundReloadCoordinator
from .jdt_launch_service import JdtLaunchService


class JdtReloadService:
    def __init__(self, logger: logging.Logger) -> None:
        self._coordinator = BackgroundReloadCoordinator(logger)
        self._restart_attempt = None

    def restart_waiter(self, initial):
        from .application_wait import ApplicationWait

        if self._restart_attempt is None:
            return None
        session, attempt = self._restart_attempt
        if attempt.attempt_id != initial.get("reload_id"):
            return None

        def pending():
            with session._lock:
                return attempt.finished_at is None or not attempt.result_recorded

        def result():
            with session._lock:
                payload = {
                    **initial, **attempt.result_data,
                    "applied": attempt.applied, "apply_method": attempt.apply_method,
                    "stage": attempt.stage.value,
                    **(session.workspace_wait() if session.active_reload is attempt else {}),
                }
                if attempt.finished_at is not None:
                    payload.pop("suggested_next_step", None)
                    if "suggested_next_step" in attempt.result_data:
                        payload["suggested_next_step"] = attempt.result_data["suggested_next_step"]
                return payload

        return ApplicationWait(pending=pending, result=result,
            stage=lambda: "waiting_for_workspace" if session.waiting_for else attempt.stage.value)

    def observe_restart(self, snapshot):
        """Carry the existing operation across a full project's session replacement."""
        if self._restart_attempt is None:
            return snapshot
        session, attempt = self._restart_attempt
        with session._lock:
            if attempt.result_data.get("attempt_id") != snapshot.get("attempt_id"):
                return snapshot
            status = session.public_status()
        for field in ("active_operation", "last_reload"):
            if status[field] is not None and snapshot.get(field) is None:
                snapshot[field] = status[field]
                if field == "active_operation":
                    # Closing the replaced session is not cancellation of the new launch.
                    snapshot[field]["cancel_requested"] = snapshot.get("cancel_requested", False)
        return snapshot

    def start(
        self, runtime: Any, action: RuntimeAction, *, attempt_id: str,
        generation: int, prepared: Any, project_session: JavaProjectSession,
        restart: bool = False,
    ) -> RuntimeResult:
        configuration_error = None if restart else JdtLaunchService.configuration_rejection(prepared)
        if configuration_error is not None:
            return configuration_error
        compiler = project_session.compile_session
        if compiler is None or not compiler.ready:
            return RuntimeResult(ok=False, error="JDT is not running.",
                data={"error_code": "JDT_SESSION_NOT_READY", "applied": False})
        if not restart and runtime._active_suspension is not None:
            return RuntimeResult(ok=False, error="Resume before reload.",
                data={"error_code": "ACTIVE_SUSPENSION_EXISTS", "applied": False})
        if not restart and (runtime._armed_breakpoint_requests or runtime._armed_exception_requests):
            return RuntimeResult(ok=False, error="Finish the active debug wait before reload.",
                data={"error_code": "ACTIVE_DEBUG_REQUESTS_REMAIN", "applied": False})
        try:
            sources = () if restart else runtime._resolve_jdt_reload_sources(
                prepared.jdt_build_world_plan, getattr(action, "source_files", None)
            )
            attempt = project_session.begin_reload(
                "", source_files=sources, background=True
            )
            attempt.operation = "restart" if restart else "reload"
            if restart:
                self._restart_attempt = (project_session, attempt)
        except (JdtCompileError, OSError, ProjectSessionError) as error:
            return RuntimeResult(ok=False, error=str(error), data={
                "error_code": getattr(error, "error_code", "JDT_RELOAD_FAILED"),
                "applied": False,
            })
        self._coordinator.start(
            project_session=project_session,
            reload_attempt=attempt,
            source_fingerprint="",
            update_lock=runtime._update_lock,
            operation=lambda: self.apply(runtime, compiler, prepared,
                                         project_session, attempt, sources,
                                         restart=restart, action=action, attempt_id=attempt_id),
        )
        return RuntimeResult(ok=True, data={
            "status": "restart_started" if restart else "reload_started", "reload_id": attempt.attempt_id,
            "applied": None,
            "suggested_next_step": "Call java_status to observe active_operation and last_reload.",
        })

    def apply(self, runtime, compiler, prepared, session, attempt, sources,
              *, restart=False, action=None, attempt_id=None):
        runtime_changed = False
        if getattr(session, "compile_details", None):
            session.compile_details = observation.reused_session(session.compile_details)
        if restart:
            overrides = getattr(action, "_project_overrides", {})
            if "build_system" in overrides or ("java_home" in overrides and not prepared.request.java_home):
                refreshed = None
            else:
                refreshed, runtime_changed = JdtLaunchService().refresh_model(runtime, prepared, session, attempt_id)
            if refreshed is None:
                from .project_restart import await_project_restart

                session.transition_reload(ReloadStage.RESTARTING)
                attempt.apply_method = "restart"
                started = time.monotonic()
                initial = runtime.restart_project(action, prepared.request)
                return await_project_restart(runtime, initial, attempt,
                    reason="BUILD_WORLD_CHANGED", timing={}, started=started)
            prepared = refreshed
            sources = None
        session.transition_reload(ReloadStage.COMPILING)
        started = time.monotonic()
        try:
            with observation.observe(getattr(session, "compile_details", None)):
                if isinstance(compiler, MainOutputs):
                    context = runtime._launch_controller.preparation_context(attempt_id)

                    def check_cancelled():
                        context.check_cancelled()
                        if session.reload_cancel_requested(attempt):
                            raise LaunchCancelled("Reload cancelled.")

                    sources, result = compiler.compile_update(session, sources, check_cancelled)
                else:
                    if sources is None:
                        sources = compiler.workspace_source_changes()
                    result = compiler.compile(sources)
                attempt.source_files = sources
            post = getattr(session, "maven_post", None)
            if post:
                context = runtime._launch_controller.preparation_context(attempt_id)
                runtime_changed |= post.update_application(result, context.run_operation)
        except LaunchCancelled:
            return RuntimeResult(ok=False, error="Reload cancelled.", data={
                "error_code": "RELOAD_CANCELLED", "applied": False})
        except JdtCompileError as error:
            if error.error_code in {"GRADLE_NATIVE_COMPILE_FAILED", "MAVEN_NATIVE_COMPILE_FAILED", "MAVEN_PLUGIN_DESCRIPTOR_FAILED"}:
                return RuntimeResult(ok=False, error=str(error), data={
                    "error_code": error.error_code, "applied": False, **error.context})
            if not compiler.ready:
                compiler.close()
                session.clear_compile_session(compiler)
                session.fail_jdt_bootstrap(reason=error.error_code)
            raise
        compile_total_ms = round((time.monotonic() - started) * 1000, 1)
        attempt.compile_ms = result.elapsed_ms
        attempt.compiled_sources = result.compiled_source_count
        timing = {
            "compile_ms": result.elapsed_ms,
            "compile_total_ms": compile_total_ms,
            "jdt_build_ms": result.jdt_build_ms,
            "diagnostics_ms": result.diagnostics_ms,
            "build_kind": result.actual_build_kind,
        }
        if result.compiled_source_count is not None:
            timing["compiled_source_count"] = result.compiled_source_count
        details = getattr(session, "compile_details", None) or {}
        timing.update(observation.publication_timing(details))
        if backend := details.get("backend"):
            timing["compile_backend"] = backend
        if getattr(compiler, "strategy", None) in {"gradle_native", "maven_native"}:
            timing["compile_backend"] = compiler.strategy
            timing["native_compile_log"] = str(compiler.compile_log)
            timing.pop("jdt_build_ms")
        if not result.compile_ok:
            return RuntimeResult(ok=False, error="JDT incremental compilation failed.", data={
                **timing, "error_code": "JDT_COMPILE_FAILED", "applied": False,
                "error_count": result.error_count, "diagnostics": list(result.diagnostics),
                "diagnostics_truncated": result.diagnostics_truncated,
            })
        if session.reload_cancel_requested(attempt):
            return RuntimeResult(ok=False, error="Reload cancelled.", data={
                **timing, "error_code": "RELOAD_CANCELLED", "applied": False})
        root = prepared.jdt_build_world_plan.project_root.resolve(strict=False)
        source_names = tuple(
            source.relative_to(root).as_posix() if source.is_relative_to(root) else str(source)
            for source in sources
        )

        def replace_process(reason):
            if not restart:
                return runtime._reload_requires_relaunch_result(
                    reason_code=reason, message="Restart the application to apply this change.",
                    details=timing,
                )
            from .project_restart import restart_compiled, await_project_restart

            session.transition_reload(ReloadStage.RESTARTING)
            attempt.apply_method = "restart"
            started = time.monotonic()
            initial = restart_compiled(
                runtime, action, attempt_id=attempt_id, prepared=prepared, session=session)
            return await_project_restart(runtime, initial, attempt, reason=reason, timing=timing, started=started)

        if runtime_changed:
            return replace_process("RUNTIME_CONFIGURATION_CHANGED")
        if restart:
            from .project_restart import application_jdk_changed
            if "ready_port" in getattr(action, "_project_overrides", {}):
                return replace_process("READINESS_CONFIGURATION_CHANGED")
            if application_jdk_changed(prepared):
                return replace_process("APPLICATION_JDK_CHANGED")
        if restart and (
            not getattr(action, "hotswap", True)
            or getattr(action, "_launch_overrides", ())
        ):
            return replace_process("EXPLICIT_PROCESS_RESTART")
        process = runtime._proc.current
        if restart and (process is None or not process.is_alive()):
            return replace_process("PROCESS_NOT_RUNNING")
        if (result.runtime_deleted_classes or result.runtime_changed_resources
                or result.runtime_deleted_resources):
            return replace_process("NON_HOTSWAPPABLE_OUTPUT_DELTA")
        # A FULL build can rewrite an unchanged module descriptor. It is JVM
        # module metadata, not a loadable class for RedefineClasses. Actual
        # descriptor edits already refresh the Build World and restart earlier.
        paths = tuple(path for path in result.runtime_changed_classes
                      if path.rsplit("/", 1)[-1] != "module-info.class")
        if not paths:
            attempt.apply_method = "none"
            return RuntimeResult(ok=True, data={
                **({"pid": process.pid} if process else {}), **timing, "status": "no_changes", "applied": True, "apply_method": "none",
                **runtime._runtime_overlay_snapshot(),
            })

        if restart and (runtime._active_suspension is not None or runtime._armed_breakpoint_requests
                        or runtime._armed_exception_requests):
            return replace_process("EXPLICIT_PROCESS_RESTART")
        jdwp = runtime._connect()
        definitions = {}
        signatures = set()
        names = set()
        deferred = set()
        module_packages = getattr(prepared.jvm_plan, "runtime_module_packages", {})
        for relative in paths:
            class_path, file = compiler.class_file(relative)
            name = class_path.removesuffix(".class").replace("/", ".")
            signature = "L" + name.replace(".", "/") + ";"
            loaded = jdwp.classes_by_signature(signature)
            if not loaded:
                output = file.parents[len(class_path.split("/")) - 1]
                packages = module_packages.get(output)
                if packages is not None and name.rpartition(".")[0] not in packages:
                    # A running module cannot acquire a new package merely by
                    # adding a class file. Existing packages can load new types.
                    return replace_process("MODULE_PACKAGES_CHANGED")
                # Managed project JVMs read these persistent JDT outputs directly.
                # Leave new bytes for normal first loading; do not initialize a
                # class just to update it, or send an empty RedefineClasses call.
                deferred.add(name)
                continue
            if len(loaded) != 1:
                return replace_process("AMBIGUOUS_CLASS_LOADER")
            definitions[loaded[0].reference_type_id] = file.read_bytes()
            names.add(name)
            signatures.add(signature)
        apply_ms = 0.0
        if definitions:
            session.transition_reload(ReloadStage.APPLYING_HOTSWAP)
            started = time.monotonic()
            try:
                jdwp.redefine_classes(definitions)
            except JDWPCommandRejected as error:
                timing.update(error.details)
                return replace_process("HOT_SWAP_REJECTED")
            except JDWPCommandOutcomeUnknown as error:
                runtime._runtime_overlay_state = "unknown"
                return RuntimeResult(ok=False, error="The JVM did not confirm HotSwap.", data={
                    **timing, "error_code": "HOT_SWAP_OUTCOME_UNKNOWN", "applied": None,
                    "retryable": False, "cause_type": error.cause_type,
                    "suggested_next_step": "Do not repeat HotSwap. Verify the running behavior or use java_restart_app to establish the code state.",
                })
            apply_ms = round((time.monotonic() - started) * 1000, 1)
        # Compiled outputs are already on disk; only nonempty definitions were
        # applied to loaded classes. Keep that distinction in the returned result.
        attempt.applied = True
        attempt.apply_method = "hotswap" if definitions else "class_output"
        # These are observations of accepted definitions, not a full class digest.
        if definitions:
            runtime._runtime_overlay_state = "active"
            runtime._runtime_overlay_sources.update(source_names)
            runtime._code_revision += 1
        compiler.mark_published()
        if restart and getattr(action, "java_home", None) is not None:
            with runtime._project_state_lock:
                runtime._last_project_request = prepared.request
                runtime._project_update_plans[attempt_id] = prepared
        breakpoints = (runtime._refresh_updated_breakpoints(jdwp, signatures) if definitions
                       else {"state": "not_required", "stale": [], "warnings": []})
        return RuntimeResult(ok=True, data={
            **({"pid": process.pid} if process else {}), **timing, "apply_ms": apply_ms,
            "status": "reloaded" if definitions else "updated", "applied": True,
            "apply_method": attempt.apply_method, "persistence": "jdt_workspace",
            "restart_loses_update": False, "redefined_classes": sorted(names),
            **({"deferred_classes": sorted(deferred), "deferred_class_count": len(deferred)} if deferred else {}),
            "breakpoint_refresh_state": breakpoints["state"],
            "stale_breakpoint_ids": breakpoints["stale"],
            "warnings": [*breakpoints["warnings"], *compiler_check_warnings(
                getattr(prepared.jdt_build_world_plan, "skipped_compiler_checks", ()))],
            "framework_state_refreshed": False,
            **runtime._runtime_overlay_snapshot(),
            **({"suggested_next_step": (
                "Classes in deferred_classes were not loaded when checked; their compiled output is ready "
                "for normal first loading."
            )} if deferred else {}),
        })


__all__ = ["JdtReloadService"]
