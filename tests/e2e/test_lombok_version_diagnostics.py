"""Incompatible Lombok reports the actual artifact without changing dependencies."""
import os
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_incompatible_lombok_version_in_test_launch_and_restart(tmp_path, system):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_FAST_TEST_JAVA11_HOME")
    if not home:
        pytest.skip("JDK 11 is required for the original project configuration")
    root, _, config, source, port = project_fixture(tmp_path, system, False)
    bad_version, good_version = "1.18.12", "1.18.48"
    jars = {v: Path.home()/f".m2/repository/org/projectlombok/lombok/{v}/lombok-{v}.jar" for v in (bad_version,good_version)}
    if not all(p.is_file() for p in jars.values()):
        pytest.skip("cached Lombok artifacts required")
    source.write_text(source.read_text().replace("Character.toString((char)s.read())", 'new Payload("A").getValue()'))
    (source.parent/"Payload.java").write_text("package example; @lombok.Value public class Payload { String value; }")
    if system == "maven":
        text = config.read_text().replace("<dependencies>", '<dependencies><dependency><groupId>org.projectlombok</groupId><artifactId>lombok</artifactId><version>VERSION</version><scope>provided</scope></dependency>')
        def configure(version): config.write_text(text.replace("VERSION", version))
    else:
        text = config.read_text()
        def configure(version):
            jar = jars[version].as_posix()
            config.write_text(text+f"\ndependencies {{ compileOnly files('{jar}'); annotationProcessor files('{jar}') }}\n")
    configure(bad_version)
    env = {**os.environ,"JAVA_HOME":home,"PATH":home+"/bin"+os.pathsep+os.environ["PATH"],
           "XDG_CACHE_HOME":str(tmp_path/"cache"),"MAVEN_ARGS":"--offline","GRADLE_ARGS":"--offline"}
    if os.name == "nt": env["LOCALAPPDATA"]=env["XDG_CACHE_HOME"]
    common=dict(project_path=str(root),java_home=home,build_java_home=home,timeout=30)
    def incompatible(result):
        assert result.get("ok") is False, result
        error = result.get("launch_error") or result
        assert error.get("error_code") == "LOMBOK_JDT_INCOMPATIBLE", result
        assert error["lombok_artifacts"] == [{"path": str(jars[bad_version]), "version": bad_version, "version_source": "manifest:Lombok-Version"}], result
    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/",timeout=5) as response:
            return response.read().decode()
    async def scenario():
        with (tmp_path/"mcp.log").open("w") as log:
            async with open_mcp_session(log,environment=env) as session:
                async def call(tool,**args): return await call_workflow(session,tool,args,tmp_path/"calls.jsonl")
                try:
                    incompatible(await call("java_fast_test",**common,tests=["example.ReadyTest"]))
                    incompatible(await call("java_application",**common,action="launch",main_class="example.App",ready_port=port,jdwp_port=reserve_local_port()))
                    configure(good_version)
                    result=await call("java_fast_test",**common,tests=["example.ReadyTest"])
                    assert result.get("passed"),result
                    result=await call("java_application",**common,action="launch",main_class="example.App",ready_port=port,jdwp_port=reserve_local_port())
                    assert result.get("ok") and http()=="A",result
                    configure(bad_version)
                    incompatible(await call("java_application",action="restart",hotswap=False,timeout=30))
                    configure(good_version)
                    result=await call("java_application",action="restart",hotswap=False,timeout=30)
                    assert result.get("ok") and http()=="A",result
                finally:
                    await call("java_application",action="stop")
    anyio.run(scenario)
