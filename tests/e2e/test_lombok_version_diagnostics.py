"""Keep legacy project annotations, run only the Worker-managed agent."""
import os
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_managed_lombok_version_in_test_launch_and_restart(tmp_path, system):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_FAST_TEST_JAVA11_HOME")
    if not home:
        pytest.skip("JDK 11 is required for the original project configuration")
    root, _, config, source, port = project_fixture(tmp_path, system, False)
    old_version, new_version = "1.18.12", "1.18.48"
    jars = {v: Path.home()/f".m2/repository/org/projectlombok/lombok/{v}/lombok-{v}.jar" for v in (old_version,new_version)}
    if not all(p.is_file() for p in jars.values()):
        pytest.skip("cached Lombok artifacts required")
    source.write_text(source.read_text().replace("Character.toString((char)s.read())", 'Payload.builder().value("A").build().toBuilder().build().getValue()'))
    (source.parent/"Payload.java").write_text("package example; @lombok.Value @lombok.Builder(toBuilder=true) public class Payload { String value; }")
    if system == "maven":
        text = config.read_text().replace("<dependencies>", '<dependencies><dependency><groupId>org.projectlombok</groupId><artifactId>lombok</artifactId><version>VERSION</version><scope>provided</scope></dependency>')
        def configure(version): config.write_text(text.replace("VERSION", version))
    else:
        text = config.read_text()
        def configure(version):
            jar = jars[version].as_posix()
            config.write_text(text+f"\ndependencies {{ compileOnly files('{jar}'); annotationProcessor files('{jar}') }}\n")
    configure(old_version)
    env = {**os.environ,"JAVA_HOME":home,"PATH":home+"/bin"+os.pathsep+os.environ["PATH"],
           "XDG_CACHE_HOME":str(tmp_path/"cache"),"MAVEN_ARGS":"--offline","GRADLE_ARGS":"--offline"}
    if os.name == "nt": env["LOCALAPPDATA"]=env["XDG_CACHE_HOME"]
    common=dict(project_path=str(root),java_home=home,build_java_home=home,timeout=30)
    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/",timeout=5) as response:
            return response.read().decode()

    async def scenario():
        with (tmp_path/"mcp.log").open("w") as log:
            async with open_mcp_session(log,environment=env) as session:
                async def call(tool,**args):
                    return await call_workflow(session,tool,args,tmp_path/"calls.jsonl")

                async def check(version):
                    result = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                    assert result.get("passed") and "compile_details" not in result, result
                    detail = await call("java_fast_test", action="result", test_run_id=result["test_run_id"])
                    assert_agent(detail, version)
                    return result

                def assert_agent(payload, version):
                    details = payload["compile_details"]
                    assert details["backend"] == "jdt"
                    info = details["lombok"]
                    assert info["project_versions"] == [version]
                    assert info["agent_version"] == new_version
                    assert ("warning" in info) == (version != new_version)

                try:
                    await check(old_version)
                    assert (await check(old_version))["compiled_source_count"] == 0
                    result = await call("java_application", **common, action="launch", main_class="example.App",
                                        ready_port=port, jdwp_port=reserve_local_port())
                    assert result.get("ok") and http() == "A" and "compile_details" not in result, result
                    assert_agent(await call("java_status",action="status",details=True), old_version)
                    assert "compile_details" not in await call("java_status",action="status")
                    for version in (new_version, old_version):
                        configure(version)
                        await check(version)
                        restarted = await call("java_application",action="restart",hotswap=False,timeout=30)
                        assert restarted.get("ok") and http()=="A", restarted
                        assert_agent(await call("java_status",action="status",details=True), version)
                finally:
                    await session.call_tool("java_application",{"action":"stop"})
    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_test_only_lombok_does_not_change_launch(tmp_path, system):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_FAST_TEST_JAVA11_HOME")
    jar = Path.home() / ".m2/repository/org/projectlombok/lombok/1.18.20/lombok-1.18.20.jar"
    if not home or not jar.is_file():
        pytest.skip("requires JDK 11 and cached Lombok 1.18.20")
    root, _, config, _, port = project_fixture(tmp_path, system, False)
    if system == "maven":
        config.write_text(config.read_text().replace("<dependencies>", """<dependencies><dependency>
<groupId>org.projectlombok</groupId><artifactId>lombok</artifactId><version>1.18.20</version><scope>test</scope></dependency>"""))
    else:
        config.write_text(config.read_text() + f"""
dependencies {{ testCompileOnly files('{jar.as_posix()}'); testAnnotationProcessor files('{jar.as_posix()}') }}
""")
    (root / "src/test/java/example/ReadyTest.java").write_text("""package example;
public class ReadyTest {
 @lombok.Builder(toBuilder=false) static class Bean {String name;}
 @org.junit.Test public void test() throws Exception {
  org.junit.Assert.assertEquals("A",Bean.builder().name(App.value()).build().name);
 }
}""")
    env = dict(os.environ, JAVA_HOME=home, PATH=home+"/bin"+os.pathsep+os.environ["PATH"],
               XDG_CACHE_HOME=str(tmp_path/"cache"), MAVEN_ARGS="--offline", GRADLE_ARGS="--offline")
    args = dict(project_path=str(root), java_home=home, build_java_home=home, timeout=30)

    async def scenario():
        with (tmp_path/"mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                result = await call_workflow(session, "java_fast_test", dict(args, tests=["example.ReadyTest"]))
                assert result.get("passed"), result
                detail = await call_workflow(session, "java_fast_test", dict(action="result", test_run_id=result["test_run_id"]))
                assert detail["compile_details"]["lombok"]["project_versions"] == ["1.18.20"]
                try:
                    launch = await call_workflow(session, "java_application", dict(args, action="launch",
                        main_class="example.App", ready_port=port, jdwp_port=reserve_local_port()))
                    assert launch.get("startup_state") == "ready", launch
                    status = await call_workflow(session, "java_status", dict(action="status", details=True))
                    assert status["fast_update"]["strategy"] == "jdt_incremental"
                    assert "lombok" not in status.get("compile_details", {})
                finally:
                    await session.call_tool("java_application", {"action": "stop"})
    anyio.run(scenario)
