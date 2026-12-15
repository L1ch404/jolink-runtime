"""A package need not start directly below the physical test source root."""

import os
import shutil

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port, temporary_stderr
from test_build_configuration_mcp import project_fixture
from test_review_model_cache import response


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_mapped_test_selector_reuses_live_and_saved_world(tmp_path, system):
    require_real_mcp_java_e2e()
    root, _, config, main, port = project_fixture(tmp_path, system, False)
    counter = tmp_path / "probe-invocations"
    if system == "maven":
        config.write_text(config.read_text().replace("<build>", "<build><testSourceDirectory>src/test</testSourceDirectory>"))
        mvn = shutil.which("mvn.cmd" if os.name == "nt" else "mvn")
        if not mvn:
            pytest.skip("Maven is required")
        wrapper = root / ("mvnw.cmd" if os.name == "nt" else "mvnw")
        wrapper.write_text(f'@echo off\r\necho probe>>"{counter}"\r\ncall "{mvn}" %*\r\n' if os.name == "nt"
                           else f'#!/bin/sh\necho probe >> "{counter}"\nexec "{mvn}" "$@"\n')
        wrapper.chmod(0o755)
    else:
        config.write_text(config.read_text() + f"file('{counter.as_posix()}').append('probe\\n')\n")

    skew = root / "src/test/java/arbitrary/extra/CaseTest.java"
    skew.parent.mkdir(parents=True)
    skew.write_text('''package checks;
public class CaseTest {
    @org.junit.Test public void value() throws Exception {
        org.junit.Assert.assertEquals("A", example.App.value());
    }
}''')
    env = {**os.environ, "MAVEN_ARGS": "--offline", "GRADLE_ARGS": "--offline",
           "XDG_CACHE_HOME": str(tmp_path / "cache")}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]

    async def scenario():
        for reopened in (False, True):
            with temporary_stderr() as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def run(*tests):
                        return await call_workflow(session, "java_fast_test", dict(project_path=str(root), tests=list(tests)))

                    selected = "checks.CaseTest#value"
                    if reopened:
                        result = await run(selected)
                        assert result.get("passed") and result["compiled_source_count"] == 0, result
                        assert counter.read_bytes() == after_updates
                        continue

                    # Gradle's cold task selection uses an ordinary class in the same SourceSet.
                    cold = await run(selected if system == "maven" else "example.ReadyTest")
                    assert cold.get("passed"), cold
                    before = counter.read_bytes()
                    warm = await run(selected, "example.ReadyTest")
                    assert warm.get("passed") and warm["tests"] == 2 and warm["compiled_source_count"] == 0, warm
                    assert counter.read_bytes() == before
                    try:
                        launch = await call_workflow(session, "java_application", dict(
                            action="launch", project_path=str(root), launch_name="Preparation",
                            ready_port=port, jdwp_port=reserve_local_port()))
                        assert launch.get("startup_state") == "ready", launch
                        assert response(port) == "A"
                        after_launch = counter.read_bytes()
                        main.write_text(main.read_text().replace("return Character.toString((char)s.read());", 'return "B";'))
                        failed = await run(selected)
                        assert failed.get("failed_count") == 1, failed
                        skew.write_text(skew.read_text().replace('"A"', '"B"'))
                        changed = await run(selected)
                        assert changed.get("passed") and changed["compiled_source_count"] == 1, changed
                        assert counter.read_bytes() == after_launch
                        assert response(port) == "A"
                        restart = await call_workflow(session, "java_application", dict(action="restart", hotswap=False))
                        assert restart.get("startup_state") == "ready", restart
                        assert response(port) == "B"
                        after_updates = counter.read_bytes()
                    finally:
                        await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario)
