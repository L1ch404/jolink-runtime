from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from jolink_runtime.launch.fast_test_manager import (
    FastTestManager,
    FastTestManagerError,
)
from jolink_runtime.launch.gradle_runtime_build_world import (
    GradleRuntimeBuildWorldError,
    create_gradle_runtime_build_world,
)
from jolink_runtime.launch.gradle_test_build_world import (
    GradleBuildWorldError,
    create_gradle_test_build_world,
    javac_executable,
)


def _model(tmp_path: Path) -> tuple[Path, dict]:
    project = tmp_path / "project"
    main_source = project / "src/main/java/example/App.java"
    test_source = project / "src/test/java/example/AppTest.java"
    main_source.parent.mkdir(parents=True)
    test_source.parent.mkdir(parents=True)
    main_source.write_text("package example; class App {}\n", encoding="utf-8")
    test_source.write_text(
        "package example; class AppTest {}\n", encoding="utf-8"
    )
    main_output = project / "build/classes/java/main"
    test_output = project / "build/classes/java/test"
    dependency = project / "deps/main"
    test_dependency = project / "deps/test"
    runtime_dependency = project / "deps/runtime"
    generated_main = project / "build/generated/sources/main"
    generated_test = project / "build/generated/sources/test"
    java_home = project / "jdk"
    for path in (
        main_output,
        test_output,
        dependency,
        test_dependency,
        runtime_dependency,
        generated_main,
        generated_test,
        java_home / "bin",
    ):
        path.mkdir(parents=True)
    for name in ("java", "javac", "java.exe", "javac.exe"):
        (java_home / "bin" / name).write_bytes(b"")
    (java_home / "release").write_text('JAVA_VERSION="11.0.27"\n', encoding="utf-8")
    (java_home / "lib").mkdir()
    (java_home / "lib/jrt-fs.jar").write_bytes(b"fixture system image")

    def source_set(name: str, output: Path) -> dict:
        return {
            "name": name,
            "javaSourceDirectories": [
                str(project / f"src/{name}/java")
            ],
            "javaIncludes": [],
            "javaExcludes": [],
            "resourceDirectories": [
                str(project / f"src/{name}/resources")
            ],
            "resourceIncludes": [],
            "resourceExcludes": [],
            "classesDirectories": [str(output)],
            "resourcesDirectory": str(project / f"build/resources/{name}"),
        }

    def compile_task(
        source: Path,
        output: Path,
        classpath: list[Path],
        generated: Path,
    ) -> dict:
        return {
            "sourceCompatibility": "11",
            "targetCompatibility": "11",
            "sourceFiles": [str(source)],
            "classpath": [str(path) for path in classpath],
            "destinationDirectory": str(output),
            "encoding": "UTF-8",
            "debug": True,
            "fork": False,
            "incremental": True,
            "compilerArgumentProvidersUnmodeled": False,
            "compilerArgsPrivate": [],
            "annotationProcessorPath": [],
            "generatedSourceOutputDirectory": str(generated),
            "release": None,
            "compilerJavaHome": str(java_home),
        }

    model = {
        "gradleVersion": "8.10",
        "main": source_set("main", main_output),
        "test": source_set("test", test_output),
        "compileJava": compile_task(
            main_source, main_output, [dependency], generated_main
        ),
        "compileTestJava": compile_task(
            test_source,
            test_output,
            [main_output, dependency, test_dependency],
            generated_test,
        ),
        "testRuntime": {
            "framework": "junit_platform",
            "testClassesDirectories": [str(test_output)],
            "classpath": [
                str(test_output),
                str(main_output),
                str(dependency),
                str(test_dependency),
                str(runtime_dependency),
            ],
            "workingDirectory": str(project),
            "enableAssertions": True,
            "debug": False,
            "failFast": False,
            "dryRun": False,
            "scanForTestClasses": True,
            "javaExecutable": str(java_home / "bin/java"),
            "minHeapSize": None,
            "maxHeapSize": None,
            "jvmArgsPrivate": [],
            "jvmArgumentProvidersUnmodeled": False,
            "systemPropertiesPrivate": {},
            "environmentOverridesPrivate": {},
            "bootstrapClasspath": [],
            "maxParallelForks": 1,
            "forkEvery": 0,
            "includePatterns": [],
            "excludePatterns": [],
            "includeEngines": [],
            "excludeEngines": [],
            "includeTags": [],
            "excludeTags": [],
        },
    }
    return project, model


def _convert(tmp_path: Path, model: dict):
    project = tmp_path / "project"
    return create_gradle_test_build_world(
        model=model,
        project_root=project,
        configuration_inputs=(project / "build.gradle",),
        runner_environment={"JAVA_HOME": str(project / "jdk")},
        configuration_environment_names=("GRADLE_USER_HOME",),
    )


def test_system_properties_match_gradle_bare_defines():
    from jolink_runtime.launch.gradle_test_build_world import _runtime_options

    args, _ = _runtime_options(dict(enableAssertions=True, jvmArgsPrivate=[], minHeapSize=None,
        maxHeapSize=None, environmentOverridesPrivate={},
        systemPropertiesPrivate={"unset": None, "empty": "", "count": "0", "bool": "false", "literal": "None"}))
    assert args == ("-ea", "-Dunset", "-Dempty", "-Dcount=0", "-Dbool=false", "-Dliteral=None")


def test_product_gradle_authority_preserves_test_runtime(tmp_path: Path) -> None:
    project, model = _model(tmp_path)
    working = project / "test-work"
    working.mkdir()
    model["testRuntime"]["workingDirectory"] = str(working)

    world = _convert(tmp_path, model)

    assert world.test_framework == "junit5"
    assert world.test_working_directory == working.resolve()
    assert world.test_classes_directories == (world.test_output,)
    assert world.runner_environment == {}  # Build-JDK defaults are applied at Runner startup.
    assert world.test_runtime_classpath[-1].name == "runtime"
    assert world.configuration_inputs == (
        (project / "build.gradle").resolve(strict=False),
    )
    assert world.configuration_environment_names == ("GRADLE_USER_HOME",)
    assert world.generated_source_directory == Path(model["compileJava"]["generatedSourceOutputDirectory"])


@pytest.mark.parametrize("scope", ["test", "runtime"])
def test_auxiliary_source_set_keeps_its_compiler_and_artifact_owner(tmp_path, scope):
    from jolink_runtime.launch.gradle_backend import remember_choice
    from jolink_runtime.launch.gradle_module_world import module_world

    root, model = _model(tmp_path)
    output = str(root / "build/classes/java/messages")
    jar = str(root / "build/libs/messages.jar")
    resources = root / "build/resources/messages"
    resources.mkdir(parents=True)
    compile_messages = dict(model["compileJava"], destinationDirectory=output,
                            compilerArgsPrivate=["-parameters"], sourceExcludes=["**/Ignore.java"])
    messages = dict(model["main"], name="messages", classesTask=":messagesClasses",
                    classesDirectories=[output], archive=jar, archiveTask=":messagesJar",
                    plainArchive=True, javaSourceDirectories=[str(root / "src/messages/java")],
                    languageRoots=[str(root / "src/messages/java")], resourceDirectories=[],
                    resourcesDirectory=str(resources), preparedResourceDirectories=[str(resources)],
                    compileTask=compile_messages)
    main = dict(model["main"], classesTask=":classes", languageRoots=model["main"]["javaSourceDirectories"],
                runtimeClasspath=[jar])
    module = dict(projectDirectory=str(root), main=main, compileJava=model["compileJava"],
                  selectedVariants={"messages": messages})
    if scope == "test":
        module.update(test=dict(model["test"], classesTask=":testClasses",
                                languageRoots=model["test"]["javaSourceDirectories"]),
                      compileTestJava=model["compileTestJava"])
        model["testRuntime"]["classpath"] = [jar]
    module["compileTestJava" if scope == "test" else "compileJava"]["classpath"] = [jar]
    model.update(projectDirectory=str(root), rootDirectory=str(root), exportScope=scope, modules=[module],
                 main=main, projectArtifacts={jar: dict(projectDirectory=str(root), sourceSet="messages", kind="jar")})

    modules, target, runtime = module_world(model)
    assert runtime == (Path(output), resources)
    assert (target["test_compiler"] if scope == "test" else target)["classpath"] == [output]
    auxiliary = next(m for m in modules if m.get("source_set") == "messages")
    assert auxiliary["artifact_aliases"] == [jar] and not target["artifact_aliases"]
    assert auxiliary["method_parameters"] and not target["method_parameters"]
    assert auxiliary["source_patterns"]["excludes"] == ["**/Ignore.java"]
    assert "test_output_directory" not in auxiliary
    previous = {"key": remember_choice(model, "jdk", None)["selectionKey"], "backend": "jdt"}
    compile_messages["sourceExcludes"] = []
    assert "verifiedBackend" not in remember_choice(model, "jdk", previous)

    # A real archive transformation or compile action must still use Gradle's exact task graph.
    for overrides in ({"plainArchive": False}, {"automaticModule": True}):
        messages.update(plainArchive=True, automaticModule=False)
        messages.update(overrides)
        model["runtimeLaunch"] = {"modulePath": [jar]} if scope == "runtime" else {"modulePath": []}
        model["testRuntime"]["useModulePath"] = scope == "test"
        native_modules, native, runtime = module_world(model)
        assert len(native_modules) == 1 and runtime == (Path(jar),)
        assert ":messagesJar" in native["native_compile"]["tasks"]
    messages["automaticModule"] = False
    compile_messages["customCompileActions"] = True
    assert module_world(model)[1]["native_compiler_reasons"] == ["CUSTOM_COMPILE_ACTION"]
    compile_messages["customCompileActions"] = False
    messages["javaSourceDirectories"] = main["javaSourceDirectories"]
    # Shared root, same source compiled twice: a one-to-one mirror would lose a destination.
    assert module_world(model)[1]["native_compiler_reasons"] == ["SHARED_COMPILATION_UNIT"]
    compile_messages["sourceFiles"] = [str(root / "src/main/java/Other.java")]
    assert "native_compile" not in module_world(model)[1]


def test_gradle_module_compilers_keep_separate_generated_directories(tmp_path):
    from jolink_runtime.launch.gradle_module_world import _compiler_settings

    _, model = _model(tmp_path)
    for name in ("compileJava", "compileTestJava"):
        expected = model[name]["generatedSourceOutputDirectory"]
        settings = _compiler_settings(model[name])
        assert settings["generated_source_directory"] == expected


@pytest.mark.parametrize("build_path", ["", ":renamed", ":outer:renamed"])
def test_composite_compilation_uses_invocation_root_and_qualified_tasks(tmp_path, build_path):
    from jolink_runtime.launch.gradle_module_world import module_world
    project, model = _model(tmp_path)
    module = {"projectDirectory": str(project), "buildPath": build_path}
    for scope, task, lifecycle in (("main", "compileJava", ":lib:classes"),
                                   ("test", "compileTestJava", ":lib:testClasses")):
        module[task] = model[task]
        module[scope] = dict(model[scope], classesTask=lifecycle,
                             languageRoots=model[scope]["javaSourceDirectories"])
    model["main"]["runtimeClasspath"] = model["compileJava"]["classpath"]
    invocation = tmp_path / "aggregate"
    model.update(projectDirectory=str(project), rootDirectory=str(invocation),
                 exportScope="test", modules=[module], compositeCompilation=True)
    if build_path:
        _, target, _ = module_world(model)
        assert "native_compile" not in target  # the target is the only participating build
    module["compileJava"]["customCompileActions"] = True
    _, target, _ = module_world(model)
    native = target["native_compile"]
    assert native["build_root"] == str(invocation)
    assert native["tasks"] == [build_path+":lib:classes", build_path+":lib:testClasses"]


@pytest.mark.parametrize(("scope", "action", "native"), [
    ("runtime", "compileJava", True), ("test", "compileJava", True),
    ("runtime", "compileTestJava", False), ("test", "compileTestJava", True),
])
def test_gradle_compile_action_uses_only_selected_scopes_and_preserves_inputs(tmp_path, scope, action, native):
    from jolink_runtime.launch.gradle_module_world import module_world

    project, model = _model(tmp_path)
    model[action].update(customCompileActions=True, extraInputFiles=[str(project / "mode")])
    model["main"]["runtimeClasspath"] = model["compileJava"]["classpath"]
    module = {"projectDirectory": str(project)}
    scopes = [("main", "compileJava", ":classes")]
    if scope == "test":
        scopes.append(("test", "compileTestJava", ":testClasses"))
    for name, task, lifecycle in scopes:
        module[task] = model[task]
        module[name] = dict(model[name], classesTask=lifecycle, languageRoots=model[name]["javaSourceDirectories"])
    model.update(projectDirectory=str(project), rootDirectory=str(project), exportScope=scope, modules=[module])
    _, target, _ = module_world(model)
    assert ("native_compile" in target) == native
    if native:
        assert target["native_compile"]["extraInputFiles"] == [str(project / "mode")]
        assert target["native_compile"]["tasks"] == [t for _, _, t in scopes]


@pytest.mark.parametrize("scope", ["runtime", "test"])
def test_gradle_argument_inputs_refresh_only_selected_scopes(tmp_path, scope):
    from jolink_runtime.launch.gradle_module_world import module_world

    project, model = _model(tmp_path)
    model["main"]["runtimeClasspath"] = model["compileJava"]["classpath"]
    module = {"projectDirectory": str(project)}
    inputs = set()
    for name, task in (("main", "compileJava"), ("test", "compileTestJava")):
        if scope == "runtime" and name == "test":
            continue
        path = str(project / name / "parameter mode")
        inputs.add(path)
        module[name] = dict(model[name], classesTask=f":{name}Classes", languageRoots=model[name]["javaSourceDirectories"])
        module[task] = dict(model[task], compilerArgsPrivate=["-parameters"],
                            compilerArgumentInputs={"extraInputFiles": [path], "extraInputTrees": [
                                {"directory": str(project / name), "includes": ["**/*.args"]}]})
    model.update(projectDirectory=str(project), rootDirectory=str(project), exportScope=scope, modules=[module])
    _, target, _ = module_world(model)
    assert "native_compile" not in target and target["method_parameters"]
    assert set(target["preparation_inputs"]) == inputs
    assert {tree["directory"] for tree in target["preparation_resource_sets"]} == {str(Path(p).parent) for p in inputs}
    # Provider values produced by another task must not be pinned prematurely.
    module["compileJava"]["fileBackedCompilerArguments"] = True
    assert module_world(model)[1]["native_compiler_reasons"] == ["DYNAMIC_COMPILER_INPUT"]


def test_processor_temporary_outputs_are_distinct_from_file_inputs(tmp_path):
    from jolink_runtime.launch.gradle_module_world import _compiler_settings

    root, model = _model(tmp_path)
    state, source = str(root / "taskTmp" / "cache.txt"), str(root / "data.txt")
    task = dict(model["compileJava"], compilerArgsPrivate=[f"-Astate={state}", f"-Ainput={source}"],
                processorTemporaryOutputs={state: "cache.txt"})
    options = _compiler_settings(task)
    assert options["processor_options"] == {"state": state, "input": source}
    assert options["processor_cache_files"] == {"state": "cache.txt"}


@pytest.mark.parametrize("scope", ["runtime", "test"])
@pytest.mark.parametrize("backend", ["jdt", "gradle_native"])
def test_preparation_tracks_source_resources_not_native_copies(tmp_path, scope, backend):
    from jolink_runtime.launch.gradle_module_world import module_world

    project, model = _model(tmp_path)
    module = {"projectDirectory": str(project)}
    sources, outputs = set(), set()
    for name, task in (("main", "compileJava"), ("test", "compileTestJava")):
        if name == "test" and scope == "runtime":
            continue
        # A generator may also report the Copy destination and its descendants.
        output = project / "out" / name
        source = output.with_name(name + "-inputs")
        sources.add(str(source))
        outputs.add(str(output))
        module[name] = dict(model[name], classesTask=f":{name}Classes",
                            languageRoots=model[name]["javaSourceDirectories"],
                            resourceDirectories=[str(source)], preparedResourceDirectories=[str(output)],
                            resourcePreparationInputs=[str(source), str(output)])
        # A Copy task may share a language compiler's classes directory.
        classes = Path(model[task]["destinationDirectory"])
        other = classes.with_name(name + "-other")
        module[name]["classesDirectories"].append(str(other))
        outputs.update((str(classes), str(other)))
        module[task] = dict(model[task], sourcePreparation={
            "extraInputFiles": [str(output), str(output / "value.txt"), str(classes), str(other)],
            "extraInputTrees": [{"directory": str(source)}, {"directory": str(output / "subdir")},
                                {"directory": str(classes / "subdir")}, {"directory": str(other / "subdir")}],
        })
    model["main"]["runtimeClasspath"] = model["compileJava"]["classpath"]
    model.update(projectDirectory=str(project), rootDirectory=str(project), exportScope=scope,
                 modules=[module], verifiedBackend=backend)
    _, target, _ = module_world(model)
    inputs = set(target["preparation_inputs"])
    trees = {tree["directory"] for tree in target["preparation_resource_sets"]}
    if backend == "gradle_native":
        assert inputs == trees == sources == set(target["native_compile"]["resource_inputs"])
        assert outputs <= set(target["native_compile"]["outputs"])
    else:
        assert sources | outputs <= inputs
        assert trees == sources | {str(Path(p) / "subdir") for p in outputs}


@pytest.mark.parametrize(("args", "lombok", "native"), [
    (["-parameters", "-Afoo=bar", "-Xmaxwarns", "5"], False, False),
    (["-Xplugin:ErrorProne -XepDisableAllChecks"], False, False),
    (["-Xplugin:ErrorProne -XepPatchChecks:Foo"], False, True),
    (["-parameters"], True, False),
    (["-proc:none"], True, False),
    (["-Werror"], False, False),
    (["-Werror", "-Xplugin:Unknown"], False, True),
])
def test_gradle_setup_actions_preserve_independent_compiler_requirements(tmp_path, args, lombok, native):
    from jolink_runtime.launch.gradle_module_world import module_world

    root, model = _model(tmp_path)
    processor = root / "processor"
    (processor / "lombok" if lombok else processor).mkdir(parents=True)
    model["compileJava"].update(compilerSetupActions=True, compilerArgsPrivate=args,
                                annotationProcessorPath=[str(processor)])
    main = dict(model["main"], classesTask=":classes", languageRoots=model["main"]["javaSourceDirectories"],
                runtimeClasspath=model["compileJava"]["classpath"])
    model.update(projectDirectory=str(root), rootDirectory=str(root), exportScope="runtime", main=main,
                 modules=[dict(projectDirectory=str(root), main=main, compileJava=model["compileJava"])])
    _, target, _ = module_world(model)
    assert ("native_compile" in target) == native
    if "-Werror" in args:
        assert target.get("skipped_compiler_checks", []) == ([] if native else ["-Werror"])
    if not native and "-Afoo=bar" in args:
        assert target["processor_options"] == {"foo": "bar"}
        assert target["method_parameters"]


@pytest.mark.parametrize("paths", [None, [], ["second-root", "first-root"]])
def test_gradle_source_path_preserves_unset_empty_and_order(tmp_path, paths):
    from jolink_runtime.launch.gradle_module_world import _compiler_settings

    project, model = _model(tmp_path)
    actual = None if paths is None else [str(project / path) for path in paths]
    model["compileJava"]["sourcePath"] = actual
    model["compileTestJava"]["sourcePath"] = []
    expected = None if actual is None else tuple(Path(p) for p in actual)
    assert _compiler_settings(model["compileJava"])["processor_source_roots"] == actual
    assert _compiler_settings(model["compileTestJava"])["processor_source_roots"] == []
    assert _convert(tmp_path, model).processor_source_roots == expected
    assert _runtime_world(tmp_path, model).jdt_plan.processor_source_roots == expected


def test_gradle_runtime_configuration_keeps_removals_and_allows_new_working_directory(tmp_path):
    project, model = _model(tmp_path)
    runtime = model["testRuntime"]
    runtime["workingDirectory"] = str(project / "not-yet-created")
    runtime["enableAssertions"] = False
    runtime["environmentOverridesPrivate"] = {"REMOVE": None, "EMPTY": "", "VALUE": "literal"}
    world = _convert(tmp_path, model)
    assert world.test_working_directory == project / "not-yet-created"
    assert not world.test_working_directory.exists()
    assert world.runner_environment == runtime["environmentOverridesPrivate"]
    assert "REMOVE" not in world.configuration_environment_names
    assert {"VALUE", "EMPTY"} <= set(world.configuration_environment_names)
    assert world.test_jvm_arguments == ("-da",)


@pytest.mark.parametrize(
    ("code", "mutation"),
    (
        (
            "GRADLE_COMPILE_SOURCE_SET_UNMODELED",
            lambda model, root: model["compileJava"].__setitem__(
                "sourceFiles", []
            ),
        ),
        (
            "GRADLE_COMPILE_ENCODING_UNMODELED",
            lambda model, root: model["compileJava"].__setitem__(
                "encoding", None
            ),
        ),
        (
            "GRADLE_TEST_CLASSES_UNMODELED",
            lambda model, root: model["testRuntime"][
                "testClassesDirectories"
            ].append(str(root / "extra")),
        ),
        (
            "GRADLE_TEST_CONFIGURATION_UNMODELED",
            lambda model, root: model["testRuntime"].__setitem__(
                "debug", True
            ),
        ),
        (
            "GRADLE_TEST_FRAMEWORK_UNSUPPORTED",
            lambda model, root: model["testRuntime"].__setitem__(
                "framework", "junit"
            ),
        ),
        (
            "GRADLE_COMPILE_CONFIGURATION_UNMODELED",
            lambda model, root: model["compileJava"].__setitem__(
                "release", 11
            ),
        ),
        (
            "GRADLE_SOURCE_LAYOUT_UNSUPPORTED",
            lambda model, root: model["main"][
                "javaSourceDirectories"
            ].append(str(root / "src/custom/java")),
        ),
    ),
)
def test_product_gradle_authority_rejects_unmodeled_semantics(
    tmp_path: Path, code: str, mutation
) -> None:
    project, model = _model(tmp_path)
    mutation(model, project)

    with pytest.raises(GradleBuildWorldError) as captured:
        _convert(tmp_path, model)

    assert captured.value.error_code == code


def test_product_gradle_authority_rejects_jpms(tmp_path: Path) -> None:
    project, model = _model(tmp_path)
    module_info = project / "src/main/java/module-info.java"
    module_info.write_text("module example {}\n", encoding="utf-8")
    model["compileJava"]["sourceFiles"].append(str(module_info))

    with pytest.raises(GradleBuildWorldError) as captured:
        _convert(tmp_path, model)

    assert captured.value.error_code == "GRADLE_JPMS_UNSUPPORTED"


def test_product_gradle_authority_rejects_generated_sources(
    tmp_path: Path,
) -> None:
    _project, model = _model(tmp_path)
    generated = Path(
        model["compileJava"]["generatedSourceOutputDirectory"]
    ) / "example/Generated.java"
    generated.parent.mkdir(parents=True)
    generated.write_text("package example; class Generated {}\n", encoding="utf-8")

    with pytest.raises(GradleBuildWorldError) as captured:
        _convert(tmp_path, model)

    assert (
        captured.value.error_code
        == "GRADLE_SOURCE_GENERATING_PROCESSOR_UNSUPPORTED"
    )


def test_gradle_javac_uses_windows_executable(tmp_path: Path) -> None:
    home = tmp_path / "jdk"
    (home / "bin").mkdir(parents=True)
    expected = home / "bin/javac.exe"
    expected.write_bytes(b"")

    assert javac_executable(home, windows=True) == expected.resolve()


def test_build_system_provider_dispatch_rejects_ambiguous_project(
    tmp_path: Path,
) -> None:
    (tmp_path / "pom.xml").write_text("<project/>\n", encoding="utf-8")
    (tmp_path / "build.gradle").write_text("plugins {}\n", encoding="utf-8")
    (tmp_path / "gradlew").write_bytes(b"")
    manager = FastTestManager()
    attempt = type("Attempt", (), {"project_path": tmp_path})()
    try:
        with pytest.raises(FastTestManagerError) as captured:
            manager._bootstrap(attempt)
        assert captured.value.error_code == "BUILD_SYSTEM_AMBIGUOUS"
    finally:
        manager.close()


@pytest.mark.parametrize("authority", ["maven", "gradle"])
def test_build_system_provider_dispatch_accepts_explicit_authority(
    tmp_path: Path,
    authority: str,
) -> None:
    (tmp_path / "pom.xml").write_text("<project/>\n", encoding="utf-8")
    (tmp_path / "build.gradle").write_text("plugins {}\n", encoding="utf-8")
    (tmp_path / "gradlew").write_bytes(b"")
    manager = FastTestManager()
    attempt = type(
        "Attempt",
        (),
        {"project_path": tmp_path, "build_system": authority},
    )()
    try:
        provider = manager._select_bootstrap(attempt)
        assert provider.kind == authority
    finally:
        manager.close()


def test_build_system_provider_dispatch_rejects_missing_explicit_authority(
    tmp_path: Path,
) -> None:
    (tmp_path / "pom.xml").write_text("<project/>\n", encoding="utf-8")
    manager = FastTestManager()
    attempt = type(
        "Attempt",
        (),
        {"project_path": tmp_path, "build_system": "gradle"},
    )()
    try:
        with pytest.raises(FastTestManagerError) as captured:
            manager._select_bootstrap(attempt)
        assert captured.value.error_code == "BUILD_SYSTEM_NOT_FOUND"
        assert captured.value.context == {
            "build_system": "gradle",
            "detected_build_systems": ["maven"],
        }
    finally:
        manager.close()


def _prepare_runtime_model(tmp_path: Path, model: dict) -> dict:
    project = tmp_path / "project"
    model["exportScope"] = "runtime"
    main_output = model["compileJava"]["destinationDirectory"]
    model["main"]["runtimeClasspath"] = [
        main_output,
        *(
            [model["main"]["resourcesDirectory"]]
            if Path(model["main"]["resourcesDirectory"]).is_dir()
            else []
        ),
        *model["compileJava"]["classpath"],
        str(project / "deps/runtime"),
    ]
    model["runtimeExecution"] = {
        "compileJavaTaskPath": ":compileJava",
        "processResourcesTaskPath": ":processResources",
        "classesTaskPath": ":classes",
        "exportTaskPath": ":jolinkExportBuildWorld_fixture",
        "executedTaskPaths": [":jolinkExportBuildWorld_fixture"],
        "classOutputOverlappingTaskPaths": [":compileJava"],
        "compileJavaActionCount": 1,
        "processResourcesActionCount": 1,
        "classesActionCount": 0,
    }
    model["appliedPluginClassNames"] = [
        "org.gradle.api.plugins.JavaPlugin_Decorated"
    ]
    return model


def _runtime_world(tmp_path: Path, model: dict):
    model = _prepare_runtime_model(tmp_path, model)
    project = tmp_path / "project"
    return create_gradle_runtime_build_world(
        model=model,
        project_root=project,
        configuration_inputs=(project / "build.gradle",),
        configuration_environment_names=("GRADLE_USER_HOME",),
    )


def test_product_gradle_runtime_world_creates_reload_authority(
    tmp_path: Path,
) -> None:
    project, model = _model(tmp_path)

    world = _runtime_world(tmp_path, model)

    assert world.project_root == project.resolve()
    assert world.module_output == Path(
        model["compileJava"]["destinationDirectory"]
    ).resolve()
    assert world.runtime_classpath[0] == world.module_output
    assert world.jdt_plan.source_level == 11
    assert world.jdt_plan.target_level == 11
    assert world.jdt_plan.target_java_home == (project / "jdk").resolve()
    assert world.jdt_plan.source_encoding == "UTF-8"
    assert world.jdt_plan.configuration_environment_names == (
        "GRADLE_USER_HOME",
    )


def test_product_gradle_runtime_freshness_covers_resources_and_runtime_only_deps(
    tmp_path: Path,
) -> None:
    project, model = _model(tmp_path)
    world = _runtime_world(tmp_path, model)
    assert world.jdt_plan.is_fresh() is True

    resource = project / "src/main/resources/application.properties"
    resource.parent.mkdir(parents=True)
    resource.write_text("feature=true\n", encoding="utf-8")
    assert world.jdt_plan.is_fresh() is False

    resource.unlink()
    world = _runtime_world(tmp_path, model)
    assert world.jdt_plan.is_fresh() is True
    runtime_class = project / "deps/runtime/example/RuntimeOnly.class"
    runtime_class.parent.mkdir(parents=True)
    runtime_class.write_bytes(b"changed")
    assert world.jdt_plan.is_fresh() is False


def test_product_gradle_runtime_tracks_source_resources_without_formal_build(
    tmp_path: Path,
) -> None:
    project, model = _model(tmp_path)
    source = project / "src/main/resources/application.properties"
    formal = project / "build/resources/main/application.properties"
    source.parent.mkdir(parents=True)
    formal.parent.mkdir(parents=True)
    source.write_text("feature=v1\n", encoding="utf-8")
    formal.write_text("feature=v1\n", encoding="utf-8")

    world = _runtime_world(tmp_path, model)

    assert world.generation_input_roots == (
        world.module_output,
        formal.parent.resolve(),
    )
    assert world.generation_input_manifest == {}
    assert world.formal_resource_roots == ()
    assert world.jdt_plan.is_fresh() is True
    formal.write_text("feature=v2\n", encoding="utf-8")
    assert world.jdt_plan.is_fresh() is True
    source.write_text("feature=v2\n", encoding="utf-8")
    assert world.jdt_plan.is_fresh() is False


def test_product_gradle_runtime_ignores_unbuilt_formal_output_collision(
    tmp_path: Path,
) -> None:
    project, model = _model(tmp_path)
    class_file = project / "build/classes/java/main/example/App.class"
    resource_file = project / "build/resources/main/example/App.class"
    class_file.parent.mkdir(parents=True, exist_ok=True)
    resource_file.parent.mkdir(parents=True, exist_ok=True)
    class_file.write_bytes(b"class")
    resource_file.write_bytes(b"resource")

    world = _runtime_world(tmp_path, model)

    assert world.generation_input_manifest == {}


def test_product_gradle_runtime_rejects_transform_task(
    tmp_path: Path,
) -> None:
    _project, model = _model(tmp_path)
    _prepare_runtime_model(tmp_path, model)
    model["runtimeExecution"]["executedTaskPaths"].append(
        ":enhanceClasses"
    )
    model["runtimeExecution"]["classOutputOverlappingTaskPaths"].append(
        ":enhanceClasses"
    )

    with pytest.raises(GradleRuntimeBuildWorldError) as captured:
        create_gradle_runtime_build_world(
            model=model,
            project_root=tmp_path / "project",
            configuration_inputs=(),
            configuration_environment_names=(),
        )

    assert captured.value.error_code == "GRADLE_BYTECODE_TRANSFORM_UNMODELED"


def test_product_gradle_runtime_rejects_unverified_plugin(
    tmp_path: Path,
) -> None:
    _project, model = _model(tmp_path)
    _prepare_runtime_model(tmp_path, model)
    model["appliedPluginClassNames"].append("example.EnhancingPlugin")

    with pytest.raises(GradleRuntimeBuildWorldError) as captured:
        create_gradle_runtime_build_world(
            model=model,
            project_root=tmp_path / "project",
            configuration_inputs=(),
            configuration_environment_names=(),
        )

    assert captured.value.error_code == "GRADLE_BYTECODE_TRANSFORM_UNMODELED"


def test_product_gradle_runtime_rejects_compile_action_injection(
    tmp_path: Path,
) -> None:
    _project, model = _model(tmp_path)
    _prepare_runtime_model(tmp_path, model)
    model["runtimeExecution"]["compileJavaActionCount"] = 2

    with pytest.raises(GradleRuntimeBuildWorldError) as captured:
        create_gradle_runtime_build_world(
            model=model,
            project_root=tmp_path / "project",
            configuration_inputs=(),
            configuration_environment_names=(),
        )

    assert captured.value.error_code == "GRADLE_BYTECODE_TRANSFORM_UNMODELED"

def test_product_gradle_runtime_world_rejects_wrong_probe_scope(
    tmp_path: Path,
) -> None:
    _project, model = _model(tmp_path)
    model["exportScope"] = "test"
    model["main"]["runtimeClasspath"] = [
        model["compileJava"]["destinationDirectory"]
    ]

    with pytest.raises(GradleRuntimeBuildWorldError) as captured:
        create_gradle_runtime_build_world(
            model=model,
            project_root=tmp_path / "project",
            configuration_inputs=(),
            configuration_environment_names=(),
        )

    assert captured.value.error_code == "GRADLE_RUNTIME_PROBE_SCOPE_MISMATCH"


def test_product_gradle_runtime_world_rejects_non_lombok_processor(
    tmp_path: Path,
) -> None:
    project, model = _model(tmp_path)
    processor = project / "deps/processor.jar"
    with zipfile.ZipFile(processor, "w") as archive:
        archive.writestr(
            "META-INF/services/javax.annotation.processing.Processor",
            "example.Processor\n",
        )
    model["compileJava"]["annotationProcessorPath"] = [str(processor)]

    with pytest.raises(GradleRuntimeBuildWorldError) as captured:
        _runtime_world(tmp_path, model)

    assert captured.value.error_code == "GRADLE_RUNTIME_PROCESSOR_UNMODELED"
