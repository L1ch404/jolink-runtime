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
                    assert "suggested_next_step" not in await call("java_fast_test", action="result", test_run_id=failed["test_run_id"])
                    verify(failed["diagnostic"], "probe", failed["test_run_id"], "unavailable-test-lib")
                    app = await call("java_application", **launch)
                    assert not app["ok"], app
                    assert "suggested_next_step" not in app and "suggested_next_step" not in app["launch_error"]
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
                    assert assertion["ok"] and not assertion["passed"]
                    action = assertion["next_action"]
                    assert action["arguments"] == {"action": "result", "test_run_id": assertion["test_run_id"]}
                    detail = await call(action["tool"], **action["arguments"])
                    assert detail["failed_tests"] and "suggested_next_step" not in detail
                    failure = detail["failed_tests"][0]
                    assert failure["exception"] == "org.junit.ComparisonFailure"
                    assert "wrong" in failure["message"] and "ReadyTest.resource" in failure["trace"]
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
                    before = (await status())["pid"]
                    refused = await call("java_application", action="restart", project_path=str(tmp_path))
                    assert refused["error_code"] == "INVALID_ARGUMENT" and refused["argument"] == "project_path"
                    assert (await status())["pid"] == before
                    assert all(p.read_bytes() == saved for p, saved in files.items())
                    assert set(cache.rglob("summary.json")) == {p for p in files if p.name == "summary.json"}

                    # A bad line is a correctable request. The application stays live; it is
                    # not a JDWP transport failure and should not create another archive.
                    invalid = await call("java_debugger", action="breakpoint", bp_action="set",
                                         class_pattern="example.App", line=9999)
                    assert invalid["error_code"] == "NO_EXECUTABLE_LOCATION_AT_LINE", invalid
                    assert invalid["diagnostic"]["category"] == "request"
                    assert "possible_causes" not in invalid and "suggested_next_step" not in invalid
                    assert invalid["nearby_locations"] == [] and invalid["line"] == 9999
                    assert invalid["matched_class"] == "example.App" and invalid["source_file"] == "App.java"
                    assert "diagnostic_file" not in invalid["diagnostic"]
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
                        assert reply.read() == b"B"
                    source.write_text(source.read_text().replace('return "B";', 'return "C";')
                                      .replace("class App {", "class App { public static int added;"))
                    updated = await call("java_application", action="restart", timeout=30,
                                         project_path=str(root / "src" / ".."))
                    assert updated["restart_reason"] == "HOT_SWAP_REJECTED" and updated["applied"], updated
                    assert updated["jdwp_error_name"] == "SCHEMA_CHANGE_NOT_IMPLEMENTED"
                    assert "SCHEMA_CHANGE_NOT_IMPLEMENTED" in json.dumps(updated)[:1500]
                    assert updated["previous_startup_ms"] > 0
                    assert "diagnostic" not in updated
                    fallback = json.loads(Path(updated["fallback_file"]).read_text(encoding="utf-8"))
                    assert fallback["outcome"] == "recovered" and fallback["operation_id"] == updated["reload_id"]
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
                        assert reply.read() == b"C"
                    # Only change the method list; the added field remains present.
                    baseline = source.read_text()
                    for method, value, number, name in (
                        ("public static int extra(){return 1;}", "D", 63, "ADD_METHOD_NOT_IMPLEMENTED"),
                        ("", "E", 67, "DELETE_METHOD_NOT_IMPLEMENTED"),
                    ):
                        source.write_text(baseline.replace("class App {", "class App { " + method)
                                          .replace('return "C";', f'return "{value}";'))
                        change = await call("java_application", action="restart", project_path=str(root))
                        assert change["applied"] and change["jdwp_error_code"] == number, change
                        assert change["jdwp_error_name"] == name and change["apply_method"] == "restart"
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
                            assert reply.read() == value.encode()
                finally:
                    config.write_text(valid)
                    source.write_text(original)
                    test.write_text(suite)
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
@pytest.mark.parametrize("timeout", [30, 0], ids=["sync", "background"])
def test_rejected_hotswap_then_jvm_crash_keeps_launch_evidence(tmp_path, system, timeout):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("Set JOLINK_TEST_JAVA17_HOME")
    root, _, _, source, port = project_fixture(tmp_path, system, False)
    original = source.read_text()
    cache = tmp_path / "cache"
    env = dict(os.environ, JAVA_HOME=home, XDG_CACHE_HOME=str(cache), LOCALAPPDATA=str(cache),
               MAVEN_ARGS="--offline", GRADLE_ARGS="--offline")
    common = dict(project_path=str(root), build_java_home=home, java_home=home)

    async def scenario():
        with (tmp_path / "stderr.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                try:
                    assert (await call("java_fast_test", **common, tests=["example.ReadyTest"]))["passed"]
                    app = await call("java_application", **common, action="launch", main_class="example.App",
                                     ready_port=port, jdwp_port=reserve_local_port())
                    assert app["startup_state"] == "ready", app
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
                        assert reply.read() == b"A"
                    source.write_text(original.replace("class App {", "class App { public static int added;")
                        .replace("  com.sun.net.httpserver.HttpServer s=",
                                 '  if(args.length == 0) throw new IllegalStateException("replacement-crashed");\n'
                                 '  com.sun.net.httpserver.HttpServer s='))
                    submitted = (await session.call_tool("java_application",
                        dict(action="restart", timeout=timeout, project_path=str(root)))).structuredContent
                    if not timeout:
                        assert submitted["status"] == "restart_started", submitted
                    else:
                        prefix = json.dumps(submitted)[:1500]
                        assert "SCHEMA_CHANGE_NOT_IMPLEMENTED" in prefix and "replacement-crashed" in prefix
                    with anyio.fail_after(100):
                        while True:
                            state = await call("java_status", action="status")
                            last = state.get("last_reload") or {}
                            if last.get("reload_id") == submitted["reload_id"] and last.get("stage") == "failed":
                                break
                            await anyio.sleep(.2)
                    full = await call("java_status", action="status", details=True)
                    diagnostic = full["launch_error"]["diagnostic"]
                    assert diagnostic["stage"] == "app_launch" and "replacement-crashed" in diagnostic["first_error"]
                    assert last["diagnostic"] == state["launch_error"]["diagnostic"]
                    for result in (last, full["last_reload"], *([submitted] if timeout else [])):
                        assert result["error_code"] == "JVM_START_FAILED" and result["applied"] is False
                        assert result["restart_reason"] == "HOT_SWAP_REJECTED" and result["jdwp_error_code"]
                        assert result["jdwp_error_name"] == "SCHEMA_CHANGE_NOT_IMPLEMENTED"
                        assert "schema" in result["jdwp_error_reason"]
                        primary = result.get("diagnostic") or result["launch_error"]["diagnostic"]
                        assert primary["diagnostic_file"] == diagnostic["diagnostic_file"]
                    path = Path(diagnostic["diagnostic_file"])
                    report = json.loads(path.read_text(encoding="utf-8"))
                    assert report["operation_id"] == state["attempt_id"] and report["error_code"] == "JVM_START_FAILED"
                    assert "replacement-crashed" in (path.parent / "application.log").read_text(encoding="utf-8")
                    assert list(cache.rglob("summary.json")) == [path]
                finally:
                    source.write_text(original)
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_worker_override_is_distinct_from_project_jdks(tmp_path, system):
    require_real_mcp_java_e2e()
    java8, java17 = (os.getenv(f"JOLINK_TEST_JAVA{v}_HOME") for v in (8, 17))
    if not java8 or not java17:
        pytest.skip("Set JOLINK_TEST_JAVA8_HOME and JOLINK_TEST_JAVA17_HOME")
    root, _, _, _, port = project_fixture(tmp_path, system, False)
    cache = tmp_path / "cache"
    env = dict(os.environ, JAVA_HOME=java17, XDG_CACHE_HOME=str(cache), LOCALAPPDATA=str(cache),
               MAVEN_ARGS="--offline", GRADLE_ARGS="--offline")
    common = dict(project_path=str(root), java_home=java17, build_java_home=java17)

    async def scenario():
        with (tmp_path / "stderr.log").open("w") as log:
            for override in (java8, ""):
                async with open_mcp_session(log, environment=dict(env, JOLINK_WORKER_JAVA_HOME=override)) as session:
                    try:
                        tested = await call_workflow(session, "java_fast_test", dict(common, tests=["example.ReadyTest"]))
                        app = await call_workflow(session, "java_application", dict(common, action="launch",
                            main_class="example.App", ready_port=port, jdwp_port=reserve_local_port()))
                        if override:
                            for result in (tested, app["launch_error"]):
                                assert result["error_code"] == "JDT_WORKER_JDK_IDENTITY_MISMATCH", result
                                d = result["diagnostic"]
                                assert d["environment"]["build_jdk"]["major"] == 17
                                worker = d["environment"]["worker_java"]
                                assert worker["source"] == "JOLINK_WORKER_JAVA_HOME"
                                assert worker["major"] == 8 < worker["required_minimum"]
                                assert "Unset JOLINK_WORKER_JAVA_HOME" in d["suggested_next_step"]
                                assert "build_java_home" in d["suggested_next_step"]
                                archived = json.loads(Path(d["diagnostic_file"]).read_text(encoding="utf-8"))
                                assert archived["diagnostic"]["environment"] == {"worker_java": worker}
                            assert not tested["diagnostic"]["environment"]["test_jvm"]["started"]
                            continue
                        assert tested["passed"] and app["startup_state"] == "ready"
                        restart = await call_workflow(session, "java_application",
                            dict(action="restart", project_path=str(root), hotswap=False))
                        assert restart["applied"] and restart["compiled_source_count"] == 0
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
                            assert reply.read() == b"A"
                    finally:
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
