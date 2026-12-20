"""Declared listeners run in the test JVM, not in the compiler or live application."""
import os
import shutil
import subprocess
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, reserve_local_port
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import environment, run


def listener_project(tmp_path, system):
    root, _, config, app, port = project_fixture(tmp_path, system, False)
    names = ["example.Trace", "example.Trace$Session"]
    if system == "maven":
        config.write_text(config.read_text().replace(
            "<groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version>",
            "<groupId>org.testng</groupId><artifactId>testng</artifactId><version>7.5</version>"
        ).replace("<systemPropertyVariables>", f"""<groups>kept</groups><properties>
          <property><name>listener</name><value>{', '.join(names)}</value></property>
          <property><name>usedefaultlisteners</name><value>false</value></property>
          </properties><systemPropertyVariables>"""))
    else:
        repo = Path.home() / ".m2/repository"
        jars = [repo / path for path in ("org/testng/testng/7.5/testng-7.5.jar",
                "com/beust/jcommander/1.78/jcommander-1.78.jar", "org/slf4j/slf4j-api/1.7.36/slf4j-api-1.7.36.jar")]
        if not all(p.is_file() for p in jars):
            pytest.skip("local TestNG dependencies required")
        paths = ", ".join(f"'{p.as_posix()}'" for p in jars)
        config.write_text(config.read_text() + f"""
dependencies {{ testImplementation files({paths}) }}
test {{ useTestNG {{ listeners.addAll({names!r}); includeGroups 'kept' }} }}
gradle.taskGraph.whenReady {{ g -> file('scheduled.txt') << g.allTasks*.name.join(',') + '\\n' }}
""")
    package = root / "src/test/java/example"
    trace = package / "Trace.java"
    trace.write_text("""package example;
import org.testng.*;
public class Trace implements IInvokedMethodListener {
 public static class Session implements IExecutionListener, IAnnotationTransformer, IReporter {
  public void onExecutionStart(){System.setProperty("started","yes");}
  public void onExecutionFinish(){System.out.println("SESSION-END");}
  public void transform(org.testng.annotations.ITestAnnotation a, Class c,
                        java.lang.reflect.Constructor constructor, java.lang.reflect.Method method) {
   if (method != null && method.getName().equals("needsListener")) a.setEnabled(true);
  }
  public void generateReport(java.util.List<org.testng.xml.XmlSuite> xml, java.util.List<ISuite> suites, String dir) {
   System.out.println("REPORTED:"+suites.size());
  }
 }
 public static class Discovered implements ISuiteListener {
  public void onStart(ISuite s){System.setProperty("spi","yes");}
  public void onFinish(ISuite s){System.out.println("SPI-END");}
 }
 public void beforeInvocation(IInvokedMethod m, ITestResult r){
  if(m.isTestMethod()) System.setProperty("called",m.getTestMethod().getMethodName());
 }
 public void afterInvocation(IInvokedMethod m, ITestResult r){
  if(m.isTestMethod()) System.out.println("AFTER:"+r.getName());
 }
}""")
    spi = root / "src/test/resources/META-INF/services/org.testng.ITestNGListener"
    spi.parent.mkdir(parents=True)
    spi.write_text("example.Trace$Discovered\n")
    (package / "ReadyTest.java").write_text("""package example;
import org.testng.annotations.Test;
import static org.testng.Assert.*;
public class ReadyTest {
 @Test(enabled=false, groups="kept") public void needsListener() throws Exception {
  assertEquals(System.getProperty("started"), "yes");
  assertEquals(System.getProperty("spi"), "yes");
  assertEquals(System.getProperty("called"), "needsListener");
  assertEquals(App.value(), "A");
 }
 @Test(groups="unrelated") public void excluded(){fail("wrong group");}
}""")
    return root, config, app, port, trace


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_provider_and_spi_listeners_across_test_launch_and_restart(tmp_path, system):
    env = dict(environment(tmp_path), GRADLE_ARGS="--offline")
    root, config, app, port, trace = listener_project(tmp_path, system)
    oracle = tmp_path / "native"
    shutil.copytree(root, oracle)
    command = ([shutil.which("mvn"), "-o", "-B", "-Dtest=example.ReadyTest", "test"] if system == "maven"
               else [str(oracle / ("gradlew.bat" if os.name == "nt" else "gradlew")),
                     "--offline", "--no-build-cache", "test", "--tests", "example.ReadyTest"])
    result = subprocess.run(command, cwd=oracle, env=env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    assert any("needsListener" in p.read_text() for p in oracle.rglob("TEST-*.xml"))
    events = root / "scheduled.txt"

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def scenario(reopen):
        with (tmp_path / "mcp.log").open("a") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def check(suffix=""):
                    return await run(session, root, ["example.ReadyTest" + suffix], timeout=30)

                async def app_call(action, **args):
                    return await call_workflow(session, "java_application", dict(action=action, timeout=30, **args))

                try:
                    fresh = await check()
                    assert fresh.get("passed_count") == 1 and fresh["passed"], fresh
                    assert fresh["framework"] == "testng" and not fresh.get("compile_backend")
                    if reopen:
                        assert fresh["compiled_source_count"] == 0
                        if system == "gradle":
                            assert events.read_text() == scheduled
                    warm = await check("#needsListener")
                    assert warm.get("passed") and warm["compiled_source_count"] == 0, warm
                    for row in (fresh, warm):
                        for token in ("AFTER:needsListener", "SESSION-END", "SPI-END", "REPORTED:1"):
                            assert row["output"].count(token) == 1, row
                    launched = await app_call("launch", project_path=str(root), main_class="example.App",
                                              ready_port=port, jdwp_port=reserve_local_port())
                    assert launched.get("startup_state") == "ready" and http() == "A", launched
                    assert launched["fast_update"]["strategy"] == "jdt_incremental"
                    if reopen:
                        return
                    before = events.read_text() if events.exists() else ""
                    original = trace.read_text()
                    trace.write_text(original.replace("m.getTestMethod().getMethodName()", '"changed"'))
                    red = await check()
                    assert red.get("failed_count") == 1 and red.get("compiled_source_count") == 1, red
                    assert http() == "A"
                    trace.write_text(original)
                    assert (await check())["passed"]
                    saved = app.read_text()
                    app.write_text(saved.replace("return Character", 'if(true) return "B"; return Character'))
                    assert (await check())["failed_count"] == 1 and http() == "A"
                    update = await app_call("restart")
                    assert update.get("apply_method") == "hotswap" and http() == "B", update
                    app.write_text(saved)
                    assert (await check())["passed"] and http() == "B"
                    restart = await app_call("restart", hotswap=False)
                    assert restart.get("startup_state") == "ready" and http() == "A", restart
                    if system == "gradle":
                        assert before and events.read_text() == before and "compileJava" not in before
                    # An unavailable listener must not silently turn into a passing run.
                    setup = config.read_text()
                    config.write_text(setup.replace("example.Trace$Session", "example.Unknown"))
                    error = await check()
                    assert error.get("error_code") == "TEST_RUNNER_FAILED" and "example.Unknown" in error["message"], error
                    assert http() == "A"
                    config.write_text(setup)
                    assert (await check()).get("passed")
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario, False)
    scheduled = events.read_text() if events.exists() else ""
    anyio.run(scenario, True)


@pytest.mark.mcp_java_e2e
def test_mixed_runner_routes_declarations_and_keeps_platform_discovery(tmp_path):
    """joLink's auto routing, not Surefire's single-provider selection."""
    env = environment(tmp_path)
    root, _, pom, _, _ = project_fixture(tmp_path, "maven", False)
    pom.write_text(pom.read_text().replace("</dependencies>", """
<dependency><groupId>org.testng</groupId><artifactId>testng</artifactId><version>7.5</version><scope>test</scope></dependency>
<dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter-engine</artifactId><version>5.8.2</version><scope>test</scope></dependency>
<dependency><groupId>org.junit.platform</groupId><artifactId>junit-platform-launcher</artifactId><version>1.8.2</version><scope>test</scope></dependency></dependencies>""")
        .replace("<systemPropertyVariables>", """<properties><listener>
          example.Mixed$Four, example.Mixed$NG, example.Mixed$Four
        </listener></properties><systemPropertyVariables>"""))
    (root / "src/test/java/example/Mixed.java").write_text("""package example;
public class Mixed {
 public static class Four extends org.junit.runner.notification.RunListener {
  public void testStarted(org.junit.runner.Description d){System.out.println("J4:"+d.getMethodName());}
 }
 public static class NG implements org.testng.IExecutionListener {
  public void onExecutionStart(){System.out.println("NG:start");}
  public void onExecutionFinish(){}
 }
 public static class Platform implements org.junit.platform.launcher.TestExecutionListener {
  public void executionStarted(org.junit.platform.launcher.TestIdentifier t){
   if(t.isTest()) System.out.println("JP:"+t.getDisplayName());
  }
 }
 public static class FiveTest { @org.junit.jupiter.api.Test void five(){} }
 public static class NGTest { @org.testng.annotations.Test public void ng(){} }
}""")
    service = root / "src/test/resources/META-INF/services/org.junit.platform.launcher.TestExecutionListener"
    service.parent.mkdir(parents=True)
    service.write_text("example.Mixed$Platform\n")

    async def scenario():
        with (tmp_path / "mixed.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                result = await run(session, root, ["example.ReadyTest", "example.Mixed$FiveTest", "example.Mixed$NGTest"])
                assert result.get("passed_count") == 3 and result["framework"] == "mixed", result
                for token in ("J4:resource", "NG:start", "JP:five()"):
                    assert result["output"].count(token) == 1, result

    anyio.run(scenario)
