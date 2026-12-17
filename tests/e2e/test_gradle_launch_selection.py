"""Real Java application selection: resolving the wrong JavaExec is itself a failure."""
import os
from urllib.request import ProxyHandler, build_opener

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("policy", [
    "maintenance", "wrong-run", "lazy", "ambiguous", "disabled", "missing-output",
    "application", "other-entry", "custom",
])
def test_javaexec_is_selected_by_entry_point(tmp_path, policy):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    root, _, config, source, port = project_fixture(tmp_path, "gradle", False)
    env = dict(os.environ, JAVA_HOME=java, GRADLE_ARGS="--offline", XDG_CACHE_HOME=str(tmp_path / "cache"))
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    (root / "only").mkdir()
    (root / "only" / "entry.txt").write_text("selected")
    poison = """files({ throw new GradleException('resolved unrelated classpath') })"""
    extra = "sourceSets.main.runtimeClasspath + files('only')"

    def task(name, main="'example.App'", cp=poison, enabled=True):
        return f"""
tasks.register('{name}', JavaExec) {{
    mainClass = {main}
    classpath = {cp}
    enabled = {str(enabled).lower()}
    doFirst {{ throw new GradleException('joLink must not execute the task') }}
}}
"""

    cases = {
        "maintenance": task("prepareDataset", "'tools.Generate'"),
        "wrong-run": task("run", "'tools.Generate'"),
        "lazy": task("resolve", "providers.provider { throw new GradleException('queried dynamic entry') }"),
        "ambiguous": task("one") + task("two"),
        "disabled": task("disabledExec", enabled=False),
        "missing-output": task("unrelated", cp="files('only')"),
        "application": "apply plugin: 'application'\napplication { mainClass = 'example.App' }\n"
                       "run { classpath += files('only') }\n" + task("alternative"),
        "other-entry": "apply plugin: 'application'\napplication { mainClass = 'tools.Other' }\n"
                       "run { classpath = " + poison + " }\n",
        "custom": task("run", "'tools.Other'") + task("desktop", cp=extra),
    }
    config.write_text(config.read_text() + cases[policy])
    original = source.read_text().replace(
        "byte[] b=value().getBytes",
        'byte[] b=(value()+":v1:"+(App.class.getResource("/entry.txt")!=null)).getBytes')
    source.write_text(original)
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace("App.value());",
        'App.value());org.junit.Assert.assertNull(App.class.getResource("/entry.txt"));'))
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)
    selected = str(policy in ("application", "custom")).lower()

    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/", timeout=5) as r:
            return r.read().decode()

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                try:
                    result = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                    assert result.get("passed_count") == 1, result
                    started = await call("java_application", action="launch", **common, main_class="example.App",
                                         jdwp_port=reserve_local_port(), ready_port=port)
                    assert started.get("startup_state") == "ready", started
                    assert http() == f"A:v1:{selected}"
                    source.write_text(original.replace(":v1:", ":v2:"))
                    changed = await call("java_application", action="restart", hotswap=False, timeout=30)
                    assert changed.get("startup_state") == "ready", changed
                    assert http() == f"A:v2:{selected}"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)
