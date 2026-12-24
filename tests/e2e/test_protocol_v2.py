"""Public V2 contract over real stdio. Verify effects, not just status strings."""

import os
import sys
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest
from java_support import REPOSITORY_ROOT, require_real_mcp_java_e2e, reserve_local_port
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_public_protocol(tmp_path, system):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA8_HOME" if system == "maven" else "JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("requires project JDK")
    root, _, _, source, port = project_fixture(tmp_path, system, False)
    project = dict(project_path=str(root))
    host_java = os.environ.get("JOLINK_TEST_JAVA17_HOME") or java
    app_java = os.environ.get("JOLINK_TEST_JAVA8_HOME") or java
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "jolink_runtime.transport.stdio"],
        cwd=REPOSITORY_ROOT,
        env={
            **os.environ,
            "JAVA_HOME": host_java,
            "PATH": str(Path(host_java) / "bin") + os.pathsep + os.environ["PATH"],
            "MAVEN_ARGS": "--offline",
            "GRADLE_ARGS": "--offline",
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "LOCALAPPDATA": str(tmp_path / "cache"),
        },
    )

    def body():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
            return reply.read()

    async def scenario():
        for reopen in (False, True):
            async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
                await client.initialize()
                names = {t.name for t in (await client.list_tools()).tools}
                assert {"java_run_tests", "java_start_app", "java_apply_changes"} <= names
                assert not {"java_application", "java_fast_test"} & names

                async def call(name, **kw):
                    result = await client.call_tool(name, kw)
                    assert result.structuredContent, result.content
                    return result.structuredContent

                async def finish(result):
                    with anyio.fail_after(180):
                        while action := result.get("next_action"):
                            assert action["tool"] == "java_status"
                            await anyio.sleep(0.25)
                            result = await call("java_status", **action["arguments"])
                    return result

                if reopen:
                    conf = await call("java_project_config", **project, detail=True)
                    assert conf["config"]["ready_port"] == port, conf
                    assert conf["config"]["launch_name"] == "Preparation"
                    assert "build_jdk_home" not in conf["config"]
                    assert (await call("java_logs", source="test"))["ok"] is False
                    assert conf["config"]["app_jdk_home"] == str(Path(app_java).resolve())
                    await call(
                        "java_project_config",
                        **project,
                        scope="session",
                        main_class="demo.Other",
                        ready_port=8181,
                    )
                    await call("java_project_config", **project, reset=["ready_port", "app_jdk_home"])
                    session = await call("java_project_config", **project)
                    assert session["config"] == {"main_class": "demo.Other", "ready_port": 8181}
                    await call("java_project_config", **project, scope="session", reset=["all"])
                    saved = await call("java_project_config", **project)
                    assert saved["config"] == {"launch_name": "Preparation"}, saved
                    continue
                settings = await call(
                    "java_project_config", **project, scope="session", build_jdk_home=java
                )
                assert settings["ok"], settings
                test_args = dict(**project, tests=["example.ReadyTest"])
                first = await call("java_run_tests", **test_args, wait_seconds=0)
                assert first.get("next_action", {}).get("arguments") == {
                    "test_run_id": first.get("test_run_id")
                }, first
                passed = await finish(first)
                assert passed.get("passed"), passed
                assert "environment" not in passed
                detail = await call("java_status", test_run_id=passed["test_run_id"], detail=True)
                assert detail["config"]["build_jdk_home"] == str(Path(java).resolve()), detail
                logs = await call("java_logs", source="test")
                assert logs.get("test_run_id") == passed["test_run_id"], logs
                assert (await call("java_logs", source="test", test_run_id="test_unknown"))[
                    "error_code"
                ] == "TEST_RUN_NOT_FOUND"
                options = await call(
                    "java_project_config", **project, app_jdk_home=app_java, ready_port=port
                )
                assert options["ok"], options
                started = await finish(
                    await call(
                        "java_start_app",
                        **project,
                        launch_name="Preparation",
                        launch_options={"jdwp_port": reserve_local_port()},
                    )
                )
                assert started.get("startup_state") == "ready", started
                assert body() == b"A"
                processes = await call("java_list_processes", filter=str(started["pid"]), detail=True)
                assert processes["source"] in ("jps", "ps"), processes
                target = next(row for row in processes["processes"] if row["pid"] == started["pid"])
                expected = 8 if app_java == os.environ.get("JOLINK_TEST_JAVA8_HOME") else 17
                assert target["runtime"] == f"Java {expected}", processes
                assert "jvm_args" not in target
                breakpoint = await call(
                    "java_debugger", action="set_breakpoint", class_name="example.App", line=4
                )
                assert breakpoint["ok"], breakpoint
                armed = await call("java_debugger", action="wait_event", wait_mode="arm")
                assert armed["status"] == "armed", armed
                busy = await call("java_debugger", action="list_breakpoints")
                assert busy["error_code"] == "ACTIVE_WAITER_EXISTS", busy
                assert "java_debugger(action='cleanup')" in busy["suggested_next_step"]
                assert (await call("java_debugger", action="cleanup"))["ok"]
                wrong = await call("java_stop_app", project_path=str(tmp_path))
                assert not wrong["ok"] and body() == b"A", wrong
                source.write_text(source.read_text().replace("(char)s.read()", "(char)(s.read()+1)"))
                failed = await finish(await call("java_run_tests", **test_args))
                assert failed["ok"] and failed.get("passed") is False and failed["failures"], failed
                assert "next_action" not in failed
                summary = (await call("java_status"))["test"]
                hint = summary["next_action"]
                assert hint == {
                    "tool": "java_status",
                    "arguments": {"test_run_id": failed["test_run_id"]},
                }
                retained = await call("java_status", **hint["arguments"])
                assert retained["failures"] == failed["failures"] and "next_action" not in retained
                assert body() == b"A"
                update = await finish(await call("java_apply_changes", **project))
                assert update.get("applied") and body() == b"B", update
                assert update["pid"] == started["pid"], update
                unchanged = await finish(await call("java_apply_changes"))
                assert unchanged["status"] == "no_changes" and not unchanged["applied"], unchanged
                restarted = await finish(await call("java_restart_app", wait_seconds=0))
                assert restarted.get("pid") != started["pid"] and restarted["ok"], restarted
                assert body() == b"B"
                assert (await call("java_stop_app", **project))["ok"]

    anyio.run(scenario)
