"""Surefire and Failsafe must see only their own runtime dependency selection."""
import shutil
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, reserve_local_port
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import environment, native_tests, run


@pytest.mark.mcp_java_e2e
def test_runtime_filters_match_maven_without_changing_compilation_or_launch(tmp_path):
    env = environment(tmp_path)
    root, _, pom, source, port = project_fixture(tmp_path, "maven", False)
    flags = " ".join(f"-Dfixture.i{i}={i}" for i in range(80))
    pom.write_text(pom.read_text().replace("</dependencies>", """
<dependency><groupId>org.apache.commons</groupId><artifactId>commons-lang3</artifactId><version>3.14.0</version></dependency>
<dependency><groupId>commons-io</groupId><artifactId>commons-io</artifactId><version>2.16.1</version><scope>runtime</scope></dependency>
<dependency><groupId>commons-codec</groupId><artifactId>commons-codec</artifactId><version>1.17.0</version><scope>test</scope></dependency>
</dependencies>""").replace("<systemPropertyVariables>", f"""
<argLine>{flags}</argLine>
<classpathDependencyExcludes>
  <classpathDependencyExclude>commons-io:commons-io</classpathDependencyExclude>
</classpathDependencyExcludes><systemPropertyVariables>""").replace("</plugins>", """
<plugin><artifactId>maven-failsafe-plugin</artifactId><version>3.2.5</version>
<executions><execution><id>integration</id><goals><goal>integration-test</goal></goals>
<configuration>
  <classpathDependencyScopeExclude>compile</classpathDependencyScopeExclude>
  <classpathDependencyExcludes><classpathDependencyExclude>commons-codec:*</classpathDependencyExclude></classpathDependencyExcludes>
</configuration></execution></executions></plugin></plugins>"""))
    source.write_text(source.read_text().replace("return Character.toString((char)s.read());",
        'Class.forName("org.apache.commons.io.IOUtils"); return org.apache.commons.lang3.StringUtils.upperCase("a");'))
    tests = root / "src/test/java/example"
    (tests / "ReadyTest.java").unlink()
    for name, expected in (("OnlyTest", "true,false,true"), ("OnlyIT", "false,true,false")):
        (tests / f"{name}.java").write_text("""package example;
public class NAME {
  // Both types must be available during test compilation, even when absent at runtime.
  static Class<?>[] compileReferences() {
    return new Class<?>[] { org.apache.commons.lang3.StringUtils.class, org.apache.commons.codec.binary.Hex.class };
  }
  static boolean present(String name) {
    try { Class.forName(name); return true; } catch (ClassNotFoundException missing) { return false; }
  }
  @org.junit.Test public void visibility() {
    org.junit.Assert.assertEquals("EXPECTED", present("org.apache.commons.lang3.StringUtils") + "," +
      present("org.apache.commons.io.IOUtils") + "," + present("org.apache.commons.codec.binary.Hex"));
    if ("NAME".equals("OnlyTest")) org.junit.Assert.assertEquals("79", System.getProperty("fixture.i79"));
  }
}""".replace("NAME", name).replace("EXPECTED", expected))
    native = tmp_path / "native"
    shutil.copytree(root, native)
    native_tests(native, env, ["test", "failsafe:integration-test@integration", "failsafe:verify@integration"], [])
    for kind, name in (("surefire", "OnlyTest"), ("failsafe", "OnlyIT")):
        assert (native / f"target/{kind}-reports/TEST-example.{name}.xml").is_file()

    async def exercise(reopen):
        with (tmp_path / "mcp.log").open("a") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def both():
                    result = await run(session, root, ["example.OnlyIT", "example.OnlyTest"], timeout=30)
                    assert result.get("passed") and result["tests"] == 2, result
                    return result

                try:
                    first = await both()
                    assert first["compiled_source_count"] == (0 if reopen else 3)
                    if reopen:
                        return
                    args = dict(action="launch", project_path=str(root), main_class="example.App",
                                ready_port=port, jdwp_port=reserve_local_port(), timeout=30)
                    for value in (b"A", b"B"):
                        app = await call_workflow(session, "java_application", args, tmp_path / "calls.jsonl")
                        assert app.get("ok"), app
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                            assert response.read() == value
                        if value == b"A":
                            source.write_text(source.read_text().replace('upperCase("a")', 'upperCase("b")'))
                            assert (await both())["compiled_source_count"] == 1
                            args = dict(action="restart", hotswap=False, timeout=30)
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(exercise, False)
    anyio.run(exercise, True)


@pytest.mark.mcp_java_e2e
def test_reactor_exclusion_tracks_private_outputs_and_keeps_transitive_dependencies(tmp_path):
    env = environment(tmp_path)
    root, app, pom, source, port = project_fixture(tmp_path, "maven", True)
    lib = root / "lib/pom.xml"
    lib.write_text(lib.read_text().replace("</project>", """<dependencies><dependency>
<groupId>commons-codec</groupId><artifactId>commons-codec</artifactId><version>1.17.0</version>
</dependency></dependencies></project>"""))
    (root / "lib/resourcesA").mkdir()
    (root / "lib/resourcesA/lib.txt").write_text("library")
    prop = "<maven.test.dependency.excludes>example:lib</maven.test.dependency.excludes>"
    pom.write_text(pom.read_text().replace("<properties>", "<properties>" + prop))
    source.write_text(source.read_text().replace("if(Library.VALUE", 'Class.forName("example.Library"); if(Library.VALUE'))
    test = app / "src/test/java/example/ReadyTest.java"
    test.write_text("""package example;
public class ReadyTest {
 @org.junit.Test public void visibility() throws Exception {
  org.junit.Assert.assertEquals(42, Library.VALUE);
  Class.forName("org.apache.commons.codec.binary.Hex");
  org.junit.Assert.assertNull(getClass().getResource("/lib.txt"));
  org.junit.Assert.assertThrows(ClassNotFoundException.class, () -> Class.forName("example.Library"));
 }
}""")
    native = tmp_path / "native"
    shutil.copytree(root, native)
    native_tests(native, env, ["test"], ["-Dtest=example.ReadyTest", "-Dsurefire.failIfNoSpecifiedTests=false"])
    assert (native / "app/target/surefire-reports/TEST-example.ReadyTest.xml").is_file()

    async def exercise():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                try:
                    result = await run(session, root, ["example.ReadyTest"], timeout=30)
                    assert result.get("passed"), result
                    args = dict(action="launch", project_path=str(app), main_class="example.App",
                                ready_port=port, jdwp_port=reserve_local_port(), timeout=30)
                    launch = await call_workflow(session, "java_application", args)
                    assert launch.get("ok"), launch
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                        assert response.read() == b"A"
                    pom.write_text(pom.read_text().replace(prop, ""))
                    restored = await run(session, root, ["example.ReadyTest"], timeout=30)
                    assert restored["failed_count"] == 1 and restored["compiled_source_count"] == 0, restored
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(exercise)
