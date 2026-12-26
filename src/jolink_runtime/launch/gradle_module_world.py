"""Translate resolved Gradle projects into the shared persistent JDT model."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .compiler_profile import classify_compiler_arguments
from .compiler_backend import fallback_reason
from .gradle_backend import source_sets
from .jdt_compile_session import JdtCompileError, SUPPORTED_JAVA_LEVELS, resolve_compile_platform, select_target_system_home
from .module_configuration import module_configuration, unrepresented_patches


class GradleModuleError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.error_code = code


LANGUAGE_SUFFIXES = (".java", ".groovy", ".kt", ".scala")
logger = logging.getLogger(__name__)


def _foreign_inputs(source, task):
    """Only consider additional compilers in the selected project/source-set graph."""
    if not source.get("classesTask") or not (set(source["classesDirectories"]) - {task["destinationDirectory"]}):
        return {}
    java = set(source["javaSourceDirectories"])
    return {p: LANGUAGE_SUFFIXES[1:] if p in java else LANGUAGE_SUFFIXES
            for p in source["languageRoots"]}


def _source_patterns(source_set, task):
    # A file must pass both Gradle filters; unioning their includes widens the build.
    groups = [p for p in (source_set.get("javaIncludes"), task.get("sourceIncludes")) if p]
    excludes = list(dict.fromkeys((*source_set.get("javaExcludes", ()), *task.get("sourceExcludes", ()))))
    return {**({"includes": groups[0]} if groups else {}),
            **({"also_includes": groups[1]} if len(groups) == 2 else {}),
            **({"excludes": excludes} if excludes else {})}


def mixed_sources_present(candidates):
    return any(path.suffix in suffixes for root, suffixes in candidates.items()
               for path in Path(root).rglob("*") if path.is_file())


def _runtime_output(source, destination):
    roots = source["classesDirectories"]
    # Prefer the closest enclosing root. The primary output can be only a
    # nested versioned compilation rather than a classpath entry itself.
    return max((p for p in roots if Path(destination).is_relative_to(p)), key=len,
               default=next(iter(roots), destination))


def dormant_language_roots(modules):
    return next((m["dormant_language_roots"] for m in modules if m.get("dormant_language_roots")), {})


def _trees(values):
    # File selectors form a union. Their discovery order isn't compiler order.
    return sorted(values, key=lambda t: json.dumps(t, sort_keys=True))


def _prepared_sources(source, task):
    """Additional generated Java trees attached to JavaCompile, not its SourceSet."""
    roots = tuple(map(Path, source["javaSourceDirectories"]))
    outputs = tuple(map(Path, task.get("extraGeneratedPaths", ())))
    if not outputs or not task.get("sourcePreparation"):
        return None
    trees = [t for t in task.get("taskSourceTrees", ())
             if not any(Path(t["directory"]).is_relative_to(root) for root in roots)
             and any(Path(t["directory"]).is_relative_to(out) for out in outputs)]
    if not trees:
        return [] if all(any(out.is_relative_to(root) for root in roots) for out in outputs) else None
    # Some Gradle file collections flatten their PatternSet during visitation.
    # The completed task selection is authoritative, including custom filters.
    selected = {Path(t["directory"]): [] for t in trees}
    for path in map(Path, task["sourceFiles"]):
        if path.suffix != ".java" or any(path.is_relative_to(root) for root in roots):
            continue
        root = next((r for r in selected if path.is_relative_to(r)), None)
        if root is None:
            return None
        selected[root].append(path.relative_to(root).as_posix())
    return [{"directory": str(root), "includes": sorted(files)}
            for root, files in sorted(selected.items()) if files]


def _native_reason(model, scopes, candidates):
    # A target inside an included build is not itself a cross-build dependency.
    if model.get("compositeCompilation"):
        builds = {m.get("buildPath", "") for m in model["modules"]}
        if len(builds) != 1 or "" in builds:
            return "CROSS_BUILD_DEPENDENCY"
    root_owners = {}
    compiler_outputs = {task["destinationDirectory"] for _, task in scopes}
    for source, task in scopes:
        if stage := task.get("generationStage"):
            if not compiler_outputs.issuperset(stage["compilers"].values()):
                return "EXTERNAL_GENERATOR_COMPILER"
        # Different filters may share a directory. The incremental mirror only
        # has one destination per actual file, not per compilation of that file.
        for root in source["javaSourceDirectories"]:
            previous = root_owners.setdefault(root, [])
            if previous and not set(task["sourceFiles"]).isdisjoint(
                path for owner in previous for path in owner["sourceFiles"]
            ):
                return "SHARED_COMPILATION_UNIT"
            previous.append(task)
        if source.get("classesDirectories") and task["destinationDirectory"] not in source["classesDirectories"]:
            return "CUSTOM_DESTINATION"
        if source.get("archive"):
            if not source.get("plainArchive"):
                return "ADDITIONAL_OUTPUT"
            # An automatic module derives its identity from the packaged JAR.
            if source.get("automaticModule") and (
                model.get("testRuntime", {}).get("useModulePath")
                or source["archive"] in model.get("runtimeLaunch", {}).get("modulePath", ())
                or any(source["archive"] in t.get("jpms", {}).get("modulePath", ()) for _, t in scopes)
            ):
                return "ADDITIONAL_OUTPUT"
        if source.get("extraOutputDirs"):
            return "ADDITIONAL_OUTPUT"
        if task.get("customCompileActions"):
            return "CUSTOM_COMPILE_ACTION"
        if task.get("generatedSourceDependencies"):
            # The Probe already ran the producers. JDT can consume their
            # declared Java roots if changes will also refresh preparation.
            if _prepared_sources(source, task) is None:
                return "UNMAPPED_SOURCE_PRODUCER"
        if task.get("fileBackedCompilerArguments") or task.get("compilerArgumentProvidersUnmodeled"):
            return "DYNAMIC_COMPILER_INPUT"
        profile = classify_compiler_arguments(task["compilerArgsPrivate"])
        source_level, target_level, release_level = _compiler_levels(task)
        if source_level not in SUPPORTED_JAVA_LEVELS or target_level not in SUPPORTED_JAVA_LEVELS or source_level > target_level:
            return "LEGACY_JAVA_LEVEL"
        home = Path(task["compilerJavaHome"])
        effective_release = release_level
        if profile.add_modules:
            try:
                home, effective_release = resolve_compile_platform(
                    home,
                    compiler_major=task.get("compilerJavaVersion"),
                    target_level=target_level,
                    release_level=release_level,
                )
            except JdtCompileError:
                return "JAVAC_MODULE_RESOLUTION"
        if reason := profile.native_reason(target_level, home, task.get("jpms"), release_level=effective_release):
            return reason
    if mixed_sources_present(candidates):
        return "MIXED_LANGUAGE_SOURCES"
    return None


def _level_int(value) -> int:
    return int(str(value).removeprefix("1."))


def _compiler_levels(task) -> tuple[int, int, int | None]:
    release = task.get("release")
    if release is not None:
        level = _level_int(release)
        return level, level, level
    target = _level_int(task["targetCompatibility"])
    source = _level_int(task.get("sourceCompatibility") or target)
    return source, target, None


def _compiler_settings(task: dict, *, native=False, resources=(), upstream=None) -> dict:
    from .gradle_runtime_build_world import _processor_facts

    args = task["compilerArgsPrivate"]
    source_level, target_level, release_level = _compiler_levels(task)
    compiler_home = Path(task["compilerJavaHome"])
    compiler = dict(compiler_java_home=str(compiler_home), compiler_jdk_source=task.get("compilerJdkSource"),
                    compiler_jdk_major=task.get("compilerJavaVersion"), compiler_fork=task.get("fork"),
                    declared_release=release_level)
    if native:
        # Gradle evaluates the actual toolchains, compiler plugins and APT; do
        # not translate them into ECJ options or claim checks were skipped.
        return dict(**module_configuration(task.get("jpms", {}), classify_compiler_arguments(args),
                                           basedir=task.get("projectDirectory", ".")),
                    source_encoding=task["encoding"], source_level=source_level,
                    target_level=target_level, release_level=release_level,
                    method_parameters="-parameters" in args,
                    target_java_home=str(compiler_home), **compiler,
                    processor_entries=[], lombok_entries=[])
    profile = classify_compiler_arguments(args)
    if profile.unresolved_arguments or task.get("compilerArgumentProvidersUnmodeled"):
        raise GradleModuleError(
            "GRADLE_COMPILE_CONFIGURATION_UNMODELED",
            "Gradle compiler arguments cannot be mapped to JDT.",
        )
    processors, lombok = [], []
    for path in task["annotationProcessorPath"] if "-proc:none" not in args else []:
        if upstream:
            path = upstream.get(path, path)
        _, is_lombok = _processor_facts(Path(path))
        if is_lombok:
            lombok.append(path)
        if not is_lombok or profile.processor_names:
            processors.append(path)
    outputs = task.get("processorTemporaryOutputs", {})
    target_home, effective_release = resolve_compile_platform(
        compiler_home,
        compiler_major=task.get("compilerJavaVersion"),
        target_level=target_level,
        release_level=release_level,
    )
    return {
        **module_configuration(task.get("jpms", {}), profile, basedir=task.get("projectDirectory", ".")),
        "skipped_compiler_checks": list(profile.skipped_checks),
        "source_level": source_level,
        "target_level": target_level,
        **compiler,
        "release_level": effective_release,
        "generated_source_directory": task.get("generatedSourceOutputDirectory"),
        "processor_source_roots": task.get("sourcePath"),
        # Unlike Maven, Gradle normally keeps resources outside CLASS_OUTPUT.
        "processor_output_roots": [task["destinationDirectory"]]
        if processors and task["destinationDirectory"] in resources else [],
        "source_encoding": task["encoding"],
        "target_java_home": str(target_home),
        "method_parameters": profile.method_parameters,
        "processor_entries": processors,
        "lombok_entries": lombok,
        "processor_names": list(profile.processor_names),
        "processor_options": profile.processor_options,
        "processor_cache_files": {key: outputs[value] for key, value in profile.processor_options.items()
                                  if value in outputs},
    }


def _projects(modules, native):
    """JDT uses one project per auxiliary Java source set. Gradle owns its original task graph."""
    for item in modules:
        yield item
        if not native:
            for name, source in item.get("selectedVariants", {}).items():
                yield {"projectDirectory": item["projectDirectory"], "source_set": name,
                       "main": source, "compileJava": source["compileTask"]}


def module_world(model: dict, *, planning=False) -> tuple[tuple[dict, ...], dict, tuple[Path, ...]]:
    prepared = model.get("preparedUpstreams") if model.get("verifiedBackend") != "gradle_native" else None
    upstream = prepared["paths"] if prepared else {}
    upstream_sets = {(m["projectDirectory"], name): source for m in model["modules"]
                     if prepared and m["projectDirectory"] in prepared["roots"]
                     for name, source, _ in source_sets(m)}
    facts = {item["projectDirectory"]: item for item in model["modules"]
             if not prepared or item["projectDirectory"] not in prepared["roots"]}
    selected = model["projectDirectory"]
    owners = {(m["projectDirectory"], name): (source, task)
              for m in facts.values() for name, source, task in source_sets(m)}
    scopes_and_tasks = owners.values()
    candidates = {}
    for source, compiler in scopes_and_tasks:
        candidates.update(_foreign_inputs(source, compiler))
    reason = _native_reason(model, scopes_and_tasks, candidates)
    if not reason and model.get("verifiedBackend") == "gradle_native":
        reason = fallback_reason(model)
    native = reason is not None
    if not planning:
        logger.info("gradle.backend.select scope=%s module=%s compile_backend=%s reason=%s",
                    model["exportScope"], selected, "gradle_native" if native else "jdt", reason or "JDT_ELIGIBLE")
    output_sources = {
        s["resourcesDirectory"]: s.get("preparedResourceDirectories", s["resourceDirectories"])
        for s, _ in scopes_and_tasks if s.get("resourcesDirectory")
    }
    # A shared resource/classes output must still resolve as the producing
    # Java project on downstream compile classpaths (including compileTestJava).
    for _, task in scopes_and_tasks:
        output_sources.pop(task["destinationDirectory"], None)
    deferred = {p for _, task in scopes_and_tasks for p in task.get("generationStage", {}).get("outputs", ())}

    # A resource producer can share its destination with a compiler. Native
    # compilation owns those outputs; only the producer's inputs invalidate
    # preparation. JDT still reads prepared resources directly.
    if native:
        build_outputs = {
            Path(p) for s, task in scopes_and_tasks
            for p in (*s["classesDirectories"], task["destinationDirectory"], *s.get("preparedResourceDirectories", ()))
            if p
        }
    else:
        build_outputs = set(map(Path, deferred))

    def preparation_input(path):
        if not build_outputs:
            return True
        path = Path(path)
        return path not in build_outputs and build_outputs.isdisjoint(path.parents)

    def classpath(entries, *, runtime=False):
        paths = []
        for raw in entries:
            artifact = model.get("projectArtifacts", {}).get(raw)
            if raw in upstream:
                paths.append(upstream[raw])
                continue
            if artifact:
                key = artifact["projectDirectory"], artifact.get("sourceSet", "main")
                if key in upstream_sets:
                    # A plain project JAR can be an alias of the classes and
                    # resources directories. Transformed archives retain their own path.
                    source = upstream_sets[key]
                    paths.extend(upstream[p] for p in source["classesDirectories"])
                    if runtime:
                        paths.extend(upstream[p] for p in (*source.get("preparedResourceDirectories", ()),
                                                          *source.get("extraOutputDirs", ())) if p in upstream)
                    continue
                source, task = owners[key]
                if native and (artifact.get("sourceSet", "main") != "main" or source.get("archive") == raw):
                    # Preserve the actual resolved variant (including archive-only
                    # resources); the native session maps it to the consumer's copy.
                    paths.append(raw)
                    continue
                if native and artifact["kind"] == "jar":
                    paths.extend(source["classesDirectories"])
                elif native and artifact["kind"] in {"classes", "extra"}:
                    paths.append(raw)
                elif artifact["kind"] != "resources":
                    paths.append(task["destinationDirectory"])
                if runtime and artifact["kind"] in {"jar", "resources"}:
                    paths.extend(
                        p
                        for p in source.get("preparedResourceDirectories", source["resourceDirectories"])
                        if native or p in deferred or Path(p).is_dir()
                    )
                if native and artifact["kind"] == "jar":
                    paths.extend(source.get("extraOutputDirs", ()))
            elif raw in output_sources:
                if runtime:
                    paths.extend(p for p in output_sources[raw] if native or p in deferred or Path(p).is_dir())
            else:
                paths.append(raw)
        return list(dict.fromkeys(paths))

    modules = []
    for item in _projects(facts.values(), native):
        main = item["main"]
        compile = item["compileJava"]
        test = item.get("compileTestJava")
        preparations = [task.get("sourcePreparation", {}) for task in (compile, test or {})]
        if not native:
            preparations.extend(task["compilerArgumentInputs"] for task in (compile, test or {})
                                if "compilerArgumentInputs" in task)
        if native:
            preparations.extend(s["compileTask"].get("sourcePreparation", {}) for s in item.get("selectedVariants", {}).values())
        if item["projectDirectory"] == selected and "source_set" not in item:
            preparations.append(model.get("testRuntime", {}).get("argumentInputs", {}))
        settings = _compiler_settings(compile, native=native, upstream=upstream,
                                      resources=main.get("preparedResourceDirectories", ()))
        output = compile["destinationDirectory"]
        test_output = (
            test["destinationDirectory"]
            if test
            else str(Path(item["projectDirectory"]) / "build/classes/java/test")
        )
        if native:
            # A multi-release build may write a versioned compilation under
            # META-INF/versions/N. The JVM classpath uses the *SourceSet* root,
            # not that inner JavaCompile directory.
            output = _runtime_output(main, output)
            if test:
                test_output = _runtime_output(item["test"], test_output)
        dependencies = classpath(compile["classpath"])
        allowed_patches = [*main["javaSourceDirectories"], *item.get("test", {}).get("javaSourceDirectories", ()), output, test_output]
        for task in (compile, test):
            if not native and task and unrepresented_patches(classify_compiler_arguments(task["compilerArgsPrivate"]), allowed_patches, item["projectDirectory"]):
                raise GradleModuleError("GRADLE_COMPILE_CONFIGURATION_UNMODELED", "External --patch-module inputs are not mapped to the JDT project.")
        settings["module_path"] = classpath(settings["module_path"])
        modules.append(
            {
                "module_root": item["projectDirectory"],
                "artifact_aliases": [path for path, artifact in model.get("projectArtifacts", {}).items()
                                     if artifact["projectDirectory"] == item["projectDirectory"]
                                     and artifact.get("sourceSet", "main") == main.get("name", "main")
                                     and artifact["kind"] != "resources"],
                "source_roots": main["javaSourceDirectories"],
                "test_source_roots": item["test"]["javaSourceDirectories"]
                if test
                else [],
                "output_directory": output,
                **({"source_set": item["source_set"]} if "source_set" in item else {"test_output_directory": test_output}),
                "classpath": dependencies,
                "test_classpath": [
                    p
                    for p in classpath(test["classpath"])
                    if p not in {output, test_output} and p not in dependencies
                ]
                if test
                else [],
                "resource_roots": main.get("preparedResourceDirectories", main["resourceDirectories"]),
                "test_resource_roots": item.get("test", {}).get("preparedResourceDirectories", []),
                "preparation_resource_sets": [tree for facts in preparations for tree in facts.get("extraInputTrees", ())
                                              if preparation_input(tree["directory"])],
                **settings,
            }
        )
        if test:
            modules[-1]["test_compiler"] = {
                **_compiler_settings(test, native=native, upstream=upstream,
                                     resources=item["test"].get("preparedResourceDirectories", ())),
                "classpath": [
                    p for p in classpath(test["classpath"]) if p != test_output
                ],
            }
            modules[-1]["test_compiler"]["module_path"] = classpath(modules[-1]["test_compiler"]["module_path"])
        if not native:
            # JDT reads Gradle's prepared resources directly, so watch those outputs too.
            resource_inputs = [p for s in (main, item.get("test", {})) for p in s.get("resourcePreparationInputs", ())
                               if preparation_input(p)]
            for scope, key, task in (("main", "source_patterns", compile), ("test", "test_source_patterns", test)):
                if task and (stage := task.get("generationStage")):
                    module = modules[-1]
                    compiler = module if scope == "main" else module["test_compiler"]
                    compiler["generation_stage"] = dict(stage, root=model["rootDirectory"])
                    roots = "source_roots" if scope == "main" else "test_source_roots"
                    module[roots] = [p for p in module[roots] if p not in stage["sources"]]
                elif task and task.get("generatedSourceDependencies") and (trees := _prepared_sources(item[scope], task)):
                    # Probe ran the producer. Give each consuming project its own
                    # generated-src mirror, even when main and test share files.
                    compiler = modules[-1] if scope == "main" else modules[-1]["test_compiler"]
                    compiler["generation_stage"] = dict(tasks=[], compilers={}, outputs=[], sources=[],
                                                         extraInputTrees=trees, extraInputFiles=[])
                if task and (patterns := _source_patterns(item[scope], task)):
                    modules[-1][key] = patterns
        else:
            variants = list(item.get("selectedVariants", {}).values())
            scopes = [main, *variants] + ([item["test"]] if test else [])
            archives = [s["archive"] for s in scopes if "archive" in s]
            outputs = list(dict.fromkeys(p for s in scopes for p in
                           (*s["classesDirectories"], *s.get("preparedResourceDirectories", ()),
                            *s.get("extraOutputDirs", ())) if p))
            stages = [task["generationStage"] for _, _, task in source_sets(item) if task.get("generationStage")]
            owned = tuple(Path(p) for stage in stages for p in stage["outputs"])
            def original(path):
                return not any(Path(path).is_relative_to(out) for out in owned)
            resource_inputs = sorted(set(
                p for s in scopes for p in (*s["resourceDirectories"], *s.get("resourcePreparationInputs", ()))
                if p not in outputs and preparation_input(p) and original(p)
            ))
            tasks = [t for s in scopes for t in (s["classesTask"], *s.get("extraOutputTasks", ()))]
            tasks.extend(s["archiveTask"] for s in scopes if "archiveTask" in s)
            modules[-1]["native_compile"] = {
                "build_root": model["rootDirectory"],
                "compiler_arguments": {t["taskPath"]: t.get("compilerArgsIdentity")
                    for _, _, t in source_sets(item) if t.get("taskPath")},
                "tasks": list(dict.fromkeys(item.get("buildPath", "") + t for t in tasks)),
                "main_task": item.get("buildPath", "") + main["classesTask"],
                "outputs": [*outputs, *archives],
                "archives": archives,
                "resource_inputs": resource_inputs,
            }
            for source, primary, key in ((main, output, "main_patches"),
                                         (item.get("test", {}), test_output, "test_patches")):
                modules[-1]["native_compile"][key] = [p for p in
                    (*source.get("classesDirectories", ()), *source.get("preparedResourceDirectories", ()),
                     *source.get("extraOutputDirs", ())) if p != primary]
            for field in ("extraInputFiles", "extraInputTrees", "extraGeneratedPaths", "extraUnownedDirs", "deferredInputTasks"):
                values = [v for part in (*scopes, compile, test or {},
                                         *(s.get("compileTask", {}) for s in variants),
                                         *(s.get("archiveInputs", {}) for s in scopes)) for v in part.get(field, ())]
                if values:
                    modules[-1]["native_compile"][field] = (_trees(values) if field == "extraInputTrees"
                        else values if field == "deferredInputTasks" else sorted(set(values)))
            # Native compilation also owns these producers. Watch the original
            # inputs, never invalidate the build with its own generated files.
            plan = modules[-1]["native_compile"]
            if stages:
                plan["extraGeneratedPaths"] = sorted({*plan.get("extraGeneratedPaths", ()), *map(str, owned)})
                plan["extraInputTrees"] = _trees([*plan.get("extraInputTrees", ()),
                    *(t for stage in stages for t in stage["extraInputTrees"] if original(t["directory"]))])
                plan["extraInputFiles"] = sorted({*plan.get("extraInputFiles", ()),
                    *(p for stage in stages for p in stage["extraInputFiles"] if original(p))})
            modules[-1]["source_roots"] = list(dict.fromkeys(
                p for s in (main, *variants) for p in s["languageRoots"] if original(p)))
            modules[-1]["test_source_roots"] = [p for p in item["test"]["languageRoots"] if original(p)] if test else []
            if test and item["projectDirectory"] != selected:
                # Track upstream test outputs as producer inputs, not selectable tests.
                modules[-1]["source_roots"].extend(modules[-1]["test_source_roots"])
        modules[-1]["preparation_resource_sets"] = _trees(modules[-1]["preparation_resource_sets"])
        modules[-1]["preparation_inputs"] = sorted(set([
            *resource_inputs,
            *(p for facts in preparations for p in facts.get("extraInputFiles", ()) if preparation_input(p)),
        ]))
    target = next(item for item in modules if item["module_root"] == selected)
    if prepared:
        target["preparation_inputs"].extend(prepared["inputs"])
        target["preparation_resource_sets"].extend(prepared["trees"])
        target["preparation_roots"] = [p for p in upstream.values() if Path(p).is_dir()]
        target["preparation_inputs"].extend(p for p in upstream.values() if Path(p).is_file())
    if native:
        target["native_compiler_reasons"] = [reason]
    if "runtimeLaunch" in model:
        target["runtime_module_path"] = classpath(model["runtimeLaunch"]["modulePath"], runtime=True)
    if candidates and not native:
        target["dormant_language_roots"] = candidates
        # Empty optional language outputs are not missing Java dependencies.
        empty = {p for source, task in scopes_and_tasks if _foreign_inputs(source, task)
                 for p in source["classesDirectories"] if p != task["destinationDirectory"] and not Path(p).exists()}
        for module in modules:
            for m in (module, module.get("test_compiler", {})):
                for key in ("classpath", "test_classpath"):
                    if key in m:
                        m[key] = [p for p in m[key] if p not in empty]
    runtime = (
        model.get("testRuntime", {}).get("classpath", ())
        if model["exportScope"] == "test"
        else model["main"]["runtimeClasspath"]
    )
    return (
        tuple(modules),
        target,
        tuple(Path(p) for p in classpath(runtime, runtime=True)),
    )
