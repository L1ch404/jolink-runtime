"""Generated inputs must exist before both consumers read the Gradle compiler model."""
import json
import os
import shutil
from urllib.request import urlopen

import anyio
import pytest

import test_processor_auxiliary_inputs as auxiliary
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture
from test_generated_lombok_configuration import _command
from test_processor_source_path import _fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("layout", ["processor", "paths", "module"])
def test_gradle_compiler_input_producers(tmp_path, monkeypatch, layout):
    root, env, java, template, _, expected = _fixture(tmp_path, monkeypatch, "gradle")
    build = root / "build.gradle"
    events = tmp_path / "graphs.txt"
    config = build.read_text() + r"""
gradle.taskGraph.whenReady { g ->
    file(EVENTS).append(g.allTasks.collect { it.path }.join(',') + '\n')
}
def unrelated = tasks.register('unrelated') {
    outputs.file 'build/elsewhere.txt'
    doLast { file('build/elsewhere.txt').text = 'unused' }
}
compileJava.dependsOn unrelated
""".replace("EVENTS", json.dumps(events.as_posix()))
    jar = (tmp_path / "generator.jar").as_posix()
    if layout == "processor":
        # Fixed processor path, producer connected separately via a registered input.
        config = config.replace(jar, "build/tools/generator.jar") + """
def stage = tasks.register('publishTool', Copy) {
    from 'INPUT'
    into 'build/tools'
}
tasks.withType(JavaCompile).configureEach { inputs.files(stage.map { it.outputs.files }) }
""".replace("INPUT", jar)
        output = root / "build/tools/generator.jar"
    elif layout == "module":
        (root / "settings.gradle").write_text("rootProject.name='demo'; include 'tools'\n")
        tools = root / "tools"
        auxiliary._write(tools / "build.gradle", "plugins { id 'java-library' }\n"
                         "java { sourceCompatibility='8'; targetCompatibility='8' }")
        processor = auxiliary._write(tools / "src/main/java/processor/Generator.java", auxiliary.PROCESSOR)
        auxiliary._write(tools / "src/main/resources/META-INF/services/javax.annotation.processing.Processor",
                         "processor.Generator\n")
        config = config.replace(f"files('{jar}')", "project(':tools')")
        output = tools / "build/libs/tools.jar"
    else:
        # An aggregate dependency owns no output; the actual producer is below it.
        config += """
def stage = tasks.register('publishTool', Copy) {
    from 'src/main/java'
    include '**/*.txt'
    into 'build/templates'
}
def bridge = tasks.register('bridge') { dependsOn stage }
compileJava {
    dependsOn bridge
    options.sourcepath = files('build/templates')
}
def binary = tasks.register('copyLibrary', Copy) {
    from 'INPUT'
    into 'build/compile'
}
dependencies { compileOnly files('build/compile/generator.jar').builtBy(binary) }
""".replace("INPUT", jar)
        source = root / "src/main/java/example/App.java"
        source.write_text(source.read_text().replace("class App {", "class App { static processor.Generator tool;"))
        output = root / "build/compile/generator.jar"
    build.write_text(config)
    native = tmp_path / "native"
    shutil.copytree(root, native)
    _command([str(native / ("gradlew.bat" if os.name == "nt" else "gradlew")),
              "--offline", "--no-daemon", "test", "--tests", "example.AuxTest"],
             native, env, tmp_path / "native.log")
    events.unlink()
    port = reserve_local_port()

    async def run():
        with (tmp_path / "mcp.log").open("w", encoding="utf-8") as log:
            async with open_mcp_session(log, environment=env) as session:
                client = auxiliary.Calls(session, root, java, tmp_path / "calls.jsonl", "gradle")
                try:
                    first = await client.tests()
                    assert first.get("compile_backend") != "gradle_native" and output.is_file()
                    assert first["compiled_source_count"] > 0
                    before = events.read_text()
                    assert (await client.tests())["compiled_source_count"] == 0
                    assert events.read_text() == before
                    output.unlink()  # A warm artifact from Fast Test must not mask a launch bug.
                    launch = await client.application(client.launch_args(port))
                    assert launch["fast_update"]["strategy"] == "jdt_incremental"
                    assert auxiliary._http(port) == "alpha"
                    if layout == "module":
                        assert events.read_text().count(":tools:compileJava") == 1
                        processor.write_text(processor.read_text().replace(
                            " + value + ", ' + value.replace("alpha","bravo") + '))
                        expected.write_text("bravo\ntest-bravo")
                    else:
                        assert output.is_file()
                        template.write_text("bravo\n")
                        expected.write_text("bravo\ntest-alpha")
                    await client.tests()
                    assert auxiliary._http(port) == "alpha"
                    await client.application(dict(action="restart", hotswap=False, timeout=30))
                    assert auxiliary._http(port) == "bravo"
                    graphs = events.read_text()
                    if layout == "module":
                        assert graphs.count(":tools:compileJava") == 2
                    else:
                        assert "publishTool" in graphs
                    assert "unrelated" not in graphs
                    assert {":compileJava", ":compileTestJava"}.isdisjoint(graphs.replace("\n", ",").split(","))
                    assert (await client.tests())["compiled_source_count"] == 0
                    assert events.read_text() == graphs
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run)


@pytest.mark.mcp_java_e2e
def test_source_set_outputs_do_not_invalidate_preparation(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    root, _, config, app, port = project_fixture(tmp_path, "gradle", False)
    events = tmp_path / "graphs"
    config.write_text(config.read_text() + r"""
// A sibling language compiler sees the Java sources and contributes classes.
def other = tasks.register('companion') {
    inputs.dir 'src/main/java'
    outputs.dir 'build/other'
    doLast { file('build/other').mkdirs() }
}
sourceSets.main.output.classesDirs.from(other)
compileJava.classpath += files(other)
// Independent resources share JavaCompile's output directory.
def overlay = tasks.register('overlay', Copy) {
    from 'resourcesA'
    into 'build/classes/java/main'
}
compileJava.dependsOn overlay
processResources.dependsOn overlay
compileJava.doLast { file('build/classes/java/main/marker').text = 'native' }
gradle.taskGraph.whenReady { graph ->
    file(EVENTS).append(graph.allTasks.collect { it.path }.join(',') + '\n')
}
""".replace("EVENTS", json.dumps(events.as_posix())))
    env = dict(os.environ, JAVA_HOME=java, GRADLE_ARGS="--offline",
               XDG_CACHE_HOME=str(tmp_path / "cache"), LOCALAPPDATA=str(tmp_path / "cache"))
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)

    async def run(reopen):
        with (tmp_path / f"mcp-{reopen}.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def check():
                    result = await call_workflow(session, "java_fast_test", dict(**common, tests=["example.ReadyTest"]))
                    assert result.get("passed") and result["compile_backend"] == "gradle_native", result

                def body():
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                        return response.read().decode()

                try:
                    before = events.read_text() if reopen else ""
                    await check()
                    warm = events.read_text()
                    await check()
                    assert events.read_text() == warm
                    result = await call_workflow(session, "java_application", dict(
                        **common, action="launch", main_class="example.App", ready_port=port, jdwp_port=reserve_local_port()))
                    assert result["ok"] and body() == "A", result
                    if not reopen:
                        probes = [line for line in events.read_text().splitlines() if "jolinkExportBuildWorld" in line]
                        assert len(probes) == 2 and all(":companion" not in line for line in probes)
                        return
                    assert events.read_text() == before
                    app.write_text(app.read_text().replace("return Character", 'return "new-" + Character'))
                    test = root / "src/test/java/example/ReadyTest.java"
                    test.write_text(test.read_text().replace('System.getProperty("expected")', '"new-A"'))
                    await check()
                    result = await call_workflow(session, "java_application", dict(action="restart", hotswap=False))
                    assert result["ok"] and body() == "new-A", result
                    assert events.read_text().count("jolinkExportBuildWorld") == 2
                    (root / "resourcesA/value.txt").write_text("B")
                    test.write_text(test.read_text().replace('"new-A"', '"new-B"'))
                    await check()
                    result = await call_workflow(session, "java_application", dict(action="restart", hotswap=False))
                    assert result["ok"] and body() == "new-B", result
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run, False)
    anyio.run(run, True)
