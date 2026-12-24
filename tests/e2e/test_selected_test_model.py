"""Explicit selected tests share compilation inputs, not a hardcoded build task."""
import json
import os
from urllib.request import ProxyHandler, build_opener

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("mode", ["maven-properties", "maven-hardcoded", "maven-native", "gradle-matrix", "gradle-sourceset", "gradle-unique"])
def test_selected_test_model_and_application(tmp_path, mode):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("JDK 17 required")
    system = mode.split("-")[0]
    root, _, config, source, port = project_fixture(tmp_path, system, False)
    expected = tmp_path / "expected.txt"
    expected.write_text("A")
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text('''package example;
public class ReadyTest { @org.junit.Test public void verify() throws Exception {
 String expected=new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(EXPECTED)),"UTF-8").trim();
 org.junit.Assert.assertEquals(expected,App.value());
 try(java.io.InputStream in=ReadyTest.class.getResourceAsStream("/test-marker.txt")) {
  org.junit.Assert.assertNotNull(in);org.junit.Assert.assertEquals(82,in.read());
 }
 GRADLE
}}'''.replace("EXPECTED", json.dumps(str(expected))).replace("GRADLE", "" if system == "maven" else '''
 java.lang.reflect.Field value=String.class.getDeclaredField("value");value.setAccessible(true);
 String label=new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(LABEL)),"UTF-8").trim();
 org.junit.Assert.assertEquals(label,System.getProperty("selected.task"));
 '''.replace("LABEL", json.dumps(str(tmp_path / "label.txt")))))
    resource = root / "src/test/resources/test-marker.txt"
    resource.parent.mkdir(parents=True)
    resource.write_text("Resource")
    if system == "maven":
        text = config.read_text().replace("<properties>", "<properties><maven.test.skip>true</maven.test.skip><skipTests>true</skipTests>")
        if mode == "maven-native":
            text = text.replace("<properties>", "<properties><maven.compiler.release>8</maven.compiler.release>")
        if mode != "maven-properties":
            text = text.replace("<version>3.13.0</version>", "<version>3.13.0</version><configuration><skip>true</skip>" +
                                ("<implicit>none</implicit>" if mode == "maven-native" else "") + "</configuration>")
            text = text.replace("</plugins>", "<plugin><artifactId>maven-resources-plugin</artifactId><version>3.3.1</version><executions><execution><id>default-testResources</id><configuration><skip>true</skip></configuration></execution></executions></plugin></plugins>")
        config.write_text(text)
    else:
        (tmp_path / "label.txt").write_text("one-A")
        (root / "test-args.txt").write_text("A")
        suite = "test"
        extra = ""
        if mode == "gradle-sourceset":
            suite = "integration"
            (root / "src/test").rename(root / "src/integration")
            extra = '''sourceSets { integration { compileClasspath += sourceSets.main.output; runtimeClasspath += sourceSets.main.output } }
configurations.integrationImplementation.extendsFrom(configurations.testImplementation)
'''
        config.write_text(config.read_text() + "\n" + extra + '''
test.enabled=false
class SelectedArguments implements org.gradle.process.CommandLineArgumentProvider {
 @org.gradle.api.tasks.InputFile File values
 @org.gradle.api.tasks.Input String label
 Iterable<String> asArguments() { ['--add-opens=java.base/java.lang=ALL-UNNAMED', '-Dselected.task='+label+'-'+values.text.trim()] }
}
['one','two'].each { label -> tasks.register(label,Test) {
 testClassesDirs=sourceSets.SUITE.output.classesDirs;classpath=sourceSets.SUITE.runtimeClasspath
 jvmArgumentProviders.add(new SelectedArguments(values:file('test-args.txt'),label:label))
} }
'''.replace("SUITE", suite).replace("['one','two']", "['one']" if mode == "gradle-unique" else "['one','two']"))
    env = {**os.environ, "JAVA_HOME": home, "PATH": home + "/bin" + os.pathsep + os.environ["PATH"],
           "XDG_CACHE_HOME": str(tmp_path / "cache"), "MAVEN_ARGS": "--offline", "GRADLE_ARGS": "--offline"}
    if os.name == "nt": env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    common = dict(project_path=str(root), java_home=home, build_java_home=home, timeout=30)
    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def scenario():
        for reopen in (False, True):
            with (tmp_path / f"mcp-{reopen}.log").open("w") as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def call(tool, **args):
                        return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")
                    async def run(task="two" if reopen else "one"):
                        if mode == "gradle-unique": task = "one"
                        result = await call("tests", **common, tests=["example.ReadyTest"],
                                            **({"test_task": task} if system == "gradle" and mode != "gradle-unique" else {}))
                        assert result.get("passed") is True, result
                        if system == "gradle": assert result["test_task"] == ":" + task
                        return result
                    try:
                        if not reopen and system == "gradle" and mode != "gradle-unique":
                            r = await call("tests", **common, tests=["example.ReadyTest"])
                            assert r.get("error_code") == "GRADLE_TEST_TASK_AMBIGUOUS", r
                            assert r["test_task_candidates"] == [":one", ":two"], r
                            assert r["issues"][0]["field"] == "gradle_test_task"
                            assert "gradle_test_task" in r["error"]
                        r = await run()
                        if reopen: assert r.get("compiled", 0) == 0 and "compile" not in r.get("timing_ms", {}), r
                        r = await run()
                        assert "compile" not in r.get("timing_ms", {}), r
                        r = await call("app", **common, action="launch", main_class="example.App",
                                       ready_port=port, jdwp_port=reserve_local_port())
                        assert r.get("ok") and http() == ("B" if reopen else "A"), r
                        if reopen: continue
                        if system == "gradle":
                            if mode != "gradle-unique":
                                (tmp_path / "label.txt").write_text("two-A")
                                assert "compile" not in (await run("two")).get("timing_ms", {})
                                (tmp_path / "label.txt").write_text("one-A")
                                assert "compile" not in (await run("one")).get("timing_ms", {})  # Refresh JVM args, reuse bytecode.
                            (root / "test-args.txt").write_text("B")
                            (tmp_path / "label.txt").write_text("one-B")
                            assert "compile" not in (await run("one")).get("timing_ms", {})  # Refresh declared Provider input, not bytecode.
                        source.write_text(source.read_text().replace("(char)s.read()", "'B'"))
                        expected.write_text("B")
                        await run()
                        assert http() == "A"  # Fast Test must not update the application.
                        r = await call("app", action="restart", hotswap=False, timeout=30)
                        assert r.get("ok") and http() == "B", r
                        if system == "gradle" and mode != "gradle-unique":
                            (tmp_path / "label.txt").write_text("two-B")
                            await run("two")
                    finally:
                        await call("app", action="stop")
    anyio.run(scenario)
