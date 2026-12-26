"""One compiler configuration and workspace lifecycle for launch and Fast Test."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .build_world_identity import build_world_fingerprint
from .lombok_agent import ensure_agent, worker_agents
from .java_source_layout import source_relative_path
from .jdt_compile_session import (
    JdtCompileError,
    PersistentJdtCompileSession,
    discover_target_system_entries,
    lombok_worker_jvm_arguments,
)
from .jdt_modules import ModuleCompileSession, compilation_modules, module_name
from .jdt_workspace_store import same_main
from .gradle_native_session import GradleNativeSession
from .native_compile_session import NativeCompileSession
from .maven_native_session import MavenNativeSession
from .configuration_inputs import environment_input_stamps

logger = logging.getLogger(__name__)


def indexed_tests_match(model, module_root, paths, *, store=None):
    """Match the selected test mirror only, never main or upstream test outputs."""
    modules = getattr(model, "modules", ())
    prefix = module_name(module_root) + "_test/src/" if modules else "test-src/"
    target = next((m for m in modules if Path(m["module_root"]) == module_root), {})
    encoding = target.get("test_compiler", {}).get("source_encoding", model.source_encoding)
    missing = set(paths)
    filenames = {path.rsplit("/", 1)[-1] for path in missing}
    if store is None:
        entries = model.indexed_sources(filenames)
    else:
        entries = store.source_index(module_root, module_root).items()
    for original, (relative, stamp) in entries:
        if not relative.startswith(prefix) or relative.rsplit("/", 1)[-1] not in filenames:
            continue
        source = Path(original)
        if not any(source.is_relative_to(root) for root in model.test_source_roots):
            continue
        current = PersistentJdtCompileSession._source_stamp(source)
        if current is None:
            continue
        path = relative[len(prefix):]
        if not PersistentJdtCompileSession._stamp_matches(tuple(stamp), current):
            # An edit can change the declaration without moving the file.
            declared = source_relative_path(source.read_bytes(), source.name, encoding)
            if declared is None:
                continue
            path = declared.as_posix()
        missing.discard(path)
        if not missing:
            return True
    return False


def module_compiler_options(model):
    return {name: getattr(model, name, default) for name, default in (
        ("module_name", None), ("module_descriptor", None), ("module_path", ()),
        ("patch_module", None), ("add_reads", ()), ("add_exports", ()),
    )}


def _native_configuration(model):
    if not any("native_compile" in m for m in model.modules):
        return None
    kind = "maven_native" if any("maven" in m["native_compile"] for m in model.modules) else "gradle_native"
    return {kind: True, "modules": model.modules,
            "configuration_stamps": model.configuration_stamps or {},
            "environment_stamps": environment_input_stamps(model.configuration_environment_names)}


def launch_compilation_configuration(plan):
    native = _native_configuration(plan)
    if native:
        return native
    return capture_compilation_configuration(
        target_java_home=plan.target_java_home, modules=plan.modules,
        target_module=plan.module_root,
        source_roots=plan.source_roots, classpath_entries=plan.dependency_entries,
        source_encoding=plan.source_encoding, source_level=plan.source_level,
        target_level=getattr(plan, "target_level", None) or plan.source_level,
        release_level=getattr(plan, "release_level", None),
        method_parameters=plan.method_parameters,
        processor_entries=plan.processor_entries, processor_names=plan.processor_names,
        processor_options=plan.processor_options,
        generated_source_directory=plan.generated_source_directory,
        processor_source_roots=plan.processor_source_roots,
        lombok_entries=plan.lombok_entries, java_agents=(),
        min_heap_mb=plan.worker_min_heap_mb, max_heap_mb=plan.worker_max_heap_mb,
        **module_compiler_options(plan),
    )


def test_compilation_configuration(world):
    native = _native_configuration(world)
    if native:
        return native
    return capture_compilation_configuration(
        target_java_home=world.target_java_home, modules=world.modules,
        target_module=world.module_root, split_tests=True,
        source_roots=world.main_source_roots, classpath_entries=world.main_dependencies,
        test_source_roots=world.test_source_roots, test_classpath_entries=world.test_dependencies,
        source_encoding=world.source_encoding, source_level=world.source_level,
        target_level=getattr(world, "target_level", None) or world.source_level,
        release_level=getattr(world, "release_level", None),
        method_parameters=world.method_parameters,
        processor_entries=world.processor_entries, processor_names=world.processor_names,
        processor_options=world.processor_options, java_agents=world.java_agents,
        lombok_entries=world.lombok_entries,
        generated_source_directory=world.generated_source_directory,
        processor_source_roots=world.processor_source_roots,
        extra_jvm_arguments=world.extra_worker_jvm_arguments,
        min_heap_mb=world.worker_min_heap_mb, max_heap_mb=world.worker_max_heap_mb,
        **module_compiler_options(world),
    )


def capture_compilation_configuration(*, target_java_home, modules=(), target_module=None, lombok_entries=(),
                                      split_tests=False, **options):
    """Capture the constructor arguments once after Probe; cache hits only read JSON."""
    target_java_home = Path(target_java_home)
    options = {
        "test_source_roots": (), "test_classpath_entries": (), "extra_jvm_arguments": (),
        **options,
        "classpath_entries": (
            *discover_target_system_entries(target_java_home, options.get("target_level") or options["source_level"]),
            *options["classpath_entries"],
        ),
    }
    if modules:
        options.update(
            modules={module_name(m["module_root"], m.get("source_set", "")): m for m in compilation_modules(modules)},
            target_module=target_module, split_tests=split_tests,
        )
    # Use this exact JSON for identity AND compiler construction. No second
    # identity-only field list that can drift away from the actual JDT inputs.
    options = json.loads(json.dumps(options, default=str))
    outputs = {str(Path(m[key])) for m in modules
               for key in ("output_directory", "test_output_directory") if key in m}
    scopes = [m for m in options.get("modules", {}).values()]
    if split_tests:
        scopes += [m["test_compiler"] for m in scopes if m.get("test_compiler")]
    # Use the provider's processor selection, never the classpath or JAR name.
    project_lombok = tuple(dict.fromkeys(
        p for scope in scopes for p in scope.get("lombok_entries", ())
    )) if scopes else tuple(map(str, lombok_entries))
    extra_agents = options["java_agents"]
    options["java_agents"], lombok = worker_agents(project_lombok, extra_agents)
    outputs.update(str(Path(p)) for scope in scopes for p in scope.get("generation_stage", {}).get("outputs", ()))
    # Fingerprint each binary once. Tests depend on main, but an application
    # must not need the test classpath in order to recognize identical main.
    def fingerprint(paths):
        return build_world_fingerprint(
            configuration_inputs=(),
            javac_executable=target_java_home / "bin" / ("javac.exe" if os.name == "nt" else "javac"),
            compile_classpath=(Path(p) for p in paths if str(Path(p)) not in outputs),
        )

    main = dict.fromkeys((
        *options["classpath_entries"], *options["processor_entries"],
        *map(str, lombok_entries), *(agent.partition("=")[0] for agent in extra_agents),
        *(p for scope in options.get("modules", {}).values()
          for key in ("classpath", "processor_entries", "lombok_entries") for p in scope.get(key, ())),
    ))
    extra = dict.fromkeys((
        *(p for p in options["test_classpath_entries"] if p not in main),
        *(p for scope in scopes for key in ("classpath", "test_classpath", "processor_entries", "lombok_entries")
          for p in scope.get(key, ()) if p not in main),
    ))
    return {"options": options, "binary_inputs": fingerprint(main),
            **({"test_binary_inputs": fingerprint(extra)} if extra else {}),
            **({"lombok": lombok} if lombok else {})}


def compile_session_identity(configuration, *, candidate, worker_java, build_java_home=None):
    """The same saved constructor inputs identify live and persisted compilers."""
    if configuration.get("gradle_native") or configuration.get("maven_native"):
        return {**configuration, "build_java_home": str(build_java_home)}
    options = dict(configuration["options"])
    if any(m.get("generation_stage") or m.get("test_compiler", {}).get("generation_stage")
           for m in options.get("modules", {}).values()):
        options["generation_java_home"] = str(build_java_home)
    options["extra_jvm_arguments"] = [
        *options["extra_jvm_arguments"],
        *lombok_worker_jvm_arguments(worker_java.major, lombok_enabled=bool(configuration.get("lombok"))),
    ]
    return {"worker": candidate.root.name, "worker_java_home": str(worker_java.home),
            "options": options, "binary_inputs": configuration["binary_inputs"],
            **({"test_binary_inputs": configuration["test_binary_inputs"]} if "test_binary_inputs" in configuration else {}),
            **({"lombok_policy": configuration["lombok"]["policy"]} if configuration.get("lombok") else {})}


def reuse_compile_session(workspace, compiler, configuration, *, candidate, worker_java,
                          resource_modules=(), build_java_home=None):
    """Preparation may change resources without changing the JavaBuilder project."""
    if workspace is None or compiler is None or not compiler.ready or isinstance(compiler, NativeCompileSession):
        return False
    identity = compile_session_identity(configuration, candidate=candidate,
        worker_java=worker_java, build_java_home=build_java_home)
    if workspace.identity != identity:
        if not isinstance(compiler, ModuleCompileSession) or not same_main(workspace.identity, identity):
            return False
        compiler.attach_tests(identity["options"])
        workspace.update_identity(identity)
    if isinstance(compiler, ModuleCompileSession):
        compiler.refresh_runtime_inputs(resource_modules)
    logger.info("jdt.workspace.live_reused workspace=%r", str(workspace.root))
    return True


def open_compile_session(configuration, *, store, project_root, module_root,
                         candidate, worker_java, resource_modules=(), build_java_home=None,
                         existing_only=False):
    """Bind the saved compiler arguments to the selected Worker and workspace."""
    identity = compile_session_identity(configuration, candidate=candidate,
                                       worker_java=worker_java, build_java_home=build_java_home)
    if configuration.get("lombok"):
        try:
            ensure_agent()
        except JdtCompileError as exc:
            info = configuration["lombok"]
            exc.context["lombok"] = {"project_versions": info["project_versions"],
                                      "requested_agent_version": info["agent_version"]}
            raise
    workspace = store.claim(project_root=project_root, module_root=module_root, identity=identity,
                            existing_only=existing_only)
    if workspace is None:
        return None
    if configuration.get("gradle_native") or configuration.get("maven_native"):
        factory = MavenNativeSession if configuration.get("maven_native") else GradleNativeSession
        return workspace, factory(workspace.root, configuration["modules"], module_root, build_java_home)
    arguments = dict(identity["options"])
    for key in ("source_roots", "classpath_entries", "test_source_roots", "test_classpath_entries", "processor_entries"):
        arguments[key] = tuple(Path(p) for p in arguments[key])
    factory = PersistentJdtCompileSession
    if "modules" in arguments:
        factory = ModuleCompileSession
        arguments["modules"] = tuple(arguments["modules"].values())
        arguments["target_module"] = Path(arguments["target_module"])
        arguments["runtime_modules"] = resource_modules
    compiler = factory(root=workspace.root, candidate=candidate, worker_java_home=worker_java.home,
                       preserve_root_on_close=True, **arguments)
    if workspace.refresh_tests:
        compiler.refresh_tests = True
    return workspace, compiler


def initialize_compile_session(compiler, *, reuse_workspace, reuse_source_mirror=False, run_operation=None, probe_refreshed=False):
    """Cold FULL, or reopen then synchronize only edits; return the actual build."""
    if isinstance(compiler, NativeCompileSession):
        return compiler.start(reuse_workspace=reuse_workspace, run_operation=run_operation,
                              probe_refreshed=probe_refreshed)
    result = (
        compiler.start(reuse_workspace=True, build_on_reuse=False)
        if reuse_workspace
        else compiler.start(reuse_source_mirror=True) if reuse_source_mirror else compiler.start()
    )
    if reuse_workspace:
        changed = compiler.workspace_source_changes()
        if changed or getattr(compiler, "generation_pending", False):
            result = compiler.compile(changed)
    return result


def compile_project_changes(project, sources):
    """Both app and test requests can advance the test workspace's main outputs."""
    result = project.compiler.compile(sources)
    for observer in (getattr(project, "merged_test_module", None), getattr(project, "test_post", None)):
        if observer:
            observer.observe(result)
    return result


def accept_compile_session(compiler, workspace):
    """Publish the accepted source baseline after the caller checks its outcome/cancellation."""
    compiler.accept_baseline()
    compiler.save_source_index()
    workspace.mark_initialized()
