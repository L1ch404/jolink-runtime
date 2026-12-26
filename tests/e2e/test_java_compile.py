"""Exercise compile-only operations through public MCP, including persisted reuse."""

import os
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture

pytestmark = pytest.mark.mcp_java_e2e


def environment(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("Requires JOLINK_TEST_JAVA17_HOME")
    cache = str(tmp_path / "cache")
    return dict(os.environ, JAVA_HOME=java, PATH=str(Path(java) / "bin") + os.pathsep + os.environ["PATH"],
                XDG_CACHE_HOME=cache, LOCALAPPDATA=cache, JOLINK_LOG_LEVEL="INFO",
                MAVEN_ARGS="--offline", GRADLE_ARGS="--offline")


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_compile_reuse_and_runtime_isolation(tmp_path, system):
    env = environment(tmp_path)
    root, _, _, source, port = project_fixture(tmp_path, system, False)
    args = {"project_path": str(root)}
    tests = dict(args, tests=["example.ReadyTest"])
    test = root / "src/test/java/example/ReadyTest.java"
    original = test.read_text()
    log = tmp_path / "mcp.log"

    def body():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
            return reply.read()

    async def scenario():
        with log.open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                submitted = (await session.call_tool("java_compile", dict(args, wait_seconds=0))).structuredContent
                assert submitted["next_action"]["arguments"] == {"compile_id": submitted["compile_id"]}
                for tool, options in (("java_run_tests", tests), ("java_compile", args)):
                    busy = (await session.call_tool(tool, options)).structuredContent
                    assert busy["error_code"] == "COMPILE_ALREADY_RUNNING", busy
                    assert busy["next_action"] == submitted["next_action"] and "test_run_id" not in busy
                first = await call_workflow(session, "java_status", submitted["next_action"]["arguments"])
                assert first["scope"] == "main" and first["compiled"] == 1, first
                assert "passed" not in first and "tests" not in first
                assert not list((tmp_path / "cache").rglob("ReadyTest.class"))
                assert (await call_workflow(session, "java_compile", args))["status"] == "up_to_date"

            async with open_mcp_session(stderr, environment=env) as session:
                async def compile_only(scope="main"):
                    return await call_workflow(session, "java_compile", dict(args, scope=scope))

                assert (await compile_only())["compiled"] == 0
                # First test scope must build exactly the missing test, not main again.
                both = await compile_only("test")
                assert both["ok"] and both["compiled"] == 1, both
                assert (await compile_only("test"))["compiled"] == 0
                passed = await call_workflow(session, "java_run_tests", tests)
                assert passed["passed"] and passed["compiled"] == 0, passed
                test.write_text(original.replace("App.value()", "App.missing()"))
                builds = log.read_text().count("jdt.build.started")
                unchanged = await compile_only()
                assert unchanged["status"] == "up_to_date" and unchanged["compiled"] == 0, unchanged
                assert log.read_text().count("jdt.build.started") == builds
                failed = await compile_only("test")
                assert not failed["ok"] and "missing" in str(failed["diagnostics"]), failed
                assert (await compile_only())["ok"]
                assert not (await call_workflow(session, "java_run_tests", tests))["ok"]
                test.write_text(original)
                assert (await compile_only("test"))["ok"]
                # A previously compiled test can become invalid without its source changing.
                app = source.read_text()
                source.write_text(app.replace("value()", "renamed()"))
                assert (await compile_only())["ok"]
                stale = await call_workflow(session, "java_run_tests", tests)
                assert not stale["ok"] and "value" in str(stale["diagnostics"]), stale
                source.write_text(app)
                assert (await compile_only("test"))["ok"]
                launched = (await session.call_tool("java_start_app", dict(
                    args, launch_name="Preparation", ready_port=port, wait_seconds=0,
                    launch_options={"jdwp_port": reserve_local_port()}))).structuredContent
                try:
                    other = tmp_path / "other"
                    other.mkdir()
                    rejected = (await session.call_tool("java_start_app", {
                        "project_path": str(other), "main_class": "example.NeverLaunched",
                        "ready_port": reserve_local_port()})).structuredContent
                    assert not rejected["ok"] and rejected["attempt_id"] == launched["attempt_id"], rejected
                    started = await call_workflow(session, "java_status", {"attempt_id": launched["attempt_id"]})
                    assert started.get("startup_state") == "ready" and body() == b"A", started
                    assert not (await call_workflow(session, "java_project_config",
                                                    {"project_path": str(other)}))["config"]
                    source.write_text(source.read_text().replace("(char)s.read()", "(char)(s.read()+1)"))
                    assert (await compile_only())["compiled"] == 1
                    # Still expecting A: prove the Runner sees B without recompiling main.
                    mismatch = await call_workflow(session, "java_run_tests", tests)
                    assert mismatch["compiled"] == 0 and mismatch["failed"] == 1, mismatch
                    assert body() == b"A"
                    test.write_text(original.replace('System.getProperty("expected")', '"B"'))
                    assert (await compile_only("test"))["compiled"] == 1
                    verified = await call_workflow(session, "java_run_tests", tests)
                    assert verified["compiled"] == 0 and verified["passed"], verified
                    assert body() == b"A"
                    update = await call_workflow(session, "java_apply_changes", args)
                    assert update["applied"] and update["pid"] == started["pid"] and body() == b"B", update
                    assert (await compile_only())["compiled"] == 0
                    logs = await call_workflow(session, "java_logs", {"source": "test"})
                    assert logs["test_run_id"] == verified["test_run_id"]
                    restart = await call_workflow(session, "java_restart_app", args)
                    assert restart["pid"] != started["pid"] and body() == b"B", restart
                finally:
                    await call_workflow(session, "java_stop_app", args)

    anyio.run(scenario)


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_compile_module_candidates_and_library_without_tests(tmp_path, system):
    env = environment(tmp_path)
    root, _, _, _, _ = project_fixture(tmp_path, system, system == "maven")
    if system == "gradle":
        (root / "settings.gradle").write_text("include 'lib', 'app'")
        (root / "build.gradle").write_text("subprojects { apply plugin:'java' }")
        (root / "app").mkdir()
        (root / "src").rename(root / "app/src")
        src = root / "lib/src/main/java/example/Library.java"
        src.parent.mkdir(parents=True)
        src.write_text("package example; public class Library {}")
    lib = root / "lib"
    src = lib / "src/main/java/example/Library.java"

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                choice = await call_workflow(session, "java_compile", {"project_path": str(root)})
                assert not choice["ok"] and choice["issues"][0]["tool"] == "java_compile", choice
                assert {Path(c["value"]) for c in choice["issues"][0]["candidates"]} == {lib, root / "app"}
                args = {"project_path": str(lib)}
                original = src.read_text()
                src.write_text(original.replace("class Library", "class Library extends Missing"))
                cold = await call_workflow(session, "java_compile", args)
                assert cold["error_code"] == "JDT_FULL_COMPILE_FAILED" and "Missing" in str(cold["diagnostics"]), cold
                src.write_text(original)
                result = await call_workflow(session, "java_compile", args)
                assert result["ok"] and result["compiled"] == 1, result
                assert (await call_workflow(session, "java_compile", args))["compiled"] == 0
                src.write_text(original.replace("class Library", "class Library extends Missing"))
                failed = await call_workflow(session, "java_compile", args)
                assert not failed["ok"] and "Missing" in str(failed["diagnostics"]), failed
                assert failed["error_code"] == "JDT_COMPILE_FAILED"
                src.write_text(original)
                assert (await call_workflow(session, "java_compile", args))["ok"]
                first_test = lib / "src/test/java/example/FirstTest.java"
                first_test.parent.mkdir(parents=True)
                first_test.write_text("package example; public class FirstTest { Missing field; }")
                failed = await call_workflow(session, "java_compile", dict(args, scope="test"))
                assert not failed["ok"] and "Missing" in str(failed["diagnostics"]), failed

    anyio.run(scenario)


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_compile_native_scope_and_reuse(tmp_path, system):
    env = environment(tmp_path)
    root, _, config, _, _ = project_fixture(tmp_path, system, False)
    if system == "maven":
        config.write_text(config.read_text().replace("</version></plugin>",
            "</version><configuration><implicit>none</implicit></configuration></plugin>", 1))
    else:
        config.write_text(config.read_text() + "\napply plugin:'groovy'\ndependencies { implementation localGroovy() }\n")
        other = root / "src/main/groovy/example/Other.groovy"
        other.parent.mkdir(parents=True)
        other.write_text("package example; class Other {}")
    test = root / "src/test/java/example/ReadyTest.java"
    original = test.read_text()
    test.write_text(original.replace("App.value()", "App.missing()"))
    args = {"project_path": str(root)}

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                main = await call_workflow(session, "java_compile", args)
                assert main["ok"] and main["environment"]["backend"] == system + "_native", main
                assert "compiled" not in main
                assert (await call_workflow(session, "java_compile", args))["compiled"] == 0
                failed = await call_workflow(session, "java_compile", dict(args, scope="test"))
                assert not failed["ok"] and failed["error_code"] == system.upper() + "_NATIVE_COMPILE_FAILED", failed
                assert (await call_workflow(session, "java_compile", args))["ok"]
                test.write_text(original)
                both = await call_workflow(session, "java_compile", dict(args, scope="test"))
                assert both["status"] == "compiled" and both["ok"], both
                passed = await call_workflow(session, "java_run_tests", dict(args, tests=["example.ReadyTest"]))
                assert passed["passed"] and passed["compiled"] == 0, passed

    anyio.run(scenario)


def test_rejected_run_cannot_claim_another_projects_success(tmp_path):
    env = environment(tmp_path)
    a, b = (project_fixture(tmp_path / name, "gradle", False)[0] for name in ("a", "b"))
    tests = {"tests": ["example.ReadyTest"]}

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                started = (await session.call_tool("java_run_tests", dict(
                    tests, project_path=str(a), wait_seconds=0, gradle_test_task=":test"))).structuredContent
                rejected = (await session.call_tool("java_run_tests", dict(
                    tests, project_path=str(b), gradle_test_task=":neverRan"))).structuredContent
                assert rejected["error_code"] == "TEST_ALREADY_RUNNING", rejected
                assert rejected["next_action"] == started["next_action"]
                result = await call_workflow(session, "java_status", rejected["next_action"]["arguments"])
                assert result["passed"] and result["config"]["gradle_test_task"] == ":test", result
            async with open_mcp_session(stderr, environment=env) as session:
                for root, task in ((a, ":test"), (b, None)):
                    saved = await call_workflow(session, "java_project_config", {"project_path": str(root)})
                    assert saved["config"].get("gradle_test_task") == task, saved
                plain = await call_workflow(session, "java_run_tests", dict(tests, project_path=str(b)))
                assert plain["passed"], plain

    anyio.run(scenario)


def test_main_compilation_defers_ambiguous_gradle_runner(tmp_path):
    env = environment(tmp_path)
    root, _, config, _, _ = project_fixture(tmp_path, "gradle", False)
    config.write_text(config.read_text() + """
test.enabled = false
['one', 'two'].each { label -> tasks.register(label, Test) {
    testClassesDirs = sourceSets.test.output.classesDirs
    classpath = sourceSets.test.runtimeClasspath
    systemProperty 'expected', 'A'
} }
""")
    args = {"project_path": str(root)}
    tests = dict(args, tests=["example.ReadyTest"])

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as session:
                main = await call_workflow(session, "java_compile", args)
                assert main["ok"] and main["compiled"] == 1, main
                assert "gradle_test_task" not in (await call_workflow(session, "java_project_config", args))["config"]
            async with open_mcp_session(stderr, environment=env) as session:
                assert (await call_workflow(session, "java_compile", args))["compiled"] == 0
                unresolved = await call_workflow(session, "java_run_tests", tests)
                assert unresolved["error_code"] == "GRADLE_TEST_TASK_AMBIGUOUS", unresolved
                assert set(unresolved["test_task_candidates"]) == {":one", ":two"}
                run = await call_workflow(session, "java_run_tests", dict(tests, gradle_test_task=":two"))
                assert run["passed"] and run["test_task"] == ":two" and run["compiled"] == 1, run
                assert (await call_workflow(session, "java_compile", args))["compiled"] == 0

    anyio.run(scenario)
