"""Small local cache for Probe-exported Fast Test Build Worlds."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import uuid

from . import compile_observation as observation
from .jdt_workspace_store import JdtWorkspaceStore, jolink_cache_root
from .test_build_world import JavaTestBuildWorld
from .gradle_module_world import dormant_language_roots, mixed_sources_present
from .toolchain import JavaToolchainCandidate
from .idea_environment import build_preferences_key
from .configuration_inputs import (
    changed_env_names,
    changed_input_basenames,
    environment_input_stamps as _environment_inputs,
    configuration_file_stamps,
    log_probe_cache_miss,
    maven_configuration_files,
    preparation_stamps,
    module_preparation_fields,
)
from .probe_configuration import recorded_probe_inputs
from .lombok_agent import cached_agent_ready

logger = logging.getLogger(__name__)


def _log_cache_miss(build_system: str, reason: str, detail=None) -> None:
    log_probe_cache_miss(logger, "fast_test.cache.miss", build_system, reason, detail)


def _schema(build_system):
    return "jolink.fast-test-world.v50" if build_system == "maven" else "jolink.fast-test-world.v43"


def _paths(values) -> tuple[Path, ...]:
    return tuple(Path(value) for value in values)


def _input_files(project: Path, build_system: str) -> tuple[Path, ...]:
    if build_system == "gradle":
        names = (
            "build.gradle", "build.gradle.kts", "settings.gradle",
            "settings.gradle.kts", "gradle.properties",
            "gradle/wrapper/gradle-wrapper.properties",
        )
        return tuple(project / name for name in names if (project / name).is_file())
    return maven_configuration_files(project)


def _inputs(project: Path, build_system: str, additional=()) -> dict[str, str]:
    if build_system == "maven":
        return configuration_file_stamps(maven_configuration_files(project, additional))
    return configuration_file_stamps(dict.fromkeys(
        (*_input_files(project, build_system), *(Path(p) for p in additional))), gradle=True)


def _world_configuration_files(world):
    if world.build_system == "gradle":
        return world.configuration_inputs
    return tuple(dict.fromkeys((
        *world.configuration_inputs,
        world.module_root / "pom.xml",
        *(Path(module["module_root"]) / "pom.xml" for module in world.modules),
    )))


class FastTestCache:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or jolink_cache_root() / "fast-test"

    def _directory(self, project: Path, build_system: str) -> Path:
        key = hashlib.sha256(
            (os.path.normcase(str(project.resolve(strict=False))) + "\0" + build_system)
            .encode("utf-8", errors="surrogateescape")
        ).hexdigest()[:24]
        return self.root / key

    def workspace_store(self, project: Path, build_system: str) -> JdtWorkspaceStore:
        return JdtWorkspaceStore(self._directory(project, build_system) / "workspace")

    def probe_inputs(self, project, system):
        return recorded_probe_inputs(self._directory(project, system) / "build-world.json", "inputs", _schema(system))

    def is_current(self, project: Path, build_system: str, *, build_preferences=None) -> bool:
        path = self._directory(project, build_system) / "build-world.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw.get("schema") == _schema(build_system) and self.snapshot_is_current(
                project, build_system, raw, build_preferences=build_preferences
            )
        except (OSError, json.JSONDecodeError):
            return False

    def load(self, project: Path, build_system: str, *, build_preferences=None):
        path = self._directory(project, build_system) / "build-world.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if raw.get("schema") != _schema(build_system):
                _log_cache_miss(build_system, "schema_changed")
                return None
            if not self.snapshot_is_current(
                project, build_system, raw, build_preferences=build_preferences
            ):
                return None
            world = raw["world"]
            if not cached_agent_ready(world["compilation_configuration"], world.get("backend_selection")):
                _log_cache_miss(build_system, "lombok_agent_not_ready")
                return None
            toolchain = raw["build_jdk"]
            return (
                JavaTestBuildWorld(
                    compilation_configuration=dict(world["compilation_configuration"]),
                    compile_environment=dict(world.get("compile_environment", {})),
                    backend_selection=world.get("backend_selection"),
                    configuration_stamps=dict(raw["inputs"]),
                    preparation_baseline=raw["preparation_stamps"],
                    build_preferences=dict(raw["build_preferences"]),
                    test_run_order=world.get("test_run_order", ""),
                    skipped_compiler_checks=tuple(world.get("skipped_compiler_checks", ())),
                    skipped_build_steps=tuple(world.get("skipped_build_steps", ())),
                    test_executions=tuple(world.get("test_executions", ())),
                    framework_options=dict(world.get("framework_options", {})),
                    processor_names=tuple(world.get("processor_names", ())),
                    processor_options=dict(world.get("processor_options", {})),
                    module_name=world.get("module_name"),
                    module_descriptor=Path(world["module_descriptor"]) if world.get("module_descriptor") else None,
                    module_path=_paths(world.get("module_path", ())),
                    patch_module=world.get("patch_module"),
                    add_reads=tuple(world.get("add_reads", ())),
                    add_exports=tuple(world.get("add_exports", ())),
                    test_use_module_path=bool(world.get("test_use_module_path", False)),
                    build_system=build_system,
                    project_root=Path(world["project_root"]),
                    module_root=Path(world["module_root"]),
                    main_source_roots=_paths(world["main_source_roots"]),
                    test_source_roots=_paths(world["test_source_roots"]),
                    main_output=Path(world["main_output"]),
                    test_output=Path(world["test_output"]),
                    main_dependencies=_paths(world["main_dependencies"]),
                    test_dependencies=_paths(world["test_dependencies"]),
                    test_runtime_classpath=_paths(world["test_runtime_classpath"]),
                    resource_roots=_paths(world["resource_roots"]),
                    target_java_home=Path(world["target_java_home"]),
                    source_encoding=world["source_encoding"],
                    source_level=int(world["source_level"]),
                    target_level=int(world["target_level"]) if world.get("target_level") is not None else None,
                    release_level=int(world["release_level"]) if world.get("release_level") is not None else None,
                    generated_source_directory=Path(world["generated_source_directory"])
                        if world.get("generated_source_directory") else None,
                    processor_source_roots=_paths(world["processor_source_roots"])
                        if world.get("processor_source_roots") is not None else None,
                    method_parameters=bool(world["method_parameters"]),
                    processor_entries=_paths(world["processor_entries"]),
                    java_agents=tuple(world["java_agents"]),
                    lombok_entries=_paths(world.get("lombok_entries", ())),
                    extra_worker_jvm_arguments=tuple(world["extra_worker_jvm_arguments"]),
                    test_java_executable=Path(world["test_java_executable"]) if world["test_java_executable"] else None,
                    test_framework=world.get("test_framework"),
                    test_working_directory=Path(world["test_working_directory"]),
                    test_classes_directories=_paths(world["test_classes_directories"]),
                    runner_environment=dict(world["runner_environment"]),
                    javac_executable=Path(world["javac_executable"]),
                    configuration_inputs=_paths(raw.get("configuration_files", ())),
                    configuration_environment_names=tuple(raw.get("environment_inputs", ())),
                    upstream_source_roots=_paths(world.get("upstream_source_roots", ())),
                    worker_min_heap_mb=int(world["worker_min_heap_mb"]),
                    worker_max_heap_mb=int(world["worker_max_heap_mb"]),
                    test_jvm_arguments=tuple(world["test_jvm_arguments"]),
                    runner_support_provenance=dict(world["runner_support_provenance"]),
                    modules=tuple(world.get("modules", ())),
                ),
                JavaToolchainCandidate(
                    home=Path(toolchain["home"]),
                    java_executable=Path(toolchain["java_executable"]),
                    javac_executable=Path(toolchain["javac_executable"]),
                    source=toolchain["source"],
                    detected_major_version=toolchain.get("major_version"),
                    detected_compiler_major_version=toolchain.get("compiler_major_version"),
                ),
            )
        except FileNotFoundError:
            _log_cache_miss(build_system, "missing_cache")
            return None
        except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as error:
            _log_cache_miss(build_system, "invalid_cache", type(error).__name__)
            return None

    def save(self, world: JavaTestBuildWorld, build_jdk: JavaToolchainCandidate, *, configuration_snapshot=None) -> None:
        def values(paths): return [str(path) for path in paths]
        payload = {
            "schema": _schema(world.build_system),
            **(configuration_snapshot if configuration_snapshot is not None else self.model_snapshot(world)),
            "build_jdk": {
                "home": str(build_jdk.home), "java_executable": str(build_jdk.java_executable),
                "javac_executable": str(build_jdk.javac_executable), "source": build_jdk.source,
                "major_version": build_jdk.major_version,
                "compiler_major_version": build_jdk.compiler_major_version,
            },
            "world": {
                "compilation_configuration": world.compilation_configuration,
                "compile_environment": world.compile_environment,
                "backend_selection": world.backend_selection,
                "project_root": str(world.project_root), "module_root": str(world.module_root),
                "main_source_roots": values(world.main_source_roots),
                "test_source_roots": values(world.test_source_roots),
                "main_output": str(world.main_output), "test_output": str(world.test_output),
                "main_dependencies": values(world.main_dependencies),
                "test_dependencies": values(world.test_dependencies),
                "test_runtime_classpath": values(world.test_runtime_classpath),
                "resource_roots": values(world.resource_roots),
                "target_java_home": str(world.target_java_home),
                "source_encoding": world.source_encoding, "source_level": world.source_level,
                "target_level": world.target_level, "release_level": world.release_level,
                "generated_source_directory": str(world.generated_source_directory)
                    if world.generated_source_directory is not None else None,
                "processor_source_roots": values(world.processor_source_roots)
                    if world.processor_source_roots is not None else None,
                "method_parameters": world.method_parameters,
                "processor_entries": values(world.processor_entries), "java_agents": list(world.java_agents),
                "lombok_entries": values(world.lombok_entries),
                "extra_worker_jvm_arguments": list(world.extra_worker_jvm_arguments),
                "test_java_executable": str(world.test_java_executable) if world.test_java_executable else None,
                "test_framework": world.test_framework,
                "test_working_directory": str(world.test_working_directory),
                "test_classes_directories": values(world.test_classes_directories),
                "runner_environment": dict(world.runner_environment),
                "javac_executable": str(world.javac_executable),
                "upstream_source_roots": values(world.upstream_source_roots),
                "worker_min_heap_mb": world.worker_min_heap_mb,
                "worker_max_heap_mb": world.worker_max_heap_mb,
                "test_jvm_arguments": list(world.test_jvm_arguments),
                "runner_support_provenance": world.runner_support_provenance,
                "modules": world.modules,
                "test_run_order": world.test_run_order,
                "skipped_compiler_checks": world.skipped_compiler_checks,
                "skipped_build_steps": world.skipped_build_steps,
                "test_executions": world.test_executions,
                "framework_options": world.framework_options,
                "processor_names": world.processor_names,
                "processor_options": world.processor_options,
                "module_name": world.module_name,
                "module_descriptor": str(world.module_descriptor) if world.module_descriptor is not None else None,
                "module_path": values(world.module_path),
                "patch_module": world.patch_module,
                "add_reads": list(world.add_reads),
                "add_exports": list(world.add_exports),
                "test_use_module_path": world.test_use_module_path,
            },
        }
        path = self._directory(world.project_root, world.build_system) / "build-world.json"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        temporary.replace(path)

    @staticmethod
    def input_snapshot(world):
        return _inputs(world.project_root, world.build_system, _world_configuration_files(world))

    @staticmethod
    def model_snapshot(world, *, launch_preferences=None):
        """The same captured inputs accompany both the live model and its disk copy."""
        preparation = module_preparation_fields(world.modules)
        inputs = list(map(str, preparation["preparation_inputs"]))
        roots = list(map(str, preparation["preparation_roots"]))
        resources = list(preparation["preparation_resource_sets"])
        named = list(map(str, preparation["preparation_named_outputs"]))
        generated = list(map(str, preparation["preparation_generated_roots"]))
        # A launch plan already contains the normalized configuration files.
        files = world.configuration_inputs if launch_preferences is not None else _world_configuration_files(world)
        return {
            "build_preferences": dict(launch_preferences if launch_preferences is not None else world.build_preferences),
            "configuration_files": [str(p) for p in files],
            "inputs": dict(world.configuration_stamps) if world.configuration_stamps is not None else FastTestCache.input_snapshot(world),
            "environment_inputs": _environment_inputs(world.configuration_environment_names),
            "preparation_inputs": inputs,
            "dormant_language_roots": dormant_language_roots(world.modules),
            "preparation_roots": roots,
            "preparation_resource_sets": resources,
            "preparation_named_outputs": named,
            "preparation_generated_roots": generated,
            "preparation_stamps": (world.preparation_baseline if world.preparation_baseline is not None else
                                   preparation_stamps(inputs, roots, resources, named, generated_roots=generated)),
        }

    @staticmethod
    def snapshot_is_current(project, build_system, snapshot, *, build_preferences=None):
        """Compare the supplied model's baseline, never substitute a disk model."""
        try:
            if mixed_sources_present(snapshot.get("dormant_language_roots", {})):
                _log_cache_miss(build_system, "dormant_language_sources")
                return False
            if build_preferences_key(snapshot.get("build_preferences"), build_system) != build_preferences_key(
                build_preferences, build_system
            ):
                observation.cache_check(snapshot.get("build_preferences"), build_preferences)
                _log_cache_miss(build_system, "build_preferences_changed")
                return False
            prepared = preparation_stamps(
                snapshot.get("preparation_inputs", ()),
                snapshot.get("preparation_roots", ()),
                snapshot.get("preparation_resource_sets", ()),
                snapshot.get("preparation_named_outputs", ()), snapshot.get("preparation_stamps"),
                snapshot.get("preparation_generated_roots", ()),
            )
            if snapshot.get("preparation_stamps") != prepared:
                _log_cache_miss(build_system, "preparation_stamps_changed")
                return False
            current_env = _environment_inputs(snapshot.get("environment_inputs", ()))
            if snapshot.get("environment_inputs") != current_env:
                _log_cache_miss(
                    build_system, "environment_inputs_changed",
                    lambda: changed_env_names(snapshot.get("environment_inputs"), current_env),
                )
                return False
            current_inputs = _inputs(project, build_system, snapshot.get("configuration_files", ()))
            if snapshot.get("inputs") != current_inputs:
                _log_cache_miss(
                    build_system, "configuration_inputs_changed",
                    lambda: changed_input_basenames(snapshot.get("inputs"), current_inputs),
                )
                return False
            return True
        except OSError as error:
            _log_cache_miss(build_system, "io_error", type(error).__name__)
            return False


__all__ = ["FastTestCache"]
