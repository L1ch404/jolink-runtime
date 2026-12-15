"""A package need not start directly below the physical test source root."""

import os
import shutil

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port, temporary_stderr
from test_build_configuration_mcp import project_fixture
from test_review_model_cache import response


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("multi", [False, True])
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_mapped_test_selector_reuses_live_and_saved_world(tmp_path, system, multi):
    require_real_mcp_java_e2e()
    root, app, config, main, port = project_fixture(tmp_path, system, multi)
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
        if multi:
            (root / "settings.gradle").write_text("rootProject.name='selection'\ninclude 'app', 'lib'\n")
            (root / "lib").mkdir()
            (root / "lib/build.gradle").write_text("plugins { id 'java' }")
            config.rename(app / "build.gradle")
            config = app / "build.gradle"
        config.write_text(config.read_text() + f"file('{counter.as_posix()}').append('probe\\n')\n")

    moved = app / "src/main/java/some/folder/App.java"
    moved.parent.mkdir(parents=True)
    main.rename(moved)
    main = moved
    if multi:
        # The conventional physical match is a decoy. Only app declares the requested packages.
        for scope, package, name in (("main", "example", "App"), ("test", "checks", "CaseTest")):
            other = root / f"lib/src/{scope}/java/{package}/{name}.java"
            other.parent.mkdir(parents=True, exist_ok=True)
            other.write_text(f"/* package {package}; */ package unrelated; public class {name} {{}}")

    skew = app / "src/test/java/arbitrary/extra/CaseTest.java"
    skew.parent.mkdir(parents=True)
    skew.write_text('''/* package unrelated; */ package /* comment */ checks;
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
                    launch_args = dict(action="launch", project_path=str(root), main_class="example.App",
                                       ready_port=port, jdwp_port=reserve_local_port())
                    if reopened:
                        result = await run(selected)
                        assert result.get("passed") and result["compiled_source_count"] == 0, result
                        assert counter.read_bytes() == after_updates
                        continue

                    if multi:
                        # Neither declaration follows the package directory convention.
                        # A genuine duplicate is ambiguous, not "the first file wins".
                        duplicate = root / "lib/src/test/java/deep/CaseTest.java"
                        duplicate.parent.mkdir()
                        duplicate.write_text("package checks; public class CaseTest {}")
                        ambiguous = await run(selected)
                        assert ambiguous.get("error_code") == (
                            "FAST_TEST_MODULE_AMBIGUOUS" if system == "maven" else "GRADLE_TARGET_PROJECT_UNRESOLVED"
                        ), ambiguous
                        duplicate.unlink()
                        duplicate = root / "lib/src/main/java/deep/App.java"
                        duplicate.parent.mkdir()
                        duplicate.write_text("package example; public class App {}")
                        ambiguous = await call_workflow(session, "java_application", launch_args)
                        assert ambiguous.get("error_code") == (
                            "AMBIGUOUS_BUILD_MODULE" if system == "maven" else "GRADLE_TARGET_PROJECT_UNRESOLVED"
                        ), ambiguous
                        duplicate.unlink()

                    cold = await run(selected)
                    assert cold.get("passed"), cold
                    before = counter.read_bytes()
                    warm = await run(selected, "example.ReadyTest")
                    assert warm.get("passed") and warm["tests"] == 2 and warm["compiled_source_count"] == 0, warm
                    assert counter.read_bytes() == before
                    try:
                        launch = await call_workflow(session, "java_application", launch_args)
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
