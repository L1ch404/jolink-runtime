"""Run a real inline mock with dynamic attach disabled; never instrument the application."""

from java_support import fixture_call
import os
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_mockito_agent_is_test_only(tmp_path, system):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    root, _, config, source, port = project_fixture(tmp_path, system, False)
    text = config.read_text()
    if system == "maven":
        agent = "mockito-core-5.17.0.jar"
        config.write_text(text.replace("</dependencies>", """
<dependency><groupId>org.mockito</groupId><artifactId>mockito-core</artifactId>
<version>5.17.0</version><scope>test</scope></dependency></dependencies>"""))
    else:
        # Older inline Mockito relies on the separate Byte Buddy agent.
        agent = "byte-buddy-agent-1.14.10.jar"
        repo = Path.home() / ".m2/repository"
        jars = [repo / path for path in (
            "org/mockito/mockito-core/5.8.0/mockito-core-5.8.0.jar",
            "net/bytebuddy/byte-buddy/1.14.10/byte-buddy-1.14.10.jar",
            "net/bytebuddy/byte-buddy-agent/1.14.10/" + agent,
            "org/objenesis/objenesis/3.3/objenesis-3.3.jar",
        )]
        if not all(p.is_file() for p in jars):
            pytest.skip("pre-cache the Mockito 5.8.0 runtime dependencies")
        files = ", ".join(f"'{p.as_posix()}'" for p in jars)
        config.write_text(text + f"dependencies {{ testImplementation files({files}) }}\n")

    source.write_text(source.read_text().replace("public static String value()", """
 public static boolean hasTestAgent() {
  return java.lang.management.ManagementFactory.getRuntimeMXBean().getInputArguments().stream()
   .anyMatch(s -> s.startsWith("-javaagent:") && (s.contains("mockito") || s.contains("byte-buddy")));
 }
 public static String value()""").replace("byte[] b=value()", 'byte[] b=(hasTestAgent()?"leaked":value())'))
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text("""package example;
public class ReadyTest {
 static final class Payload { final String value() { return "real"; } }
 @org.junit.Test public void inlineMock() throws Exception {
  java.util.List<String> args = java.lang.management.ManagementFactory.getRuntimeMXBean().getInputArguments();
  org.junit.Assert.assertTrue(args.contains("-XX:+DisableAttachMechanism"));
  org.junit.Assert.assertEquals(1, args.stream().filter(s -> s.startsWith("-javaagent:") && s.endsWith("AGENT")).count());
  Payload mock = org.mockito.Mockito.mock(Payload.class);
  org.mockito.Mockito.when(mock.value()).thenReturn("mocked");
  org.junit.Assert.assertEquals("mocked", mock.value());
 }
}""".replace("AGENT", agent))
    env = {**os.environ, "JAVA_HOME": java, "MAVEN_ARGS": "--offline", "GRADLE_ARGS": "--offline",
           "JAVA_TOOL_OPTIONS": "-XX:+DisableAttachMechanism", "XDG_CACHE_HOME": str(tmp_path / "cache")}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)

    async def run():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                try:
                    for action in ("launch", "restart"):
                        check = await call("tests", **common, tests=["example.ReadyTest"])
                        assert check.get("passed") and check["tests"] == 1, check
                        params = dict(common, main_class="example.App", ready_port=port,
                                      jdwp_port=reserve_local_port()) if action == "launch" else dict(hotswap=False)
                        app = await call("app", action=action, **params)
                        assert app.get("ok"), app
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                            assert response.read() == b"A"
                finally:
                    await fixture_call(session, "app", {"action": "stop"})

    anyio.run(run)
