"""Local JSON cache for Probe-derived launch facts."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping

from . import compile_observation as observation
from .contracts import JvmLaunchPlan, LaunchIntent
from .jdt_compilation import launch_compilation_configuration
from .jdt_compile_session import (
    JdtBuildWorldPlan,
)
from .jdt_workspace_store import jolink_cache_root
from .toolchain import JavaToolchainCandidate
from .configuration_inputs import (
    build_configuration_stamps,
    changed_env_names,
    changed_input_basenames,
    environment_input_stamps,
    log_probe_cache_miss,
)
from .gradle_module_world import dormant_language_roots, mixed_sources_present
from .probe_configuration import recorded_probe_inputs
from .lombok_agent import cached_agent_ready
from .idea_environment import build_preferences_key


logger = logging.getLogger(__name__)


def _log_launch_cache_miss(build_system: str, reason: str, detail=None) -> None:
    log_probe_cache_miss(logger, "launch.cache.miss", build_system, reason, detail)


def _schema(build_system):
    return "jolink.project-launch-cache.v41" if build_system == "maven" else "jolink.project-launch-cache.v36"


def _path(value: Any) -> Path:
    return Path(str(value)).expanduser()


def _paths(values: Any) -> tuple[Path, ...]:
    return tuple(_path(value) for value in (values or ()))


def _intent_payload(intent: LaunchIntent) -> dict[str, Any]:
    return {
        "source": intent.source,
        "launch_name": intent.launch_name,
        "launch_type": intent.launch_type,
        "main_class": intent.main_class,
        "working_directory": str(intent.working_directory),
        "ide_module_name": intent.ide_module_name,
        "jvm_args": list(intent.jvm_args),
        "program_args": list(intent.program_args),
        "environment": dict(intent.environment),
        "build_before_run": intent.build_before_run,
        "runtime_jdk_reference": intent.runtime_jdk_reference,
    }


def _toolchain_payload(value: JavaToolchainCandidate) -> dict[str, Any]:
    return {
        "home": str(value.home),
        "java_executable": str(value.java_executable),
        "javac_executable": str(value.javac_executable),
        "source": value.source,
        "detected_major_version": value.detected_major_version,
        "detected_compiler_major_version": (
            value.detected_compiler_major_version
        ),
    }


def _toolchain(value: Mapping[str, Any]) -> JavaToolchainCandidate:
    return JavaToolchainCandidate(
        home=_path(value["home"]),
        java_executable=_path(value["java_executable"]),
        javac_executable=_path(value["javac_executable"]),
        source=str(value.get("source", "launch_cache")),
        detected_major_version=value.get("detected_major_version"),
        detected_compiler_major_version=value.get(
            "detected_compiler_major_version"
        ),
    )


def stabilize_jdt_plan(
    plan: JdtBuildWorldPlan,
    *,
    attempt_directory: Path,
) -> JdtBuildWorldPlan:
    attempt = attempt_directory.resolve(strict=False)
    configuration = tuple(
        path
        for path in plan.configuration_inputs
        if not path.resolve(strict=False).is_relative_to(attempt)
    )
    compilation = launch_compilation_configuration(plan)
    fingerprint = hashlib.sha256(json.dumps(compilation, sort_keys=True).encode()).hexdigest()
    return replace(
        plan,
        fingerprint=fingerprint,
        configuration_inputs=configuration,
        environment_stamps=environment_input_stamps(plan.configuration_environment_names),
        compilation_configuration=compilation,
    )


@dataclass(frozen=True)
class CachedProjectLaunch:
    build_system: str
    build_offline: bool
    build_jdk: JavaToolchainCandidate
    runtime_jdk: JavaToolchainCandidate
    module_output: Path
    generation_input_roots: tuple[Path, ...]
    resource_source_roots: tuple[Path, ...]
    jvm_plan: JvmLaunchPlan
    jdt_plan: JdtBuildWorldPlan


class ProjectLaunchCache:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (
            root.expanduser().resolve(strict=False)
            if root is not None
            else jolink_cache_root() / "project-launch"
        )

    def _file(self, project_root: Path, launch_name: str) -> Path:
        key = hashlib.sha256(
            (
                os.path.normcase(str(project_root.resolve(strict=False)))
                + "\0"
                + launch_name
            ).encode("utf-8", errors="surrogateescape")
        ).hexdigest()[:24]
        return self.root / key / "build-world.json"

    def probe_inputs(self, project_root, launch_name, system):
        return recorded_probe_inputs(self._file(project_root, launch_name), "configuration_stamps", _schema(system))

    def load(
        self,
        *,
        project_root: Path,
        intent: LaunchIntent,
        build_system: str,
        ready_port: int,
        startup_wait_timeout_seconds: float,
        build_preferences: Mapping[str, Any] | None = None,
    ) -> CachedProjectLaunch | None:
        path = self._file(project_root, intent.launch_name)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if (
                raw.get("schema") != _schema(build_system)
                or raw.get("build_system") != build_system
            ):
                _log_launch_cache_miss(build_system, "schema_changed")
                return None
            if build_preferences_key(raw.get("build_preferences"), build_system) != build_preferences_key(
                build_preferences, build_system
            ):
                observation.cache_check(raw.get("build_preferences"), build_preferences)
                _log_launch_cache_miss(build_system, "build_preferences_changed")
                return None
            # A different entry/module may need a different dependency graph.
            # JDK and argument changes only refresh the JVM plan in the caller.
            if any(raw.get("intent", {}).get(key) != getattr(intent, key)
                   for key in ("main_class", "ide_module_name")):
                _log_launch_cache_miss(build_system, "intent_changed")
                return None
            plan_raw = raw["jdt_plan"]
            if not cached_agent_ready(plan_raw["compilation_configuration"], plan_raw.get("backend_selection")):
                _log_launch_cache_miss(build_system, "lombok_agent_not_ready")
                return None
            inputs = _paths(plan_raw["configuration_inputs"])
            if build_system == "maven":
                inputs = tuple(dict.fromkeys((
                    *inputs,
                    *(Path(m["module_root"]) / "pom.xml" for m in plan_raw.get("modules", ())),
                )))
            configuration = raw.get("configuration_stamps")
            if mixed_sources_present(dormant_language_roots(plan_raw.get("modules", ()))):
                _log_launch_cache_miss(build_system, "dormant_language_sources")
                return None
            current_configuration = build_configuration_stamps(project_root, build_system, inputs)
            if configuration is None or configuration != current_configuration:
                _log_launch_cache_miss(
                    build_system, "configuration_inputs_changed",
                    lambda: changed_input_basenames(configuration, current_configuration),
                )
                return None
            from .configuration_inputs import preparation_stamps
            baseline = raw.get("preparation_stamps", {})
            if baseline != preparation_stamps(plan_raw.get("preparation_inputs", ()), plan_raw.get("preparation_roots", ()),
                                              plan_raw.get("preparation_resource_sets", ()),
                                              plan_raw.get("preparation_named_outputs", ()), baseline,
                                              plan_raw.get("preparation_generated_roots", ())):
                _log_launch_cache_miss(build_system, "preparation_stamps_changed")
                return None
            # Existing Gradle models already captured their build environment.
            environment = raw.get("environment_inputs", raw.get("gradle_environment"))
            current_environment = environment_input_stamps(environment) if environment is not None else None
            if environment is None or environment != current_environment:
                _log_launch_cache_miss(
                    build_system, "environment_inputs_changed",
                    lambda: changed_env_names(environment, current_environment),
                )
                return None
            resource_roots = _paths(plan_raw.get("resource_roots"))
            jdt_plan = JdtBuildWorldPlan(
                configuration_stamps=dict(configuration),
                environment_stamps=environment,
                preparation_baseline=raw.get("preparation_stamps", {}),
                project_root=_path(plan_raw["project_root"]).resolve(strict=False),
                module_root=_path(plan_raw["module_root"]).resolve(strict=False),
                source_roots=_paths(plan_raw["source_roots"]),
                dependency_entries=_paths(plan_raw["dependency_entries"]),
                processor_entries=_paths(plan_raw["processor_entries"]),
                processor_names=tuple(plan_raw.get("processor_names", ())),
                processor_options=dict(plan_raw.get("processor_options", {})),
                module_name=plan_raw.get("module_name"),
                module_descriptor=Path(plan_raw["module_descriptor"]) if plan_raw.get("module_descriptor") else None,
                module_path=_paths(plan_raw.get("module_path", ())),
                patch_module=plan_raw.get("patch_module"),
                add_reads=tuple(plan_raw.get("add_reads", ())),
                add_exports=tuple(plan_raw.get("add_exports", ())),
                preparation_inputs=_paths(plan_raw.get("preparation_inputs", ())),
                preparation_named_outputs=_paths(plan_raw.get("preparation_named_outputs", ())),
                preparation_generated_roots=_paths(plan_raw.get("preparation_generated_roots", ())),
                preparation_roots=_paths(plan_raw.get("preparation_roots", ())),
                preparation_resource_sets=tuple(plan_raw.get("preparation_resource_sets", ())),
                lombok_entries=_paths(plan_raw["lombok_entries"]),
                target_java_home=_path(plan_raw["target_java_home"]),
                source_encoding=str(plan_raw["source_encoding"]),
                source_level=int(plan_raw["source_level"]),
                generated_source_directory=_path(plan_raw["generated_source_directory"])
                    if plan_raw.get("generated_source_directory") else None,
                processor_source_roots=_paths(plan_raw["processor_source_roots"])
                    if plan_raw.get("processor_source_roots") is not None else None,
                target_level=int(plan_raw["target_level"]),
                release_level=int(plan_raw["release_level"]) if plan_raw.get("release_level") is not None else None,
                fingerprint=str(plan_raw["fingerprint"]),
                compilation_configuration=dict(plan_raw["compilation_configuration"]),
                compile_environment=dict(plan_raw.get("compile_environment", {})),
                backend_selection=plan_raw.get("backend_selection"),
                configuration_inputs=inputs,
                configuration_environment_names=tuple(
                    str(value)
                    for value in plan_raw[
                        "configuration_environment_names"
                    ]
                ),
                javac_executable=_path(plan_raw["javac_executable"]),
                method_parameters=bool(plan_raw["method_parameters"]),
                skipped_compiler_checks=tuple(plan_raw.get("skipped_compiler_checks", ())),
                skipped_build_steps=tuple(plan_raw.get("skipped_build_steps", ())),
                freshness_entries=_paths(plan_raw["freshness_entries"]),
                resource_roots=resource_roots,
                resource_fingerprint=str(plan_raw.get("resource_fingerprint", "")),
                worker_min_heap_mb=int(plan_raw["worker_min_heap_mb"]),
                worker_max_heap_mb=int(plan_raw["worker_max_heap_mb"]),
                worker_java_home=(
                    _path(plan_raw["worker_java_home"])
                    if plan_raw.get("worker_java_home") else None
                ),
                worker_java_major=plan_raw.get("worker_java_major"),
                system_entries=_paths(plan_raw.get("system_entries")),
                modules=tuple(plan_raw.get("modules", ())),
            )
            jvm_raw = raw["jvm_plan"]
            runtime_jdk = _toolchain(raw["runtime_jdk"])
            build_jdk = _toolchain(raw["build_jdk"])
            jvm_plan = JvmLaunchPlan(
                java_executable=runtime_jdk.java_executable,
                classpath=_paths(jvm_raw["classpath"]),
                main_class=str(jvm_raw["main_class"]),
                module_name=jvm_raw.get("module_name"),
                module_launch=jvm_raw.get("module_launch"),
                module_path=_paths(jvm_raw.get("module_path", ())),
                module_arguments=tuple(jvm_raw.get("module_arguments", ())),
                working_directory=_path(jvm_raw["working_directory"]),
                jvm_args=tuple(str(value) for value in jvm_raw["jvm_args"]),
                program_args=tuple(
                    str(value) for value in jvm_raw["program_args"]
                ),
                environment_overrides={
                    str(key): str(value)
                    for key, value in jvm_raw["environment_overrides"].items()
                },
                ready_port=ready_port,
                startup_wait_timeout_seconds=startup_wait_timeout_seconds,
            )
            return CachedProjectLaunch(
                build_system=build_system,
                build_offline=bool(raw.get("build_offline", False)),
                build_jdk=build_jdk,
                runtime_jdk=runtime_jdk,
                module_output=_path(raw["module_output"]),
                generation_input_roots=_paths(raw["generation_input_roots"]),
                resource_source_roots=_paths(raw["resource_source_roots"]),
                jvm_plan=jvm_plan,
                jdt_plan=jdt_plan,
            )
        except FileNotFoundError:
            _log_launch_cache_miss(build_system, "missing_cache")
            return None
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
            _log_launch_cache_miss(build_system, "invalid_cache", type(error).__name__)
            return None

    def save(
        self,
        *,
        project_root: Path,
        intent: LaunchIntent,
        build_system: str,
        build_offline: bool,
        build_jdk: JavaToolchainCandidate,
        runtime_jdk: JavaToolchainCandidate,
        module_output: Path,
        generation_input_roots: tuple[Path, ...],
        resource_source_roots: tuple[Path, ...],
        jvm_plan: JvmLaunchPlan,
        jdt_plan: JdtBuildWorldPlan,
        build_preferences: Mapping[str, Any] | None = None,
    ) -> None:
        target = self._file(project_root, intent.launch_name)
        from .configuration_inputs import plan_preparation_stamps
        value = {
            "schema": _schema(build_system),
            "preparation_stamps": (plan_preparation_stamps(jdt_plan) if jdt_plan.preparation_baseline is None
                                   else jdt_plan.preparation_baseline),
            "configuration_stamps": jdt_plan.configuration_stamps if jdt_plan.configuration_stamps is not None
                else build_configuration_stamps(project_root, build_system, jdt_plan.configuration_inputs),
            "environment_inputs": (jdt_plan.environment_stamps if jdt_plan.environment_stamps is not None
                                   else environment_input_stamps(jdt_plan.configuration_environment_names)),
            "intent": _intent_payload(intent),
            "build_system": build_system,
            "build_offline": build_offline,
            "build_preferences": dict(build_preferences or {}),
            "build_jdk": _toolchain_payload(build_jdk),
            "runtime_jdk": _toolchain_payload(runtime_jdk),
            "module_output": str(module_output),
            "generation_input_roots": [
                str(path) for path in generation_input_roots
            ],
            "resource_source_roots": [
                str(path) for path in resource_source_roots
            ],
            "jvm_plan": {
                "classpath": [str(path) for path in jvm_plan.classpath],
                "main_class": jvm_plan.main_class,
                "module_name": jvm_plan.module_name,
                "module_launch": jvm_plan.module_launch,
                "module_path": [str(p) for p in jvm_plan.module_path],
                "module_arguments": list(jvm_plan.module_arguments),
                "working_directory": str(jvm_plan.working_directory),
                "jvm_args": list(jvm_plan.jvm_args),
                "program_args": list(jvm_plan.program_args),
                "environment_overrides": dict(
                    jvm_plan.environment_overrides
                ),
            },
            "jdt_plan": {
                "project_root": str(jdt_plan.project_root),
                "module_root": str(jdt_plan.module_root),
                "source_roots": [str(path) for path in jdt_plan.source_roots],
                "dependency_entries": [
                    str(path) for path in jdt_plan.dependency_entries
                ],
                "processor_entries": [
                    str(path) for path in jdt_plan.processor_entries
                ],
                "lombok_entries": [
                    str(path) for path in jdt_plan.lombok_entries
                ],
                "target_java_home": str(jdt_plan.target_java_home),
                "source_encoding": jdt_plan.source_encoding,
                "source_level": jdt_plan.source_level,
                "generated_source_directory": str(jdt_plan.generated_source_directory)
                    if jdt_plan.generated_source_directory is not None else None,
                "processor_source_roots": [str(p) for p in jdt_plan.processor_source_roots]
                    if jdt_plan.processor_source_roots is not None else None,
                "target_level": jdt_plan.target_level,
                "release_level": jdt_plan.release_level,
                "fingerprint": jdt_plan.fingerprint,
                "compilation_configuration": jdt_plan.compilation_configuration,
                "compile_environment": jdt_plan.compile_environment,
                "backend_selection": jdt_plan.backend_selection,
                "configuration_inputs": [
                    str(path) for path in jdt_plan.configuration_inputs
                ],
                "configuration_environment_names": list(
                    jdt_plan.configuration_environment_names
                ),
                "javac_executable": str(jdt_plan.javac_executable),
                "method_parameters": jdt_plan.method_parameters,
                "skipped_compiler_checks": jdt_plan.skipped_compiler_checks,
                "skipped_build_steps": jdt_plan.skipped_build_steps,
                "freshness_entries": [
                    str(path) for path in jdt_plan.freshness_entries
                ],
                "resource_roots": [
                    str(path) for path in jdt_plan.resource_roots
                ],
                "worker_min_heap_mb": jdt_plan.worker_min_heap_mb,
                "worker_max_heap_mb": jdt_plan.worker_max_heap_mb,
                "worker_java_home": (
                    str(jdt_plan.worker_java_home) if jdt_plan.worker_java_home else None
                ),
                "worker_java_major": jdt_plan.worker_java_major,
                "system_entries": [str(path) for path in jdt_plan.system_entries],
                "modules": jdt_plan.modules,
                "processor_names": jdt_plan.processor_names,
                "processor_options": jdt_plan.processor_options,
                "module_name": jdt_plan.module_name,
                "module_descriptor": str(jdt_plan.module_descriptor) if jdt_plan.module_descriptor is not None else None,
                "module_path": [str(p) for p in jdt_plan.module_path],
                "patch_module": jdt_plan.patch_module,
                "add_reads": list(jdt_plan.add_reads),
                "add_exports": list(jdt_plan.add_exports),
                "preparation_inputs": [str(p) for p in jdt_plan.preparation_inputs],
                "preparation_roots": [str(p) for p in jdt_plan.preparation_roots],
                "preparation_resource_sets": jdt_plan.preparation_resource_sets,
                "preparation_named_outputs": [str(p) for p in getattr(jdt_plan, "preparation_named_outputs", ())],
                "preparation_generated_roots": [str(p) for p in getattr(jdt_plan, "preparation_generated_roots", ())],
                "resource_fingerprint": jdt_plan.resource_fingerprint,
            },
        }
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(
                json.dumps(value, ensure_ascii=True, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            try:
                temporary.chmod(0o600)
            except OSError:
                pass
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)


__all__ = [
    "CachedProjectLaunch",
    "ProjectLaunchCache",
    "stabilize_jdt_plan",
]
