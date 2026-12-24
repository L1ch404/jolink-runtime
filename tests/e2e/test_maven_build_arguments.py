"""Maven CLI-only changes must refresh the model but not discard good bytecode."""
from java_support import fixture_call
import os
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("variable", ["MAVEN_ARGS", "MAVEN_OPTS"])
def test_maven_argument_change_reaches_both_cached_entry_points(tmp_path, variable):
    require_real_mcp_java_e2e()
    java = os.getenv("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    root, app, pom, _, port = project_fixture(tmp_path, "maven", True)
    common = dict(project_path=str(app), java_home=java, build_java_home=java, timeout=30)
    if variable == "MAVEN_ARGS":
        # Older Maven does not read MAVEN_ARGS. Use a known supporting distribution.
        home = os.getenv("JOLINK_TEST_MAVEN3911_HOME")
        if not home:
            pytest.skip("set JOLINK_TEST_MAVEN3911_HOME")
        common["maven_home"] = home
    else:
        # POM properties take precedence over Maven JVM properties.
        pom.write_text(pom.read_text().replace("<resource.folder>resourcesA</resource.folder><expected>A</expected>", ""))
    test = app / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace("org.junit.Assert", 'System.out.println("RESOURCE:" + App.value()); org.junit.Assert'))
    cache = tmp_path / "cache"

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def scenario():
        for cycle, value in enumerate(("A", "B", "B")):
            env = dict(os.environ, JAVA_HOME=java, MAVEN_ARGS="-o", XDG_CACHE_HOME=str(cache))
            env[variable] = ("-o " if variable == "MAVEN_ARGS" else "") + f"-Dexpected={value} -Dresource.folder=resources{value}"
            if os.name == "nt":
                env["LOCALAPPDATA"] = str(cache)
            with (tmp_path / f"mcp-{cycle}.log").open("w") as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def call(tool, **args):
                        return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")
                    try:
                        result = await call("tests", **common, tests=["example.ReadyTest"])
                        assert result.get("passed"), result
                        detail = await call("tests", action="result", test_run_id=result["test_run_id"])
                        assert "RESOURCE:" + value in detail["output"], detail
                        launched = await call("app", **common, action="launch", main_class="example.App",
                                              ready_port=port, jdwp_port=reserve_local_port())
                        assert launched.get("startup_state") == "ready", launched
                        assert http() == value
                        assert launched.get("environment",{}).get("probe_cache_reused") is (cycle == 2)
                        restarted = await call("app", action="restart", hotswap=False, timeout=30)
                        assert restarted.get("applied") and http() == value
                        if cycle:
                            assert result["compiled"] == 0
                            assert launched["environment"]["workspace_reused"] and launched.get("environment", {}).get("build_kind") is None
                    finally:
                        await fixture_call(session, "app", {"action": "stop"})

    anyio.run(scenario)
