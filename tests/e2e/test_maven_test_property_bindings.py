"""Maven parameter properties must reach the real Runner, not the application JVM."""
import json
import os
from pathlib import Path
import subprocess
from urllib.request import ProxyHandler, build_opener
import xml.etree.ElementTree as ET
import zipfile

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, reserve_local_port
from test_build_configuration_mcp import project_fixture
from test_test_execution_config import environment, native_tests, run


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("kind", ["surefire", "failsafe"])
@pytest.mark.parametrize("binding", ["property", "plugin", "execution"])
def test_maven_property_bindings_reach_runner_and_preserve_application(tmp_path, kind, binding):
    env = environment(tmp_path)
    home = Path(env["JAVA_HOME"])
    root, _, pom, source, port = project_fixture(tmp_path, "maven", False)
    agent = tmp_path / "agent with spaces"
    agent.mkdir()
    (agent / "ProbeAgent.java").write_text('''public class ProbeAgent {
 public static void premain(String args) {System.setProperty("probe.agent", "loaded");}
 public static String value(){return "classpath";}
}''')
    subprocess.run([str(home/"bin/javac"), "--release", "8", str(agent/"ProbeAgent.java")], check=True)
    jar = agent / "probe.jar"
    with zipfile.ZipFile(jar, "w") as bundle:
        bundle.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nPremain-Class: ProbeAgent\n\n")
        bundle.write(agent/"ProbeAgent.class", "ProbeAgent.class")
    xml = ET.parse(pom)
    props = xml.getroot().find("{*}properties")
    arg = f'-javaagent:"{jar}" -Dprobe.value=from-property @{{late.args}}'
    for name, value in {"argLine": arg, "late.args": '-Dprobe.late="two words"',
                        "excludedGroups": "slow", "maven.test.additionalClasspath": str(jar)}.items():
        ET.SubElement(props, name).text = value
    plugins = xml.getroot().find("./{*}build/{*}plugins")
    plugin = next(p for p in plugins if p.findtext("{*}artifactId") == "maven-surefire-plugin")
    plugin.find("{*}artifactId").text = "maven-"+kind+"-plugin"
    plugin.find("{*}version").text = "3.5.2" if kind == "surefire" else "3.2.5"
    config = plugin.find("{*}configuration")
    if binding != "property": ET.SubElement(config, "argLine").text = arg.replace("from-property", "from-plugin")
    execution = ET.SubElement(ET.SubElement(plugin, "executions"), "execution")
    execution_id = "default-test" if kind == "surefire" else "integration"
    ET.SubElement(execution, "id").text = execution_id
    ET.SubElement(ET.SubElement(execution, "goals"), "goal").text = "test" if kind == "surefire" else "integration-test"
    if binding == "execution":
        ET.SubElement(ET.SubElement(execution, "configuration"), "argLine").text = arg.replace("from-property", "from-execution")
    dependencies = xml.getroot().find("{*}dependencies")
    for dependency in list(dependencies): dependencies.remove(dependency)
    dependency = ET.SubElement(dependencies, "dependency")
    for name, value in {"groupId":"org.junit.jupiter", "artifactId":"junit-jupiter", "version":"5.11.4", "scope":"test"}.items():
        ET.SubElement(dependency, name).text = value
    xml.write(pom, encoding="utf-8")
    expected = tmp_path / "expected.txt"
    expected.write_text("A")
    cls = "BindingTest" if kind == "surefire" else "BindingIT"
    (root/"src/test/java/example/ReadyTest.java").unlink()
    (root/f"src/test/java/example/{cls}.java").write_text('''package example;
public class CLASS {
 @org.junit.jupiter.api.Test public void verify() throws Exception {
  org.junit.jupiter.api.Assertions.assertEquals("from-BINDING",System.getProperty("probe.value"));
  org.junit.jupiter.api.Assertions.assertEquals("loaded",System.getProperty("probe.agent"));
  org.junit.jupiter.api.Assertions.assertEquals("two words",System.getProperty("probe.late"));
  org.junit.jupiter.api.Assertions.assertEquals("classpath",Class.forName("ProbeAgent").getMethod("value").invoke(null));
  org.junit.jupiter.api.Assertions.assertEquals(new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(EXPECTED)),"UTF-8"),App.value());
 }
 @org.junit.jupiter.api.Tag("slow") @org.junit.jupiter.api.Test public void excluded(){org.junit.jupiter.api.Assertions.fail("must be excluded");}
}'''.replace("CLASS",cls).replace("BINDING",binding).replace("EXPECTED",json.dumps(str(expected))))
    source.write_text(source.read_text().replace("public static void main(String[] args) throws Exception {",
        'public static void main(String[] args) throws Exception { if(System.getProperty("probe.agent")!=null)throw new AssertionError("test agent leaked into application");'))
    native_tests(root, env, ["test"] if kind == "surefire" else ["test-compile", "failsafe:integration-test@integration", "failsafe:verify@integration"],
                 [f"-D{'test' if kind=='surefire' else 'it.test'}=example.{cls}"])
    reports = list((root / ("target/surefire-reports" if kind == "surefire" else "target/failsafe-reports")).glob("TEST-*.xml"))
    assert len(reports) == 1 and ET.parse(reports[0]).getroot().get("tests") == "1"

    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/",timeout=5) as response:
            return response.read().decode()

    async def scenario():
        for reopened in (False, True):
            with (tmp_path/f"mcp-{reopened}.log").open("w") as log:
                async with open_mcp_session(log,environment=env) as session:
                    async def check():
                        value = await run(session,root,[f"example.{cls}"],java_home=str(home),build_java_home=str(home))
                        assert value.get("passed") and value["tests"]==1, value
                        return value
                    try:
                        await check()
                        warm = await check()
                        assert warm["compiled_source_count"] == 0 and "bootstrap_ms" not in warm
                        launch = await call_workflow(session,"java_application",dict(action="launch",project_path=str(root),
                            main_class="example.App",java_home=str(home),build_java_home=str(home),ready_port=port,jdwp_port=reserve_local_port()))
                        assert launch.get("ok") and http()==("B" if reopened else "A"), launch
                        if not reopened:
                            source.write_text(source.read_text().replace("return Character.toString((char)s.read());",'return "B";'))
                            expected.write_text("B")
                            await check()
                            assert http()=="A"
                            restart = await call_workflow(session,"java_application",dict(action="restart",timeout=30))
                            assert restart.get("ok") and http()=="B",restart
                        restart = await call_workflow(session,"java_application",dict(action="restart",hotswap=False,timeout=30))
                        assert restart.get("ok") and http()=="B",restart
                    finally:
                        await session.call_tool("java_application",{"action":"stop"})
    anyio.run(scenario)
