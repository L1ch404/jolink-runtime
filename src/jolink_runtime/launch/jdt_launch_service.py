"""JDT-first startup with persisted inputs and small build-configuration snapshots."""

from __future__ import annotations

import logging
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path

from ..core.models import RuntimeResult
from . import compile_observation as observation
from .configuration_inputs import build_configuration_stamps, environment_input_stamps, plan_preparation_stamps
from .controller import LaunchCancelled, LaunchPipelineFailure
from .jdt_compile_session import JdtCompileError
from .jdt_compilation import open_compile_session, initialize_compile_session, accept_compile_session, reuse_compile_session
from .project_session import JavaProjectSession
from .maven_test_post import MavenTestPost
from .main_outputs import MainOutputs
from .runtime_preparation import prepared_runtime
from .idea_environment import IdeaEnvironmentImporter, build_preferences_key
from .build_environment import apply_build_preferences
from .jpms_runtime import compiler_vm_arguments, module_runtime, module_vm_arguments
from .gradle_module_world import dormant_language_roots, mixed_sources_present
from .compiler_backend import compile_details, verify_backend


logger = logging.getLogger(__name__)


def _runtime_resources_changed(previous, current, resources):
    """Preparation can replace files under an unchanged runtime classpath."""
    before, after = previous.preparation_baseline or {}, current.preparation_baseline or {}
    if before == after:
        return False
    roots = {Path(p) for module in current.modules for p in module.get("resource_roots", ())}
    roots.update(map(Path, resources))
    return any(not roots.isdisjoint(Path(name).parents)
               for name in before.keys() | after.keys() if before.get(name) != after.get(name))


class JdtLaunchService:
    @staticmethod
    def runtime_plan(prepared, compiler, output, post=None):
        old_roots = set(prepared.generation_input_roots)
        classpath = []
        inserted = False
        for entry in prepared.jvm_plan.classpath:
            if entry in old_roots:
                if not inserted:
                    classpath.extend((output, *prepared.resource_source_roots))
                    inserted = True
            else:
                classpath.append(entry)
        modules = prepared.jdt_build_world_plan.modules
        if modules:
            classpath = list(compiler.runtime_classpath(classpath))
        if post:
            classpath = post.classpath(classpath)
        authority = prepared.jvm_plan
        runtime_module_path = None
        if authority.module_launch:
            runtime_module_path = (compiler.runtime_classpath(authority.module_path)
                                   if modules else authority.module_path)
            runtime_module_path = tuple(compiler.output_directory if p == prepared.module_output else p
                                        for p in runtime_module_path)
        modular = module_runtime(compiler, classpath, resources=prepared.resource_source_roots,
            enabled=authority.module_launch is not False,
            runtime_name=authority.module_name, runtime_module_path=runtime_module_path)
        module_arguments, module_path = (), ()
        if modular.name:
            module_arguments, module_path = module_vm_arguments((), modular, compiler,
                directory=prepared.jvm_plan.working_directory,
                outputs={prepared.module_output: compiler.output_directory})
        return replace(prepared.jvm_plan, classpath=modular.classpath,
            jvm_args=compiler_vm_arguments(authority.jvm_args, modules, target=prepared.jdt_build_world_plan.module_root),
            module_name=modular.name, module_path=module_path, module_arguments=module_arguments,
            runtime_module_packages=compiler.capture_runtime_module_packages() if modular.name else {})

    @staticmethod
    def configuration_rejection(prepared):
        plan = prepared.jdt_build_world_plan
        if plan is None:
            return None  # Direct/non-JDT runtimes do not own a Probe model.
        try:
            request = getattr(prepared, "request", None)
            preferences = apply_build_preferences(
                IdeaEnvironmentImporter().import_preferences(plan.project_root),
                build_java_home=getattr(request, "build_java_home", None),
                maven_home=getattr(request, "maven_home", None),
                maven_settings=getattr(request, "maven_settings", None),
            )
            saved_preferences = getattr(prepared, "build_preferences_identity", None)
            preferences_match = saved_preferences is None or build_preferences_key(
                saved_preferences, prepared.build_system
            ) == build_preferences_key(
                preferences.cache_values(),
                prepared.build_system,
            )
            current = build_configuration_stamps(
                plan.project_root, prepared.build_system, plan.configuration_inputs
            )
            environment = getattr(plan, "environment_stamps", None)
            if (preferences_match and plan.configuration_stamps is not None and current == plan.configuration_stamps
                    and (not environment or environment == environment_input_stamps(environment))
                    and (plan.preparation_baseline or {}) == plan_preparation_stamps(plan)
                    and not mixed_sources_present(dormant_language_roots(getattr(plan, "modules", ())))):
                return None
        except OSError:
            pass
        return RuntimeResult(
            ok=False,
            error="Build configuration or preparation inputs changed, or their saved baseline is unavailable.",
            data={
                "error_code": "BUILD_CONFIGURATION_CHANGED",
                "build_world_changes_pending": True,
                "applied": False,
                "suggested_next_step": (
                    "Use java_apply_changes to refresh the Build World and apply this change. "
                    "The current JVM has not been stopped."
                ),
            },
        )

    def refresh_model(self, runtime, prepared, session, attempt_id):
        """Refresh Probe inputs; keep the live JavaBuilder when its inputs match."""
        plan = prepared.jdt_build_world_plan
        if plan is None or self.configuration_rejection(prepared) is None:
            return prepared, False
        context = runtime._launch_controller.preparation_context(attempt_id)
        directory = runtime._project_pipeline.create_attempt_directory("prepare_" + uuid.uuid4().hex[:12])
        session.retain_directory(directory)
        fresh = runtime._project_pipeline.prepare(context, prepared.request, attempt_directory=directory)
        context.check_cancelled()
        configuration = fresh.jdt_build_world_plan.compilation_configuration
        if configuration.get("gradle_native") or configuration.get("maven_native"):
            runtime._project_pipeline.forward_restart(prepared.request, fresh)
            return None, False
        candidate, selected = prepared_runtime((fresh.build_jdk.home,), check_request=context.check_cancelled)
        compiler = session.compile_session
        if isinstance(compiler, MainOutputs):
            compatible = compiler.refresh_plan(fresh.jdt_build_world_plan, candidate, selected, fresh.build_jdk.home)
        else:
            compatible = reuse_compile_session(session._jdt_workspace_lease, compiler,
                configuration, candidate=candidate, worker_java=selected,
                resource_modules=fresh.jdt_build_world_plan.modules, build_java_home=fresh.build_jdk.home)
        if not compatible:
            runtime._project_pipeline.forward_restart(prepared.request, fresh)
            return None, False
        session.compile_details = fresh.compile_details
        with observation.observe(session.compile_details):
            observation.environment(**fresh.jdt_build_world_plan.compile_environment)
            observation.worker_selected(selected)
            observation.record(backend="jdt")
            observation.workspace_claimed(True, "live_session")
            session.compile_details.update(compile_details(configuration, fresh.jdt_build_world_plan.backend_selection))
        runtime._project_pipeline.save_cache(fresh, prepared.request)
        output = session.generations.current.output_directory
        session.maven_post = MavenTestPost.for_launch(fresh, compiler)
        jvm_plan = self.runtime_plan(fresh, compiler, output, session.maven_post)
        entries = jvm_plan.module_path if jvm_plan.module_name else jvm_plan.classpath
        refreshed = replace(prepared, jvm_plan=jvm_plan,
            generation_classpath_index=entries.index(output),
            jdt_build_world_plan=replace(fresh.jdt_build_world_plan,
                worker_java_home=selected.home, worker_java_major=selected.major),
            build_preferences_identity=fresh.build_preferences_identity, probe_cache_reused=fresh.probe_cache_reused)
        with runtime._project_state_lock:
            runtime._project_update_plans[attempt_id] = refreshed
            runtime._project_warnings[attempt_id] = fresh.warnings
        return refreshed, jvm_plan != prepared.jvm_plan or _runtime_resources_changed(
            plan, refreshed.jdt_build_world_plan, fresh.resource_source_roots)

    def prepare(self, runtime, context, request, prepared):
        details = getattr(prepared, "compile_details", {})
        context.set_compile_details(details)
        with observation.observe(details):
            try:
                return self._verify(runtime, context, request, prepared)
            except LaunchPipelineFailure as error:
                if app := details.get("environment", {}).get("application_jvm"):
                    app["started"] = False
                raise

    def _verify(self, runtime, context, request, prepared):
        model = getattr(prepared, "backend_model", None)
        if model is None:
            return self._prepare(runtime, context, request, prepared)

        def start(facts):
            current = (replace(prepared, backend_model=None) if facts is model
                       else runtime._project_pipeline.native_launch(prepared, facts))
            return self._prepare(runtime, context, request, current)

        return verify_backend(model, start, context.check_cancelled)

    def _prepare(self, runtime, context, request, prepared):
        plan = prepared.jdt_build_world_plan
        if plan is None:
            raise LaunchPipelineFailure(
                "JDT_BUILD_WORLD_UNAVAILABLE", "No JDT Build World is available.",
                retryable=True,
            )
        session = JavaProjectSession(
            root=Path(tempfile.mkdtemp(prefix=f"jolink-project-{context.attempt_id}-")),
            build_world_fingerprint=plan.fingerprint,
        )
        session.retain_directory(prepared.attempt_directory)
        session.compile_details = getattr(prepared, "compile_details", {})
        observation.environment(**plan.compile_environment)
        session.compile_details.update(compile_details(plan.compilation_configuration, plan.backend_selection))
        with runtime._project_state_lock:
            runtime._project_sessions[context.attempt_id] = session
        started = time.monotonic()
        try:
            context.check_cancelled()
            session.begin_jdt_bootstrap()
            candidate = selected = None
            if not (plan.compilation_configuration.get("gradle_native") or plan.compilation_configuration.get("maven_native")):
                candidate, selected = prepared_runtime(
                    (prepared.build_jdk.home,), check_request=context.check_cancelled
                )
                observation.worker_selected(selected)
                plan = replace(plan, worker_java_home=selected.home, worker_java_major=selected.major)
                prepared = replace(prepared, jdt_build_world_plan=plan)
                session.record_jdt_worker_runtime(java_major=selected.major, data_model=64)
            manager = getattr(runtime, "_fast_tests", None)
            shared = manager.application_outputs(
                prepared, candidate, selected, request, session, context.check_cancelled
            ) if manager else None
            if shared:
                compiler, result, reused = shared
                workspace = None
                session.attach_compile_session(compiler)
            else:
                workspace, compiler = open_compile_session(
                    plan.compilation_configuration, store=runtime._jdt_workspaces,
                    project_root=plan.project_root, module_root=plan.module_root,
                    candidate=candidate, worker_java=selected, resource_modules=plan.modules,
                    build_java_home=prepared.build_jdk.home,
                )
                session.attach_jdt_workspace_lease(workspace)
                reused = workspace.reusable
                session.attach_compile_session(compiler)
                result = initialize_compile_session(compiler, reuse_workspace=workspace.reusable,
                    reuse_source_mirror=workspace.source_mirror_reusable,
                    **({"run_operation": context.run_operation, "probe_refreshed": not prepared.probe_cache_reused}
                       if plan.compilation_configuration.get("gradle_native") or plan.compilation_configuration.get("maven_native") else {}))
            context.check_cancelled()
            if not result.compile_ok:
                raise JdtCompileError(
                    "JDT_COMPILE_FAILED" if reused else "JDT_STARTUP_COMPILE_FAILED",
                    "JDT compilation failed.",
                    context={"error_count": result.error_count,
                             "diagnostics": list(result.diagnostics)},
                )
            session.maven_post = MavenTestPost.for_launch(prepared, compiler)
            if session.maven_post:
                session.maven_post.update_application(result, context.run_operation)
            if workspace is not None:
                accept_compile_session(compiler, workspace)
            session.refresh_compile_ready()
            session.complete_jdt_bootstrap(
                (time.monotonic() - started) * 1000,
                reused=reused, build_kind=result.actual_build_kind,
            )
            # Persist the current launch JDK/settings even when compilation was reused.
            try:
                runtime._project_pipeline.save_cache(prepared, request)
            except OSError:
                logger.warning("Build World cache write failed; launch continues.")

            generation = session.generations.prepare_startup(compiler.output_directory)
            plan_for_jvm = self.runtime_plan(prepared, compiler, generation.output_directory, session.maven_post)
            plan_for_jvm, command = runtime._project_pipeline.materialize_command(
                plan_for_jvm, jdwp_port=request.jdwp_port,
                attempt_directory=prepared.attempt_directory,
            )
            context.set_jvm_launch_plan(plan_for_jvm)
            session.record_generation_preparation(
                generation_seal_ms=0,
                source_snapshot_ms=0,
            )
            entries = plan_for_jvm.module_path if plan_for_jvm.module_name else plan_for_jvm.classpath
            return replace(prepared, jvm_plan=plan_for_jvm, command=command), session, entries.index(generation.output_directory)
        except Exception as error:
            with runtime._project_state_lock:
                runtime._project_sessions.pop(context.attempt_id, None)
            session.close(cleanup_retained=False)
            if isinstance(error, (LaunchCancelled, LaunchPipelineFailure)):
                raise
            details = dict(getattr(error, "context", {}) or {})
            if "lombok" in session.compile_details:
                details["lombok"] = session.compile_details["lombok"]
            raise LaunchPipelineFailure(
                getattr(error, "error_code", "JDT_STARTUP_FAILED"), str(error),
                retryable=True, context=details,
            ) from error
