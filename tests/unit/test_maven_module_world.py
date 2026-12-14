import json
from pathlib import Path
from types import SimpleNamespace

from jolink_runtime.launch.compiler_profile import CompilerArgumentProfile
from jolink_runtime.launch.maven_module_world import _reactor_test_profile, load_module_worlds


def test_reactor_patch_must_match_the_producer_module_and_test_classpath(tmp_path):
    output = tmp_path / "lib/target/test-classes"
    upstream = dict(testSourcesRequired=True, testOutputDirectory=str(output),
                    jpms={"test": {"patchModule": "example.lib"}})
    consumer = dict(project={"baseDirectory": str(tmp_path / "app")}, testClasspathElements=[str(output)])
    external = "other=../lib/target/test-classes"
    local = "example.lib=../lib/target/test-classes"
    profile = CompilerArgumentProfile(0, 0, (), patch_modules=(external, local))
    def remaining():
        return _reactor_test_profile(profile, consumer, [consumer, upstream])[0].patch_modules
    assert remaining() == (external,)
    upstream["testSourcesRequired"] = False
    assert remaining() == profile.patch_modules
    upstream["testSourcesRequired"] = True
    consumer["testClasspathElements"] = []
    assert remaining() == profile.patch_modules


def test_two_producer_patches_keep_the_consumer_and_main_classpath_intact(tmp_path):
    consumer = dict(project={"baseDirectory": str(tmp_path / "app")}, testClasspathElements=[])
    snapshots = [consumer]
    patches = ["app=src/test/java"]
    expected = {}
    for name in ("one", "two"):
        directory = tmp_path / name / "target"
        cache = tmp_path / "cache" / name
        main, tests = str(cache / "prod.jar"), str(cache / "test-classes")
        upstream = dict(testSourcesRequired=True, producedArtifact=main,
                        testOutputDirectory=str(directory / "checks"), preparedTestOutput=tests,
                        preparedTestModule=str(cache / "module"), jpms={"test": {"patchModule": name}})
        if name == "two":
            upstream.update(testJarSource=str(directory / "attachments/fixture.jar"),
                            preparedTestJar=str(cache / "fixture.jar"))
        snapshots.append(upstream)
        consumer["testClasspathElements"].extend([main, tests])
        patches.append(name + "=" + upstream.get("testJarSource", upstream["testOutputDirectory"]))
        expected[main] = str(cache / ("module" if name == "one" else "jar-module"))
        expected[tests] = None
    original = tuple(consumer["testClasspathElements"])
    profile = CompilerArgumentProfile(0, 0, (), patch_modules=tuple(patches))
    remaining, views = _reactor_test_profile(profile, consumer, snapshots)
    assert remaining.patch_modules == ("app=src/test/java",)
    assert views == expected
    assert tuple(consumer["testClasspathElements"]) == original


def test_native_module_world_preserves_roots_encoding_and_heap(tmp_path, monkeypatch):
    project = tmp_path / "project"
    sources = project / "custom-java"
    sources.mkdir(parents=True)
    archive = project / "resource inputs.jar"
    archive.write_bytes(b"archive")
    missing_archive = project / "not-created.zip"
    test_sources = project / "tests"
    test_sources.mkdir()
    test_archive = project / "test resources.zip"
    test_archive.write_bytes(b"archive")
    output = project / "custom-output"
    snapshot = {
        "project": {
            "baseDirectory": str(project),
            "groupId": "example",
            "artifactId": "app",
            "version": "1",
        },
        "outputDirectory": str(output),
        "testOutputDirectory": str(project / "test-output"),
        "compileSourceRoots": [str(archive), str(sources), str(missing_archive)],
        "testCompileSourceRoots": [str(test_sources), str(test_archive)],
        "compileClasspathElements": [str(output)],
        "testClasspathElements": [],
        "runtimeClasspathElements": [str(output)],
        "resourceDirectories": [],
        "nativeArtifactCompile": True,
        "producedArtifact": str(project / "target/producer.jar"),
        "artifactInputs": [str(project / "assembly.txt")],
        "artifactProducts": [str(project / "dependency-reduced-pom.xml")],
        "generatedSourceOutputDirectory": str(project / "custom-generated-main"),
        "generatedTestSourceOutputDirectory": str(project / "custom-generated-test"),
        "annotationProcessing": {"processorProviderArtifactPaths": []},
        "testAnnotationProcessing": {"processorProviderArtifactPaths": []},
        "compilerConfiguration": """<configuration><source>8</source><target>8</target>
<parameters>true</parameters><meminitial>128m</meminitial><maxmem>4g</maxmem>
<compilerArgs><arg>-J-Xms96m</arg><arg>-J-Xmx3g</arg></compilerArgs></configuration>""",
        "testCompilerConfiguration": "<configuration><source>8</source><target>8</target></configuration>",
    }
    exports = tmp_path / "probe"
    exports.mkdir()
    (exports / "app.json").write_text(json.dumps(snapshot))
    (exports / "app.pom.xml").write_text("""<project>
<groupId>example</groupId><artifactId>app</artifactId><version>1</version>
<properties><project.build.sourceEncoding>GBK</project.build.sourceEncoding></properties>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><configuration>
<source>8</source><target>8</target><parameters>true</parameters>
<meminitial>128m</meminitial><maxmem>4g</maxmem>
<compilerArgs><arg>-J-Xms96m</arg><arg>-J-Xmx3g</arg></compilerArgs>
</configuration></plugin>
<plugin><artifactId>cobertura-maven-plugin</artifactId><executions><execution>
<goals><goal>clean</goal><goal>check</goal></goals></execution></executions></plugin>
</plugins></build></project>""")
    monkeypatch.setattr(
        "jolink_runtime.launch.maven_module_world.select_target_system_home",
        lambda *_args: tmp_path / "jdk",
    )
    jdk = SimpleNamespace(
        home=tmp_path / "jdk", compiler_major_version=8, major_version=8
    )
    modules = load_module_worlds(exports, project, jdk, tests=False)
    assert len(modules) == 1
    world = modules[0]
    assert world["source_roots"] == [str(sources)]
    assert world["processor_source_roots"] == snapshot["compileSourceRoots"]
    assert world["output_directory"] == str(output)
    assert world["source_encoding"] == "GBK"
    assert world["method_parameters"] is True
    assert world["worker_min_heap_mb"] == 128
    assert world["worker_max_heap_mb"] == 4096
    assert world["classpath"] == []
    assert world["generated_source_directory"] == snapshot["generatedSourceOutputDirectory"]
    tested = load_module_worlds(exports, project, jdk, tests=True)[0]
    assert tested["test_source_roots"] == [str(test_sources)]
    assert tested["test_compiler"]["processor_source_roots"] == snapshot["testCompileSourceRoots"]
    assert tested["generated_source_directory"] == snapshot["generatedSourceOutputDirectory"]
    assert tested["test_compiler"]["generated_source_directory"] == snapshot["generatedTestSourceOutputDirectory"]
    assert tested["native_main_compile"]
    assert tested["produced_artifact"] == snapshot["producedArtifact"]
    assert tested["preparation_named_outputs"] == snapshot["artifactProducts"]
    from jolink_runtime.launch.maven_native_session import attach_maven_native
    attach_maven_native((tested,), target=project, build_root=project, maven_argv=("mvn",),
                        settings=None, local_repository=tmp_path/"repo", offline=True,
                        profiles=(), tests=True, test_plugins=["surefire"])
    native = tested["native_compile"]
    assert native["archives"] == [snapshot["producedArtifact"]]
    assert snapshot["producedArtifact"] in native["outputs"]
    assert native["extraInputFiles"] == snapshot["artifactInputs"]
    assert native["maven"]["test_plugins"] == ["surefire"]
