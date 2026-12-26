"""Maven-exported module facts shared by Runtime and Fast Test."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

from .jdt_compile_session import resolve_compile_platform, select_target_system_home
from .maven import MavenBuildSystemAdapter
from .maven_probe import MavenProbeError
from .maven_reactor_plugins import bind_plugin_inputs
from .maven_compile_scope import (
    compiler_parameters,
    probe_compiler_scope,
    compiler_source_patterns,
)
from .processor_path import jdt_processor_paths, processor_path, processor_settings
from .module_configuration import module_configuration, unrepresented_patches
from .maven_compiler_policy import native_compiler_required
from .toolchain import JavaToolchainCandidate


def compiler_environment(maven, scope, snapshot, build_jdk, *, test=False):
    """Maven resolves fork and toolchain precedence. Unknown launchers stay native."""
    executable = snapshot.get("testCompilerExecutable" if test else "compilerExecutable")
    jdk = build_jdk
    custom = False
    # Maven's PATH starts with build_jdk/bin. A bare javac selects that JDK.
    if executable and executable != build_jdk.javac_executable.name:
        path = Path(executable)
        resolved = path.resolve()
        candidate = JavaToolchainCandidate.from_home(resolved.parent.parent, "maven_compiler")
        if (path.is_absolute() and resolved == candidate.javac_executable and candidate.has_runtime
                and candidate.has_compiler and candidate.major_version):
            jdk = candidate
        else:
            custom = True
    return maven._compiler_model(scope, build_jdk=jdk, runtime_jdk=jdk), jdk, custom


def skipped_preparation_steps(modules) -> tuple[str, ...]:
    return tuple(dict.fromkeys(step for module in modules for step in module.get("skipped_build_steps", ())))


def preparation_warnings(steps) -> tuple[str, ...]:
    if not steps:
        return ()
    return ("Development preparation skipped build steps: " + ", ".join(steps) + ".",)


def _compile_platform(compiler_jdk, compiler, mixed_target=None):
    # Maven owns the legacy platform; no Java 6 installation is needed to
    # compile or run Java 6 bytecode with the project's selected JDK 8.
    if mixed_target or compiler["native_legacy"]:
        return compiler_jdk.home, None
    return resolve_compile_platform(
        compiler_jdk.home,
        compiler_major=compiler_jdk.major_version,
        target_level=compiler["target_level"],
        release_level=compiler["release_level"],
    )


def _requires_native_compiler(compiler, profile, configurations, home, jpms, *, release_level=None):
    return compiler["native_legacy"] or native_compiler_required(
        configurations, profile, level=compiler["target_level"], java_home=home, jpms=jpms,
        release_level=release_level,
    )


def _reactor_test_profile(profile, snapshot, snapshots):
    """Keep each upstream binary patch separate from this project's source patch."""
    views = {}
    if not profile.patch_modules:
        return profile, views
    base = Path(snapshot["project"]["baseDirectory"])
    classpath = {Path(p).resolve() for p in snapshot["testClasspathElements"]}
    patches = {}
    for s in snapshots:
        if s is snapshot or not s.get("testSourcesRequired"):
            continue
        patches[Path(s["testOutputDirectory"]).resolve()] = (s, s.get("preparedTestModule"))
        if jar := s.get("preparedTestJar"):
            patches[Path(s["testJarSource"])] = (s, str(Path(jar).with_name("jar-module")))
    remaining = []
    for patch in profile.patch_modules:
        name, _, paths = patch.partition("=")
        path = (base / paths).resolve()
        producer, view = patches.get(path, (None, None))
        if not name or not producer or producer.get("jpms", {}).get("test", {}).get("patchModule") != name:
            remaining.append(patch)
            continue
        cached = Path(producer.get("preparedTestOutput") or path).resolve()
        if cached not in classpath:
            remaining.append(patch)
        elif view:
            views[producer["producedArtifact"]] = view
            views[str(cached)] = None  # included in the named module, not on the classpath
    return replace(profile, patch_modules=tuple(remaining)), views


def load_module_worlds(
    output: Path, target: Path, build_jdk, *, tests: bool
) -> tuple[dict, ...]:
    maven = MavenBuildSystemAdapter()
    effective = {}
    for path in output.glob("*.pom.xml"):
        root = ET.parse(path).getroot()
        coordinate = tuple(
            root.findtext("{*}" + key) for key in ("groupId", "artifactId", "version")
        )
        effective[coordinate] = root
    snapshots = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(output.glob("*.json"))
    ]
    local_outputs = {str(Path(s["outputDirectory"])) for s in snapshots}
    local_outputs.update(str(Path(s["testOutputDirectory"])) for s in snapshots)
    # Shared JARs already exist before JDT starts. Only unbuilt reactor outputs
    # require a native compiler to supply the processor loading path.
    local_outputs.update(s["producedArtifact"] for s in snapshots
                         if s.get("producedArtifact") and not s.get("sharedArtifact"))
    modules = []
    for snapshot in snapshots:
        project = snapshot["project"]
        directory = Path(project["baseDirectory"])
        selected = directory == target
        include_tests = tests and (
            selected or snapshot.get("testSourcesRequired", False)
        )
        root = effective[
            tuple(project[key] for key in ("groupId", "artifactId", "version"))
        ]
        for label, prefix in (("main", "compiler"), ("test", "testCompiler")):
            if label == "test" and not include_tests:
                continue
            if snapshot.get(prefix + "ConfigurationAmbiguous", False) and not snapshot.get(prefix + "NativeSourcePasses"):
                raise MavenProbeError(
                    "MAVEN_COMPILER_EXECUTION_AMBIGUOUS",
                    "Multiple active Maven compiler executions have different configurations.",
                    context={"scope": label, "module": str(directory),
                             "execution_ids": snapshot.get(prefix + "ExecutionIds", [])},
                )
        main_scope = probe_compiler_scope(root, snapshot)
        compiler, main_jdk, custom = compiler_environment(maven, main_scope, snapshot, build_jdk)
        plugin = maven._find_build_plugin(main_scope, "maven-compiler-plugin")
        configurations = maven._compiler_configurations(plugin)
        profile = maven._compiler_argument_profile(configurations)
        main_jpms = snapshot.get("jpms", {}).get("main", {})
        allowed_patches = [*snapshot["compileSourceRoots"], *snapshot["testCompileSourceRoots"], snapshot["outputDirectory"], snapshot["testOutputDirectory"]]
        if unrepresented_patches(profile, allowed_patches, directory):
            raise MavenProbeError("MAVEN_COMPILER_ARGUMENT_UNSUPPORTED", "External --patch-module inputs are not mapped to the JDT project.")
        minimum_heap, maximum_heap = maven._structured_compiler_heap(configurations)
        mixed_target = snapshot.get("compilerHighestTarget")
        target_home, main_release = _compile_platform(main_jdk, compiler, mixed_target)
        classpath = []
        for raw in snapshot["compileClasspathElements"]:
            path = str(Path(raw))
            if path == str(Path(snapshot["outputDirectory"])):
                continue
            if path in local_outputs or maven._jdt_dependency_facts(Path(path))[0]:
                classpath.append(path)
        processing = snapshot["annotationProcessing"]
        paths = processor_path(processing, local_outputs=local_outputs, compiler_major=main_jdk.major_version)
        factories, lombok = jdt_processor_paths(processing, paths, local_outputs=local_outputs)
        replacements = tuple(Path(p) for p in snapshot.get("preparedSourceFiles", {}))
        def source_root(path):
            # The first source file can appear after a compile-only request.
            # Keep Maven's declared directories, but not APT sourcepath archives.
            root = Path(path)
            return (root.is_dir() or any(p.is_relative_to(root) for p in replacements)
                    or (tests and not root.exists() and root.suffix.lower() not in {".jar", ".zip"}))
        modules.append(
            {
                "module_root": str(directory),
                **module_configuration(main_jpms, profile, basedir=directory),
                "source_roots": [
                    path
                    for path in snapshot["compileSourceRoots"]
                    if source_root(path)
                ],
                "test_source_roots": [
                    path
                    for path in snapshot["testCompileSourceRoots"]
                    if source_root(path)
                ]
                if include_tests
                else [],
                "output_directory": str(Path(snapshot["outputDirectory"])),
                "test_output_directory": str(Path(snapshot["testOutputDirectory"])),
                "classpath": classpath,
                "test_classpath": [
                    p
                    for p in snapshot["testClasspathElements"]
                    if p not in classpath
                    and p
                    not in {
                        snapshot["outputDirectory"],
                        snapshot["testOutputDirectory"],
                    }
                    and (p in local_outputs or Path(p).exists())
                ]
                if include_tests
                else [],
                "runtime_classpath": snapshot.get(
                    "runtimeClasspathElements", snapshot["compileClasspathElements"]
                ),
                "resource_roots": snapshot.get("preparedResourceDirectories", snapshot["resourceDirectories"]),
                "test_resource_roots": snapshot.get("preparedTestResourceDirectories", snapshot.get("testResourceDirectories", [])),
                "source_level": compiler["source_level"],
                "target_level": mixed_target or compiler["target_level"],
                "release_level": main_release,
                # Native javac also uses registered non-directory roots (e.g.
                # source archives) for SOURCE_PATH. Keep that order separately
                # from the directories whose Java files JDT mirrors.
                "processor_source_roots": list(snapshot["compileSourceRoots"]),
                # Maven prepares resources in CLASS_OUTPUT. Use the filtered
                # per-scope copy, not unfiltered sources or old javac classes.
                "processor_output_roots": snapshot.get("preparedResourceDirectories", []) if factories else [],
                "generated_source_directory": snapshot.get("generatedSourceOutputDirectory"),
                "skipped_compiler_checks": sorted(set(profile.skipped_checks).union(snapshot.get("compilerWarningPolicies", ()))),
                "source_encoding": maven._source_encoding(main_scope),
                "worker_min_heap_mb": max(profile.worker_min_heap_mb, minimum_heap),
                "worker_max_heap_mb": max(profile.worker_max_heap_mb, maximum_heap),
                "target_java_home": str(target_home),
                "compiler_java_home": str(main_jdk.home) if not custom else None,
                "compiler_jdk_source": snapshot.get("compilerJdkSource"),
                "compiler_jdk_major": main_jdk.compiler_major_version if not custom else None,
                "declared_release": compiler["release_level"],
                "method_parameters": compiler_parameters(main_scope),
                "processor_entries": [str(path) for path in factories],
                "lombok_entries": [str(path) for path in lombok],
                "preparation_inputs": snapshot.get("preparationInputs", []),
                "prepared_source_files": snapshot.get("preparedSourceFiles", {}),
                "preparation_named_outputs": list(dict.fromkeys((*snapshot.get("preparationNamedOutputs", []),
                                                                  *snapshot.get("artifactProducts", [])))),
                "preparation_roots": snapshot.get("preparationRoots", []),
                "preparation_resource_sets": snapshot.get("preparationResourceSets", []),
                "preparation_executions": snapshot.get("preparationExecutions", []),
                "post_test_executions": snapshot.get("postTestExecutions", []),
                "post_test_inputs": snapshot.get("postTestInputs", []),
                "post_test_products": snapshot.get("postTestProducts", []),
                "post_test_kinds": snapshot.get("postTestKinds", []),
                "post_test_outputs": snapshot.get("postTestOutputs", []),
                "build_directory": snapshot.get("buildDirectory"),
                "produced_artifact": snapshot.get("producedArtifact"),
                "shared_artifact": snapshot.get("sharedArtifact", False),
                "prepared_test_output": snapshot.get("preparedTestOutput"),
                "prepared_test_roots": snapshot["testCompileSourceRoots"] if snapshot.get("preparedTestOutput") else (),
                "prepared_test_module": snapshot.get("preparedTestModule"),
                "prepared_test_jar": snapshot.get("preparedTestJar"),
                "test_jar_source": snapshot.get("testJarSource"),
                "artifact_inputs": snapshot.get("artifactInputs", []),
                "artifact_products": snapshot.get("artifactProducts", []),
                "skipped_build_steps": snapshot.get("skippedPreparationExecutions", []),
                **processor_settings(processing),
            }
        )
        if (custom or snapshot.get("nativeArtifactCompile") or any(str(path) in local_outputs for path in factories)
                or snapshot.get("compilerNativeSourcePasses") or _requires_native_compiler(
                    compiler, profile, configurations, target_home, main_jpms, release_level=main_release)
                or any(p.is_relative_to(r) for p in replacements for r in snapshot["compileSourceRoots"])):
            modules[-1]["native_main_compile"] = True
            modules[-1]["target_level"] = mixed_target or compiler["target_level"]
        main_patterns = compiler_source_patterns(main_scope)
        if main_patterns:
            modules[-1]["source_patterns"] = main_patterns
        if include_tests:
            scoped = probe_compiler_scope(root, snapshot, test=True)
            test_patterns = compiler_source_patterns(scoped, test=True)
            if test_patterns:
                modules[-1]["test_source_patterns"] = test_patterns
            test_model, test_jdk, custom_test = compiler_environment(maven, scoped, snapshot, build_jdk, test=True)
            test_configs = maven._compiler_configurations(maven._find_build_plugin(scoped, "maven-compiler-plugin"))
            test_profile = maven._compiler_argument_profile(test_configs)
            test_profile, views = _reactor_test_profile(test_profile, snapshot, snapshots)
            test_home, test_release = _compile_platform(test_jdk, test_model, snapshot.get("testCompilerHighestTarget"))
            test_jpms = snapshot.get("jpms", {}).get("test", {})
            if (custom_test or snapshot.get("testCompilerNativeSourcePasses") or _requires_native_compiler(
                    test_model, test_profile, test_configs, test_home, test_jpms, release_level=test_release)
                    or any(p.is_relative_to(r) for p in replacements for r in snapshot["testCompileSourceRoots"])):
                modules[-1]["native_test_compile"] = True
            if unrepresented_patches(test_profile, allowed_patches, directory):
                raise MavenProbeError("MAVEN_COMPILER_ARGUMENT_UNSUPPORTED", "External test --patch-module inputs are not mapped to the JDT project.")
            processing = snapshot["testAnnotationProcessing"]
            paths = processor_path(processing, local_outputs=local_outputs, compiler_major=test_jdk.major_version)
            factories, lombok = jdt_processor_paths(processing, paths, local_outputs=local_outputs)
            if any(str(path) in local_outputs for path in factories):
                modules[-1]["native_test_compile"] = True
            modules[-1]["test_compiler"] = {
                **module_configuration(test_jpms, test_profile, basedir=directory),
                "skipped_compiler_checks": sorted(set(test_profile.skipped_checks).union(snapshot.get("testCompilerWarningPolicies", ()))),
                "source_level": test_model["source_level"],
                "target_level": snapshot.get("testCompilerHighestTarget") or test_model["target_level"],
                "release_level": test_release,
                "processor_source_roots": list(snapshot["testCompileSourceRoots"]),
                "processor_output_roots": snapshot.get("preparedTestResourceDirectories", []) if factories else [],
                "generated_source_directory": snapshot.get("generatedTestSourceOutputDirectory"),
                "source_encoding": maven._source_encoding(scoped),
                "target_java_home": str(test_home),
                "compiler_java_home": str(test_jdk.home) if not custom_test else None,
                "compiler_jdk_source": snapshot.get("testCompilerJdkSource"),
                "compiler_jdk_major": test_jdk.compiler_major_version if not custom_test else None,
                "declared_release": test_model["release_level"],
                "method_parameters": compiler_parameters(scoped),
                "processor_entries": [str(path) for path in factories],
                "lombok_entries": [str(path) for path in lombok],
                **processor_settings(processing),
                "classpath": [
                    p
                    for p in snapshot["testClasspathElements"]
                    if p != snapshot["testOutputDirectory"]
                    and (p in local_outputs or Path(p).exists())
                ],
            }
            if views:
                settings = modules[-1]["test_compiler"]
                for field in ("classpath", "module_path"):
                    settings[field] = [mapped for p in settings[field] if (mapped := views.get(p, p))]
    bind_plugin_inputs(output, modules, target)
    return _consume_prepared_artifacts(modules, target)


def _consume_prepared_artifacts(modules, target):
    """Keep packaged upstreams as binary inputs, not additional JDT projects."""
    consumers = [m for m in modules if not m["shared_artifact"]]
    if len(consumers) == len(modules):
        return tuple(modules)
    selected = next(m for m in consumers if Path(m["module_root"]) == target)
    for producer in modules:
        if not producer["shared_artifact"]:
            continue
        for field in ("preparation_roots", "preparation_resource_sets", "skipped_build_steps"):
            selected[field].extend(producer[field])
        jar = producer["produced_artifact"]
        selected.setdefault("prepared_artifacts", {})[producer["module_root"]] = jar
        selected["preparation_inputs"].extend([
            *producer["preparation_inputs"], *producer["artifact_inputs"], jar,
        ])
        selected["preparation_named_outputs"].extend([*producer["preparation_named_outputs"], jar])
        selected["preparation_resource_sets"].extend(
            {"directory": root, "includes": ["**/*.java"]}
            for root in producer["processor_source_roots"]
        )
        if tests := producer.get("prepared_test_output"):
            prepared = {"testClasses": tests, "testClassesSource": producer["test_output_directory"]}
            selected.setdefault("prepared_test_outputs", {})[producer["module_root"]] = prepared
            if archive := producer.get("prepared_test_jar"):
                prepared.update(testJar=archive, testJarSource=producer["test_jar_source"])
                selected["preparation_inputs"].append(archive)
                if producer["prepared_test_module"]:
                    selected["preparation_roots"].append(str(Path(archive).with_name("jar-module")))
            selected["preparation_roots"].append(tests)
            if view := producer.get("prepared_test_module"):
                selected["preparation_roots"].append(view)
            selected["preparation_resource_sets"].extend(
                {"directory": root, "includes": ["**/*.java"]}
                for root in producer["prepared_test_roots"]
            )
    return tuple(consumers)


def combine_effective_poms(output: Path, destination: Path) -> None:
    projects = ET.Element("projects")
    for path in sorted(output.glob("*.pom.xml")):
        projects.append(ET.parse(path).getroot())
    ET.ElementTree(projects).write(destination, encoding="utf-8", xml_declaration=True)
