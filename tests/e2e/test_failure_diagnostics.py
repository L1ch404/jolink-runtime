"""Actual stdio MCP, offline builds and JVMs. A status read must never consume a failure."""
import json
import os
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_diagnostic_lifecycle(tmp_path, system):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("Set JOLINK_TEST_JAVA17_HOME")
    root, _, config, source, port = project_fixture(tmp_path, system, False)
    cache = tmp_path / "cache"
    env = dict(os.environ, JAVA_HOME=home, XDG_CACHE_HOME=str(cache), LOCALAPPDATA=str(cache),
               MAVEN_ARGS="--offline", GRADLE_ARGS="--offline")
    test = root / "src/test/java/example/ReadyTest.java"
    original, suite, valid = source.read_text(), test.read_text(), config.read_text()
    missing = (valid.replace("<dependencies>", "<dependencies><dependency><groupId>example</groupId>"
               "<artifactId>unavailable-test-lib</artifactId><version>1</version></dependency>", 1)
               if system == "maven" else valid + "\ndependencies { implementation 'example:unavailable-test-lib:1' }\n")
    common = dict(project_path=str(root), build_java_home=home, java_home=home)
    selection = dict(common, tests=["example.ReadyTest"])
    launch = dict(common, action="launch", main_class="example.App", ready_port=port,
                  jdwp_port=reserve_local_port())
    files = {}

    def verify(diagnostic, stage, owner, marker=None):
        assert diagnostic["stage"] == stage, diagnostic
        path = Path(diagnostic["diagnostic_file"])
        assert path not in files
        files[path] = path.read_bytes()
        doc = json.loads(files[path])
        assert doc["operation_id"] == owner and doc["outcome"] == "failed", doc
        for name in doc["logs"]:
            log = path.parent / name
            files[log] = log.read_bytes()
        if marker:
            assert marker in str(diagnostic), diagnostic
        assert all(b"private-value" not in value for value in files.values())
        return doc

    async def scenario():
        with (tmp_path / "stderr.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def status(**args):
                    return await call("java_status", action="status", **args)

                async def wait(check):
                    with anyio.fail_after(120):
                        while True:
                            payload = await status()
                            if check(payload):
                                return payload
                            await anyio.sleep(.25)

                try:
                    config.write_text(missing)
                    failed = await call("java_fast_test", **selection)
                    assert not failed.get("passed"), failed
                    verify(failed["diagnostic"], "probe", failed["test_run_id"], "unavailable-test-lib")
                    app = await call("java_application", **launch)
                    assert not app["ok"], app
                    verify(app["launch_error"]["diagnostic"], "probe", app["attempt_id"], "unavailable-test-lib")
                    config.write_text(valid)
                    test.write_text(suite.replace("org.junit.Assert.assertEquals",
                        'System.err.println("Authorization: Bearer private-value");'
                        'System.err.println("runner-stopping");System.exit(23);org.junit.Assert.assertEquals'))
                    submit = (await session.call_tool("java_fast_test", dict(selection, timeout=0))).structuredContent
                    key = submit["test_run_id"]
                    latest = await wait(lambda r: r["fast_test"].get("test_run_id") == key
                                        and r["fast_test"].get("status") == "failed")
                    item = latest["fast_test"]
                    assert item["diagnostic"] == (await status())["fast_test"]["diagnostic"]
                    detail = await call("java_fast_test", action="result", test_run_id=key)
                    assert detail["return_code"] == 23, detail
                    verify(detail["diagnostic"], "test_runner", key, "runner-stopping")
                    assert "private-value" not in str(detail["diagnostic"])
                    test.write_text(suite.replace("App.value()", '"wrong"'))
                    assertion = await call("java_fast_test", **selection)
                    assert assertion["failed_count"] == 1 and "diagnostic" not in assertion, assertion
                    test.write_text(suite)
                    assert (await call("java_fast_test", **selection))["passed"]
                    assert "diagnostic" not in (await status())["fast_test"]

                    # Throw before binding the port, so even a fast port check cannot observe success.
                    crash = original.replace("  com.sun.net.httpserver.HttpServer s=",
                        '  if(args.length == 0) throw new IllegalStateException("app-stopping");\n'
                        '  com.sun.net.httpserver.HttpServer s=')
                    source.write_text(crash)
                    app = await call("java_application", **launch)
                    assert not app["ok"], app
                    verify(app["launch_error"]["diagnostic"], "app_launch", app["attempt_id"], "app-stopping")
                    source.write_text(original)
                    assert (await call("java_application", **launch))["startup_state"] == "ready"
                    source.write_text(crash)
                    submitted = (await session.call_tool("java_application",
                        dict(action="restart", hotswap=False, timeout=0))).structuredContent
                    latest = await wait(lambda r: (r.get("last_reload") or {}).get("stage") == "failed")
                    restart = latest["last_reload"]
                    assert restart["reload_id"] == submitted["reload_id"]
                    assert restart["diagnostic"] == (await status())["last_reload"]["diagnostic"]
                    verify(restart["diagnostic"], "app_launch", latest["attempt_id"], "app-stopping")
                    source.write_text(original)
                    assert (await call("java_application", **launch))["startup_state"] == "ready"
                    source.write_text(original.replace("return Character.toString((char)s.read());", 'return "B";'))
                    assert (await call("java_application", action="restart", hotswap=False))["applied"]
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
                        assert reply.read() == b"B"
                    assert "diagnostic" not in (await status())["last_reload"]
                    assert all(p.read_bytes() == saved for p, saved in files.items())
                    assert set(cache.rglob("summary.json")) == {p for p in files if p.name == "summary.json"}
                finally:
                    config.write_text(valid)
                    source.write_text(original)
                    test.write_text(suite)
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.skipif(os.name == "nt", reason="POSIX worker launcher fixture")
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_worker_crash_before_ready_survives_workspace_cleanup(tmp_path, system):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    real = os.environ.get("JOLINK_TEST_JAVA21_HOME")
    if not home or not real:
        pytest.skip("JDKs 17 and 21 required")
    root, _, _, _, port = project_fixture(tmp_path, system, False)
    worker = tmp_path / "worker/bin/java"
    worker.parent.mkdir(parents=True)
    worker.write_text("""#!/bin/sh
if [ "$1" = "-XshowSettings:properties" ]; then
    exec "$JOLINK_TEST_JAVA21_HOME/bin/java" "$@"
fi
echo 'worker-launch-stopped' >&2
exit 31
""")
    worker.chmod(0o755)
    env = dict(os.environ, JAVA_HOME=home, JOLINK_WORKER_JAVA_HOME=str(worker.parent.parent),
               XDG_CACHE_HOME=str(tmp_path / "cache"), MAVEN_ARGS="--offline", GRADLE_ARGS="--offline")
    common = dict(project_path=str(root), build_java_home=home, java_home=home)

    async def scenario():
        with (tmp_path / "stderr.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                for name, options in (
                    ("java_fast_test", dict(tests=["example.ReadyTest"])),
                    ("java_application", dict(action="launch", main_class="example.App", ready_port=port,
                                              jdwp_port=reserve_local_port())),
                ):
                    result = await call_workflow(session, name, dict(common, **options), tmp_path / "calls.jsonl")
                    diagnostic = result.get("launch_error", result)["diagnostic"]
                    assert diagnostic["stage"] == "worker" and "worker-launch-stopped" in str(diagnostic)
                    archive = Path(diagnostic["diagnostic_file"]).parent
                    assert "worker-launch-stopped" in (archive / "worker.stderr.log").read_text()

    anyio.run(scenario)
