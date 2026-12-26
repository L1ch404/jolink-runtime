"""Real stdio MCP: keep a runner reading the compiler's bin until released."""

import json
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, reserve_local_port
from test_build_configuration_mcp import project_fixture
from test_java_compile import environment


pytestmark = pytest.mark.mcp_java_e2e


@pytest.mark.parametrize("system", ["maven", "gradle"])
@pytest.mark.parametrize("action", [
    "start", "apply", "restart", "stop_start", "stop_apply", "stop_restart", "shutdown",
])
def test_wait_for_test_workspace(tmp_path, system, action):
    env = environment(tmp_path)
    temp = tmp_path / "temp"
    temp.mkdir()
    env.update(TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
    root, _, _, source, port = project_fixture(tmp_path, system, False)
    release = tmp_path / "release"
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text("""package example;
public class ReadyTest {
    @org.junit.Test public void slow() throws Exception {
        System.out.println("runner-live");
        System.out.flush();
        java.io.File release = new java.io.File(RELEASE);
        while (!release.exists()) Thread.sleep(50);
        org.junit.Assert.assertEquals("A", App.value());
    }
    @org.junit.Test public void updated() throws Exception {
        org.junit.Assert.assertEquals("B", App.value());
    }
}""".replace("RELEASE", json.dumps(str(release))))
    args = {"project_path": str(root)}
    launch = dict(args, main_class="example.App", ready_port=port,
                  launch_options={"jdwp_port": reserve_local_port()})
    log = tmp_path / "mcp.log"

    def body():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
            return reply.read()

    def counts():
        text = log.read_text()
        return tuple(text.count(event) for event in
                     ("jdt.worker.ready", "jdt.build.started", "jdt.main.published"))

    def edit():
        source.write_text(source.read_text().replace("(char)s.read()", "(char)(s.read()+1)"))

    async def exercise(client):
        async def call(name, **kwargs):
            return (await client.call_tool(name, kwargs)).structuredContent

        operation = action.removeprefix("stop_")
        updating = operation in ("apply", "restart")
        if updating:
            started = await call_workflow(client, "java_start_app", launch)
            assert started["ok"] and body() == b"A", started
        test_id = (await call("java_run_tests", **args, tests=["example.ReadyTest#slow"],
                              wait_seconds=0))["test_run_id"]
        with anyio.fail_after(90):
            while "runner-live" not in (await call("java_logs", source="test", test_run_id=test_id)).get("output", ""):
                await anyio.sleep(0.1)
        baseline = counts()
        assert baseline[0] == 1
        if updating:
            published, = temp.glob("jolink-main-*/*/example/App.class")
            original = published.read_bytes()
            edit()
            tool = "java_apply_changes" if operation == "apply" else "java_restart_app"
        else:
            tool = "java_start_app"
        messages = []

        async def receive(step, total, message):
            messages.append((step, message))

        options = args if updating else launch
        immediate = action.startswith("stop_") or action == "shutdown"
        if immediate:
            options = dict(options, wait_seconds=0)
        with anyio.fail_after(25):
            initial = (await client.call_tool(tool, options, progress_callback=receive)).structuredContent
        query = initial["next_action"]["arguments"]
        if not immediate:
            assert initial["waiting_for"] == {"test_run_id": test_id}, initial
            assert any("another build or test" in text for _, text in messages), messages
            assert "sleep" not in initial["suggested_next_step"].lower()

        with anyio.fail_after(60):
            while True:
                state = await call("java_status", **query, wait_seconds=0)
                assert state["status"] == ("updating" if updating else "starting"), state
                if state.get("stage") == "waiting_for_workspace":
                    break
                await anyio.sleep(0.1)
        assert state["waiting_for"] == {"test_run_id": test_id}, state
        general = await call("java_status")
        wait = general["active_operation" if updating else "app"]
        assert wait["stage"] == state["stage"] and wait["waiting_for"] == state["waiting_for"]
        assert counts() == baseline
        if action == "shutdown":
            return  # Disconnect stdio while both operations are still live.

        # A follow-up by ID must keep waiting past the initial grace period,
        # without blocking control calls or reusing the first progress token.
        result = []
        messages.clear()

        async def wait_by_id():
            result.append((await client.call_tool("java_status", dict(query, detail=True),
                                                  progress_callback=receive)).structuredContent)

        with anyio.fail_after(30):
            async with anyio.create_task_group() as group:
                group.start_soon(wait_by_id)
                await anyio.sleep(2.3)
                assert not result and len(messages) == 1 and "another build or test" in messages[0][1], messages
                with anyio.fail_after(4):
                    if action.startswith("stop_"):
                        stopped = await call("java_stop_app", **args)
                        assert stopped["ok"] and not stopped["running"], stopped
                    assert (await call("java_status", test_run_id=test_id, wait_seconds=0))["status"] == "running"
                if not action.startswith("stop_"):
                    release.touch()
        ready, = result
        assert "waiting_for" not in ready, ready
        if action.startswith("stop_"):
            if updating:
                assert ready.get("error_code") == "RELOAD_CANCELLED", ready
            else:
                assert ready["status"] == "cancelled", ready
            release.touch()
        finished = await call_workflow(client, "java_status", {"test_run_id": test_id})
        assert finished["passed"], finished
        if action.startswith("stop_"):
            assert counts() == baseline
            if updating:
                assert published.read_bytes() == original
            return

        if updating:
            assert ready["applied"] and ready["compiled"] == 1 and body() == b"B", ready
            assert (ready["pid"] == started["pid"]) == (operation == "apply"), ready
            assert counts() == (1, baseline[1] + 1, baseline[2] + 1)
            await call("java_stop_app", **args)
            return
        assert ready["startup_state"] == "ready" and body() == b"A", ready
        assert ready["environment"]["workspace_reason"] == "shared_main"
        assert counts() == (1, baseline[1], 1)
        edit()
        tested = await call_workflow(client, "java_run_tests", dict(args, tests=["example.ReadyTest#updated"]))
        assert tested["passed"] and tested["compiled"] == 1 and body() == b"A", tested
        applied = await call_workflow(client, "java_apply_changes", args)
        assert applied["compiled"] == 0 and applied["pid"] == ready["pid"] and body() == b"B", applied
        restarted = await call_workflow(client, "java_restart_app", args)
        assert restarted["compiled"] == 0 and restarted["pid"] != ready["pid"] and body() == b"B", restarted
        assert counts()[:2] == (1, baseline[1] + 1)
        await call("java_stop_app", **args)
        stopped = await call("java_status", attempt_id=restarted["attempt_id"])
        assert stopped["ok"] and stopped["status"] == "stopped" and not stopped["running"], stopped

    async def scenario():
        with log.open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as client:
                try:
                    await exercise(client)
                except BaseException:
                    release.touch()
                    raise
        if action == "shutdown":
            assert counts() == (1, 1, 0)
            assert not list(temp.glob("jolink-main-*"))

    anyio.run(scenario)


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_launch_waits_for_compile_and_scans_edits_afterwards(tmp_path, monkeypatch, system):
    import test_processor_auxiliary_inputs as auxiliary

    # Pause a real annotation processor after JDT has mirrored the original
    # sources. The app must see the edit made after its own request arrived.
    release = tmp_path / "release"
    entered = tmp_path / "entered"
    gate = f"""
    Files.createFile(Paths.get({json.dumps(str(entered))}));
    while (!Files.exists(Paths.get({json.dumps(str(release))}))) Thread.sleep(50);
    """
    monkeypatch.setattr(auxiliary, "PROCESSOR", auxiliary.PROCESSOR.replace(
        "String value = new String", gate + "String value = new String"))
    root, env, _, *_ = auxiliary._fixture(tmp_path, system)
    args = {"project_path": str(root), "wait_seconds": 0}
    port = reserve_local_port()
    log = tmp_path / "mcp.log"

    async def scenario():
        with log.open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as client:
                submitted = (await client.call_tool("java_compile", args)).structuredContent
                try:
                    with anyio.fail_after(60):
                        while not entered.exists():
                            await anyio.sleep(.1)
                        progress = []

                        async def receive(step, total, message):
                            progress.append((step, total, message))

                        pending = (await client.call_tool("java_status", {
                            "compile_id": submitted["compile_id"], "wait_seconds": 1.6,
                        }, progress_callback=receive)).structuredContent
                        assert pending["status"] == "running", pending
                        assert progress == [(2, 2, "Compiling Java code")], progress
                        assert "sleep" not in pending["suggested_next_step"].lower()
                        first = (await client.call_tool("java_start_app", dict(
                            args, main_class="example.App", ready_port=port,
                            launch_options={"jdwp_port": reserve_local_port(), "app_args": [str(port)]}))).structuredContent
                        query = {"attempt_id": first["attempt_id"]}
                        while True:
                            state = (await client.call_tool("java_status", dict(query, wait_seconds=0))).structuredContent
                            assert state["status"] == "starting", state
                            if state.get("stage") == "waiting_for_workspace":
                                break
                            await anyio.sleep(.1)
                    assert state["waiting_for"] == {"compile_id": submitted["compile_id"]}, state
                    source = root / "src/main/java/example/App.java"
                    source.write_text(source.read_text().replace("Input.value()", '(Input.value() + "-new")'))
                finally:
                    release.touch()
                built = await call_workflow(client, "java_status", {"compile_id": submitted["compile_id"]})
                assert built["ok"], built
                ready = await call_workflow(client, "java_status", query)
                assert ready["startup_state"] == "ready", ready
                assert "waiting_for" not in ready
                assert auxiliary._http(port) == "alpha-new"
                assert log.read_text().count("jdt.worker.ready") == 1
                await client.call_tool("java_stop_app", {})

    anyio.run(scenario)
