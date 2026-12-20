from pathlib import Path

import pytest

from jolink_runtime.launch.gradle_module_world import _native_reason
from jolink_runtime.launch.gradle_upstreams import native_partition
from jolink_runtime.launch.gradle_test_build_world import _retain_runner_files


def component(name, *dependencies, native=False):
    output = name + "/bin"
    task = dict(classpath=[x + "/bin" for x in dependencies], destinationDirectory=output,
                sourceFiles=[name + "/src/Example.java"], compilerArgsPrivate=[], targetCompatibility="11",
                compilerJavaHome="/jdk", customCompileActions=native)
    return dict(projectDirectory=name, main=dict(javaSourceDirectories=[name + "/src"],
                classesDirectories=[output]), compileJava=task)


def test_only_the_prerequisite_closure_follows_a_transformed_producer():
    graph = dict(projectDirectory="app", modules=[
        component("app", "adapter", "other"), component("other"),
        component("adapter", "entity"), component("entity", "api", native=True), component("api")])
    assert native_partition(graph) == {"api", "entity"}
    graph["modules"][-1]["compileJava"]["classpath"] = ["app/bin"]
    assert not native_partition(graph)  # Can't cut a dependency back to the consumer.
    graph["modules"][-1]["compileJava"]["classpath"] = []
    graph["modules"][0]["compileJava"]["customCompileActions"] = True
    assert not native_partition(graph)


def test_processor_archive_needs_its_producers_but_not_other_classpath_projects():
    processor = component("tool", "support")
    app = component("app", "library")
    graph = dict(projectDirectory="app", modules=[app, component("support"), processor, component("library")],
                 projectArtifacts={"tool/build/libs/tool.jar": {"projectDirectory": "tool", "kind": "jar"}})
    assert not native_partition(graph)
    app["compileJava"]["annotationProcessorPath"] = ["tool/build/libs/tool.jar", "vendor.jar"]
    assert native_partition(graph) == {"tool", "support"}
    processor["compileJava"]["classpath"].append("app/bin")
    assert not native_partition(graph)  # Not an independent upstream.


def test_ordinary_and_compiled_generators_are_independent_of_traversal_order():
    early, late = component("early"), component("late", "early")
    early["compileJava"].update(generatedSourceDependencies=True, sourcePreparation={"extraInputTrees": []},
                                extraGeneratedPaths=["early/src/generated"])
    step = dict(compilers={":compileJava": "early/bin"})
    late["compileJava"].update(generationStage=step)
    scopes = [(p["main"], p["compileJava"]) for p in (early, late)]
    for pair in (scopes, scopes[::-1]):
        assert _native_reason({}, pair, {}) is None
    step["compilers"][":external"] = "unknown"
    assert _native_reason({}, scopes, {}) == "EXTERNAL_GENERATOR_COMPILER"


@pytest.mark.parametrize("relative", [False, True])
def test_gradle_runtime_inputs_survive_clean_and_keep_options(tmp_path, monkeypatch, relative):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "local"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    build = tmp_path / "custom build"
    build.mkdir()
    jar = build / "coverage agent.jar"
    argfile = build / "flags"
    jar.write_bytes(b"original")
    argfile.write_text("-ea")
    external = tmp_path / "elsewhere.jar"
    external.write_bytes(b"outside")
    args = ["-javaagent:" + str(jar.relative_to(tmp_path) if relative else jar) + "=delim=a=b",
            "@" + str(argfile), "-javaagent:" + str(external)]
    pinned = list(_retain_runner_files(args, tmp_path, [build]))
    jar.unlink()
    argfile.unlink()
    assert args == ["-javaagent:" + pinned[0] + "=delim=a=b", "@" + pinned[1], "-javaagent:" + str(external)]
    assert [Path(f).read_bytes() for f in pinned] == [b"original", b"-ea"]
