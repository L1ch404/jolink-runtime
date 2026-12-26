"""Read native progress/total from real Maven and Gradle requests."""
from urllib.request import urlopen

import anyio
import pytest

from java_support import open_mcp_session, reserve_local_port
from test_build_configuration_mcp import project_fixture
from test_java_compile import environment


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_workflow_progress(tmp_path, system):
    env = environment(tmp_path)
    root, _, _, source, port = project_fixture(tmp_path, system, False)
    source.write_text(source.read_text().replace("  com.sun.net", "  Thread.sleep(1800); com.sun.net"))
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace("org.junit.Assert", "Thread.sleep(1800); org.junit.Assert"))

    def body():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
            return reply.read()

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as client:
                async def call(name, **options):
                    updates = []

                    async def notify(step, total, message):
                        updates.append((step, total, message))

                    result = (await client.call_tool(name, {"project_path": str(root), **options},
                                                     progress_callback=notify)).structuredContent
                    print(system, name, updates)
                    assert result["ok"], result
                    assert all(a[0] < b[0] for a, b in zip(updates, updates[1:]))
                    return result, updates

                tested, steps = await call("java_run_tests", tests=["example.ReadyTest"])
                assert tested["passed"], tested
                assert steps == [(1, 2, "Preparing and compiling Java code"), (2, 2, "Running tests")]
                started, steps = await call("java_start_app", main_class="example.App", ready_port=port,
                                            launch_options={"jdwp_port": reserve_local_port()})
                try:
                    assert started["status"] == "ready" and body() == b"A", started
                    assert steps[-1] == (3, 3, "Starting the application")
                    assert all(total == 3 for _, total, _ in steps)
                    source.write_text(source.read_text().replace("(char)s.read()", "(char)(s.read()+1)"))
                    built, _ = await call("java_compile")
                    assert built["compiled"] == 1 and body() == b"A", built
                    updated, _ = await call("java_apply_changes")
                    assert updated["compiled"] == 0 and updated["pid"] == started["pid"] and body() == b"B", updated
                    restarted, steps = await call("java_restart_app")
                    assert restarted["pid"] != started["pid"] and body() == b"B", restarted
                    assert steps[-1] == (2, 2, "Restarting the application"), steps
                finally:
                    await client.call_tool("java_stop_app", {})

    anyio.run(scenario)
