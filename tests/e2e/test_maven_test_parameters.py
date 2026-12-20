"""Check the actual test JVM, classpath transport and per-execution dependencies."""
import os
import shutil
from xml.sax.saxutils import escape

import anyio
import pytest

from java_support import open_mcp_session, temporary_stderr
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import environment, native_tests, run


@pytest.mark.mcp_java_e2e
def test_toolchains_and_runner_paths_are_per_execution_and_survive_reopen(tmp_path):
    env = environment(tmp_path)
    java8 = os.getenv("JOLINK_TEST_JAVA8_HOME")
    if not java8:
        pytest.skip("JDK 8 and 17 required")
    root, _, pom, _, _ = project_fixture(tmp_path, "maven", False)
    shutil.rmtree(root / ".idea")
    (root / ".mvn").mkdir(exist_ok=True)
    (root / ".mvn/maven.config").write_text("-t\nchains.xml\n-Droute=command\n")
    chains = root / "chains.xml"
    configured = f"""<toolchains>
<toolchain><type>jdk</type><provides><vendor>unit</vendor><version>1.8</version></provides>
<configuration><jdkHome>{escape(java8)}</jdkHome></configuration></toolchain>
<toolchain><type>jdk</type><provides><vendor>it</vendor><version>17</version></provides>
<configuration><jdkHome>{escape(env['JAVA_HOME'])}</jdkHome></configuration></toolchain></toolchains>"""
    chains.write_text(configured)
    pom.write_text(pom.read_text().replace("<version>3.2.5</version>", "<version>3.5.4</version>")
                   .replace("<systemPropertyVariables>", """
<classesDirectory>${project.build.outputDirectory}</classesDirectory>
<testClassesDirectory>${project.build.testOutputDirectory}</testClassesDirectory>
<promoteUserPropertiesToSystemProperties>false</promoteUserPropertiesToSystemProperties>
<jdkToolchain><version>1.8</version><vendor>unit</vendor></jdkToolchain>
<useManifestOnlyJar>false</useManifestOnlyJar>
<additionalClasspathDependencies><additionalClasspathDependency>
  <groupId>commons-lang</groupId><artifactId>commons-lang</artifactId><version>2.6</version>
</additionalClasspathDependency></additionalClasspathDependencies>
<systemPropertyVariables><route>pom</route>""").replace("</plugins>", """
<plugin><artifactId>maven-failsafe-plugin</artifactId><version>3.2.5</version>
<executions><execution><id>integration</id><goals><goal>integration-test</goal></goals>
<configuration><jdkToolchain><version>17</version><vendor>it</vendor></jdkToolchain>
<useManifestOnlyJar>true</useManifestOnlyJar><systemPropertyVariables><route>pom</route></systemPropertyVariables>
</configuration></execution></executions>
</plugin></plugins>"""))
    tests = root / "src/test/java/example"
    for name in ("ToolTest", "ToolIT"):
        (tests / f"{name}.java").write_text("""package example;
public class NAME {
 @org.junit.Test public void check() throws Exception {
  boolean extra = getClass().getResource("/org/apache/commons/lang/StringUtils.class") != null;
  org.junit.Assert.assertEquals(EXTRA, extra);
  org.junit.Assert.assertEquals(EXTRA ? "pom" : "command", System.getProperty("route"));
  org.junit.Assert.assertNull(System.getProperty("jolink.probe.outputDirectory"));
  java.nio.file.Files.write(java.nio.file.Paths.get("NAME.result"),
     (System.getProperty("java.specification.version") + ":" +
      System.getProperty("sun.java.command").split(" ")[0]).getBytes("UTF-8"));
 }
}""".replace("NAME", name).replace("EXTRA", str(name == "ToolTest").lower()))

    def observed(name):
        return (root / (name + ".result")).read_text()

    native_tests(root, env, ["test-compile", "surefire:test@default-test"], ["-Dtest=example.ToolTest"])
    native_tests(root, env, ["failsafe:integration-test@integration", "failsafe:verify@integration"],
                 ["-Dit.test=example.ToolIT"])
    assert observed("ToolTest").startswith("1.8:") and observed("ToolIT").startswith("17:")
    shutil.rmtree(root / "target")
    for name in ("ToolTest", "ToolIT"):
        (root / (name + ".result")).unlink()

    async def scenario():
        for reopen in (False, True):
            with temporary_stderr() as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def check(*classes, **options):
                        return await run(session, root, ["example." + name for name in classes],
                                         build_java_home=env["JAVA_HOME"], **options)
                    both = await check("ToolTest", "ToolIT")
                    assert both.get("passed_count") == 2, both
                    assert (both["compiled_source_count"] == 0) == reopen
                    assert observed("ToolTest").startswith("1.8:net.jolink.runtime.test.TestRunner")
                    assert observed("ToolIT").startswith("17:") and "fast-test-pathing.jar" in observed("ToolIT")
                    if not reopen:
                        continue
                    chains.write_text(configured.replace("<vendor>unit</vendor>", "<vendor>missing</vendor>"))
                    assert (await check("ToolIT"))["passed"]
                    assert (await check("ToolTest"))["error_code"] == "TEST_JDK_TOOLCHAIN_UNAVAILABLE"
                    override = await check("ToolTest", java_home=env["JAVA_HOME"])
                    assert override["passed"] and observed("ToolTest").startswith("17:")
                    chains.write_text(configured)
                    assert (await check("ToolTest"))["passed"] and observed("ToolTest").startswith("1.8:")

    anyio.run(scenario)
