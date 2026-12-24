"""A successful Java command is not a failed service (real MCP/JVMs)."""

from java_support import fixture_call
import json
import os
import subprocess
from pathlib import Path

import anyio
import pytest
from java_support import open_mcp_session, temporary_stderr, reserve_local_port
from test_application_java_home import setup
from test_build_configuration_mcp import project_fixture

JAVA = """package example;
public class App {
 public static String value() { return "one"; }
 public static void main(String[] args) throws Exception {
  if (args.length>0 && args[0].equals("slow")) Thread.sleep(4000);
  System.out.println("command="+value());
  if (args.length>0 && args[0].equals("fail")) System.exit(7);
 }
}"""


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("mode", ["direct", "jar", "maven", "gradle"])
def test_completed_command_crosses_launch_test_restart_and_failure(tmp_path, mode):
    homes, env = setup(tmp_path)
    root, app, _, source, _ = project_fixture(tmp_path, "gradle" if mode == "gradle" else "maven", False)
    source.write_text(JAVA)
    test = app / "src/test/java/example/ReadyTest.java"
    test.write_text('package example; public class ReadyTest {@org.junit.Test public void check(){org.junit.Assert.assertEquals("one",App.value());}}')
    env["GRADLE_ARGS"] = "--offline"
    env["JOLINK_LOG_LEVEL"] = "INFO"
    direct = tmp_path / "direct"
    direct.mkdir()
    def compile_direct():
        subprocess.run([str(Path(homes[8]) / "bin/javac"), "-d", str(direct), str(source)], check=True)
        if mode == "jar":
            subprocess.run([str(Path(homes[8]) / "bin/jar"), "cfe", str(tmp_path / "command.jar"),
                            "example.App", "-C", str(direct), "."], check=True)
    compile_direct()
    base = dict(project_path=str(app), build_system=mode, java_home=homes[8], build_java_home=homes[8])
    if mode == "direct":
        base = dict(classpath=str(direct), java_home=homes[8])
    elif mode == "jar":
        base = dict(jar_path=str(tmp_path / "command.jar"), java_home=homes[8])
    async def run():
        with temporary_stderr() as err, (tmp_path / "calls.jsonl").open("w") as evidence:
            async with open_mcp_session(err, environment=env) as client:
                async def call(tool, **args):
                    reply = dict((await fixture_call(client, tool, args)).structuredContent)
                    evidence.write(json.dumps([tool, args, reply])+"\n"); evidence.flush()
                    return reply
                async def appcall(**args):
                    result = await call("app", **args)
                    with anyio.fail_after(180):
                        while result.get("ok") and result.get("launch_phase") not in {"completed", "failed", "runtime_active"} and result.get("status") not in {"completed", "failed", "unverified"}:
                            await anyio.sleep(.2)
                            result = (await call("java_status", action="status", details=True))["app"]
                    return result
                async def testcall():
                    result = await call("tests", **base, tests=["example.ReadyTest"], timeout=30)
                    with anyio.fail_after(180):
                        while result.get("status") in {"starting", "bootstrapping", "compiling", "running"}:
                            await anyio.sleep(.2)
                            result = await call("tests", action="result", test_run_id=result["test_run_id"])
                    assert result["passed"], result
                if mode not in {"direct", "jar"}: await testcall()
                request = dict(action="launch", **base, main_class="example.App", jdwp_port=reserve_local_port(), timeout=30)
                if mode == "jar": request.pop("main_class")
                first = await appcall(**request)
                assert first["ok"] and first["status"] == "completed" and first["exit_code"] == 0, first
                assert not first["running"] and first["startup_state"] != "ready", first
                assert "command=one" in first.get("output", ""), first
                status = await call("java_status", action="status")
                assert status["app"]["exit_code"] == 0 and not status["app"]["running"], status
                source.write_text(JAVA.replace('"one"', '"two"'))
                test.write_text(test.read_text().replace('"one"', '"two"'))
                if mode in {"direct", "jar"}: compile_direct()
                else: await testcall()
                second = await appcall(action="restart", hotswap=False, timeout=30)
                assert second["ok"] and second["status"] == "completed", second
                assert "command=two" in second.get("output", ""), second
                # Fresh launch after completion and exit after the JDWP stability window.
                await appcall(**{**request, "app_args": ["slow"]})
                await anyio.sleep(4)
                status = await call("java_status", action="status", details=True)
                assert status["app"].get("status") == "completed" and status["app"].get("exit_code") == 0, status
                assert status["app"].get("startup_state") == "completed", status
                background = await appcall(**{**request, "timeout": 0})
                assert background.get("status") == "completed" and background.get("exit_code") == 0, background
                bad = await appcall(**{**request, "app_args": ["fail"]})
                assert not bad["ok"] and bad.get("exit_code", bad.get("launch_error", {}).get("exit_code")) == 7, bad
                required = await appcall(**{**request, "ready_port": reserve_local_port()})
                assert not required["ok"], required
                assert required.get("status") != "completed", required
                await call("app", action="stop")
    anyio.run(run)
