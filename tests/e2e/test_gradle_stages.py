"""A Java generator reads compiled code, writes Java AND filtered runtime resources."""
import json
import os
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("tool_scope", ["main", "tooling"])
def test_gradle_compiled_producer_across_scopes_and_reopen(tmp_path, tool_scope):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    root, _, config, app, port = project_fixture(tmp_path, "gradle", False)
    events = tmp_path / "graphs"
    config.write_text(config.read_text() + """
def javaDir = layout.buildDirectory.dir("written/sources")
def dataDir = layout.buildDirectory.dir("written/data")
def render = tasks.register("catalogue", JavaExec) {
    classpath = sourceSets.main.output + configurations.runtimeClasspath
    mainClass = "example.Make"
    inputs.file "schema.txt"
    outputs.dirs javaDir, dataDir
    args javaDir.get().asFile, dataDir.get().asFile
}
sourceSets {
    index {
        java.srcDir javaDir
        resources.srcDir dataDir
        compileClasspath += sourceSets.main.output
    }
}
compileIndexJava.dependsOn render
processIndexResources { dependsOn render; rename 'input.txt', 'result.txt' }
sourceSets.main.runtimeClasspath = files(sourceSets.main.runtimeClasspath, sourceSets.getByName("index").output)
test.classpath = files(test.classpath, sourceSets.getByName("index").output)
gradle.taskGraph.whenReady { g ->
    file(EVENTS).append(g.allTasks.collect { it.name }.join(',') + '\\n')
}
""".replace("EVENTS", json.dumps(events.as_posix())))
    schema = root / "schema.txt"
    schema.write_text("1")
    generator = app.with_name("Make.java")
    generator.write_text(r'''package example;
import java.nio.file.*;
public class Make {
 public static String revision() { return "A"; }
 public static void main(String... args) throws Exception {
  String value = new String(Files.readAllBytes(Paths.get("schema.txt")));
  if ("fail".equals(value)) throw new IllegalStateException("broken schema");
  Path root = Files.createDirectories(Paths.get(args[0], "example"));
  Path extra = root.resolve("Extra.java");
  if ("1".equals(value)) Files.write(extra, "package example; public class Extra {}".getBytes());
  else Files.deleteIfExists(extra);
  Files.write(root.resolve("Record.java"), ("package example; public class Record { public static String id() { return \""+revision()+"\"; }}").getBytes());
  Files.write(Files.createDirectories(Paths.get(args[1])).resolve("input.txt"), value.getBytes());
 }
}''')
    app.write_text(app.read_text().replace("/value.txt", "/result.txt").replace(
        "return Character", 'return Class.forName("example.Record").getMethod("id").invoke(null) + Character'))
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace('System.getProperty("expected")',
        'Make.revision() + new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("schema.txt")))'))
    if tool_scope == "tooling":
        # Neither the test nor the app has a dependency on the generator class.
        config.write_text(config.read_text().replace("def render =", "sourceSets { tooling }\ndef render =")
                          .replace("sourceSets.main.output + configurations.runtimeClasspath",
                                   "sourceSets.tooling.runtimeClasspath"))
        separate = root / "src/tooling/java/example/Make.java"
        separate.parent.mkdir(parents=True)
        generator.rename(separate)
        generator = separate
        test.write_text(test.read_text().replace("Make.revision()", 'App.value().substring(0, 1)'))
        # This task produces non-empty class files as well. The consumer
        # must see them at compile time and the app must see its *own* copy.
        config.write_text(config.read_text()
            .replace("outputs.dirs javaDir, dataDir", "outputs.dirs javaDir, dataDir, file('build/extra')")
            .replace("compileClasspath += sourceSets.main.output", "compileClasspath += files('build/extra')")
            .replace('sourceSets.getByName("index").output)', 'sourceSets.getByName("index").output, "build/extra")'))
        generator.write_text(generator.read_text().replace(
            "Path extra =", """Path dest = Files.createDirectories(Paths.get("build/extra/example"));
  try (java.io.InputStream s = Make.class.getResourceAsStream("Make.class")) {
   Files.copy(s, dest.resolve("Make.class"), StandardCopyOption.REPLACE_EXISTING);
  }
  Path extra =""").replace(r'return \""+revision()+"\";', "return Make.revision();"))

    env = {**os.environ, "JAVA_HOME": java, "GRADLE_ARGS": "--offline", "JOLINK_LOG_LEVEL": "DEBUG",
           "XDG_CACHE_HOME": str(tmp_path / "cache"), "LOCALAPPDATA": str(tmp_path / "cache")}
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def run(reopen):
        with (tmp_path / f"mcp-{reopen}.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def check():
                    result = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                    assert result.get("passed") and result.get("compile_backend") != "gradle_native", result
                    return result["compiled_source_count"]

                try:
                    before = events.read_text() if reopen else ""
                    count = await check()
                    assert count == 0 if reopen else count >= 5
                    app_result = await call("java_application", **common, action="launch", main_class="example.App",
                                            ready_port=port, jdwp_port=reserve_local_port())
                    assert app_result.get("ok") and http() == "A1", app_result
                    assert app_result["fast_update"]["strategy"] == "jdt_incremental"
                    if not reopen:
                        assert not (root / "build/classes/java").exists()
                        return
                    assert events.read_text() == before
                    mirror = next((tmp_path / "cache").rglob("fast-test/**/generated-src/example/Record.java"))
                    stamp = mirror.stat().st_mtime_ns
                    generator.write_text(generator.read_text().replace('return "A"', 'return "B"'))
                    # A new binary can cause JDT to recheck its consumer even
                    # though the generated source itself was not rewritten.
                    assert await check() == 2
                    if tool_scope == "tooling":
                        assert mirror.stat().st_mtime_ns == stamp
                    assert http() == "A1"
                    assert (await call("java_application", action="restart", hotswap=False))["ok"]
                    assert http() == "B1"
                    before = events.read_text()
                    test.write_text(test.read_text() + "\n// only the test changed")
                    assert await check() == 1
                    assert events.read_text() == before
                    schema.write_text("2")
                    await check()
                    assert (await call("java_application", action="restart", hotswap=False))["ok"]
                    assert http() == "B2"
                    assert not list((tmp_path / "cache").rglob("bin/example/Extra.class"))
                    assert events.read_text().count("jolinkExportBuildWorld") == 2
                    before = events.read_text()
                    assert await check() == 0
                    assert events.read_text() == before
                    if tool_scope == "main":
                        schema.write_text("fail")
                        failure = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                        assert failure.get("error_code") == "GRADLE_GENERATION_FAILED", failure
                        assert http() == "B2"
                        schema.write_text("3")
                        await check()
                        assert (await call("java_application", action="restart", hotswap=False))["ok"]
                        assert http() == "B3"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run, False)
    anyio.run(run, True)
