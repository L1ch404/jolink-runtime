"""A missing Worker agent must not persist as a project backend decision."""
from java_support import fixture_call
import json
import sys
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from java_support import REPOSITORY_ROOT, call_workflow, reserve_local_port
from test_lombok_configuration import _environment, _project, _write


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_agent_unavailable_retries_jdt_on_next_request(tmp_path, system):
    env, java, lombok = _environment(tmp_path)
    project = _project(tmp_path, system, lombok)
    port = reserve_local_port()
    _write(project / "src/main/java/example/Main.java", """package example;
@lombok.Getter public class Main {
  private final String value = "ok";
  public static void main(String[] args) throws Exception {
    com.sun.net.httpserver.HttpServer server=com.sun.net.httpserver.HttpServer.create(
      new java.net.InetSocketAddress("127.0.0.1", Integer.parseInt(args[0])), 0);
    server.createContext("/",e->{byte[] b=new Main().getValue().getBytes("UTF-8");
      e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});
    server.start();
  }
}""")
    _write(project / "src/test/java/example/AgentTest.java", """package example;
public class AgentTest {
  @org.junit.Test public void check() {org.junit.Assert.assertEquals("ok",new Main().getValue());}
}""")
    # Isolate just the download in this child. The actual Probe, JDT, native
    # compilers, test runner and application JVM all run normally.
    jar = tmp_path / "worker/lombok.jar"
    script = f"""
from pathlib import Path
from jolink_runtime.launch import lombok_agent as agent
from jolink_runtime.transport.stdio import main
agent.agent_path = lambda: Path({str(jar)!r})
def offline(*a, **kw): raise OSError("offline for test")
agent.download_file = offline
main()
"""
    params = StdioServerParameters(command=sys.executable, args=["-c", script], cwd=REPOSITORY_ROOT, env=env)
    common = dict(project_path=str(project), java_home=str(java), build_java_home=str(java), timeout=30)

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as log:
            async with stdio_client(params, errlog=log) as (rd, wr), ClientSession(rd, wr) as session:
                await session.initialize()
                for restored in (False, True):
                    if restored:
                        jar.write_bytes(lombok.read_bytes())
                    result = await call_workflow(session, "tests", dict(common, tests=["example.AgentTest"]))
                    assert result.get("passed"), result
                    detail = await call_workflow(session, "tests", dict(action="result", test_run_id=result["test_run_id"]))
                    try:
                        launched = await call_workflow(session, "app", dict(common, action="launch",
                            main_class="example.Main", app_args=[str(port)], ready_port=port, jdwp_port=reserve_local_port()))
                        assert launched.get("startup_state") == "ready", launched
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                            assert response.read() == b"ok"
                        status = await call_workflow(session, "java_status", dict(action="status", details=True))
                        for observation in (detail, status["app"]):
                            info = observation
                            if restored:
                                assert info["environment"]["backend"] == "jdt" and "jdt_failure" not in info
                                assert "fallback_file" not in info
                            else:
                                assert info["environment"]["backend"] == system + "_native"
                                assert info["jdt_failure"]["error_code"] == "LOMBOK_AGENT_UNAVAILABLE"
                                archive = json.loads(Path(info["fallback_file"]).read_text(encoding="utf-8"))
                                assert archive["error_code"] == "LOMBOK_AGENT_UNAVAILABLE"
                                assert archive["outcome"] == "recovered"
                        # Only the two real Lombok builds own archives, not the optional warmup or recovery.
                        assert len(list((tmp_path / "cache").rglob("summary.json"))) == 2
                    finally:
                        await fixture_call(session, "app", {"action": "stop"})
    anyio.run(scenario)
