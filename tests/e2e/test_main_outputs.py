"""A compiled main artifact can feed an app; the app does not read the test bin."""

from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, reserve_local_port
from test_build_configuration_mcp import project_fixture
from test_java_compile import environment


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system,multi", [("maven", False), ("gradle", False), ("gradle", True)])
@pytest.mark.parametrize("reopen", [False, True])
def test_main_publication_and_late_class_loading(tmp_path, system, multi, reopen):
    env = environment(tmp_path)
    root, app, config, source, port = project_fixture(tmp_path, system, multi)
    helper = source.with_name("Late.java")
    if multi:
        (root / "settings.gradle").write_text("include 'app', 'lib'")
        (app / "build.gradle").write_text(config.read_text() + "\ndependencies { implementation project(':lib') }")
        config.write_text("subprojects { apply plugin: 'java-library'; sourceCompatibility='8'; targetCompatibility='8' }")
        helper = root / "lib/src/main/java/example/Late.java"
        helper.parent.mkdir(parents=True)
    def edit(value):
        helper.write_text('package example; public class Late { public static String get(){return "' + value + '";}}')
    edit("A")
    source.write_text(source.read_text().replace("byte[] b=value()",
        'byte[] b=(e.getRequestURI().getPath().equals("/late") ? Late.get() : value())'))
    args = {"project_path": str(app)}
    launch = dict(args, main_class="example.App", ready_port=port,
                  launch_options={"jdwp_port": reserve_local_port()})
    log = tmp_path / "mcp.log"

    def body(path=""):
        with urlopen(f"http://127.0.0.1:{port}/{path}", timeout=4) as reply:
            return reply.read()

    def builds():
        return log.read_text().count("jdt.build.started")

    async def prepare(client):
        test = await call_workflow(client, "java_run_tests", dict(args, tests=["example.ReadyTest"]))
        assert test["passed"] and test["compiled"] == 3, test

    async def scenario():
        with log.open("w") as stderr:
            if reopen:
                async with open_mcp_session(stderr, environment=env) as client:
                    await prepare(client)
            async with open_mcp_session(stderr, environment=env) as client:
                if not reopen:
                    await prepare(client)
                count = builds()
                app = await call_workflow(client, "java_start_app", launch)
                try:
                    assert app["ok"] and body() == b"A", app
                    assert app["timing_ms"]["publish_main"] >= 0, app
                    assert builds() == count, app
                    assert app["environment"]["workspace_reason"] == ("shared_main_disk" if reopen else "shared_main")
                    # Keep the public signature stable: only the method body is invalid.
                    helper.write_text("package example; public class Late { public static String get(){return Missing.value();}}")
                    invalid = await call_workflow(client, "java_compile", args)
                    assert not invalid["ok"] and invalid["diagnostics"], invalid
                    rejected = await call_workflow(client, "java_apply_changes", args)
                    assert not rejected["ok"] and body() == b"A", rejected
                    assert "publish_main" not in rejected.get("timing_ms", {}), rejected
                    for version in ("B", "C"):
                        edit(version)
                        updated = await call_workflow(client, "java_compile", args)
                        assert updated["ok"] and updated["compiled"] == 1, updated
                    # Late is first loaded *after* the two compiler writes.
                    assert body("late") == b"A"
                    count = builds()
                    applied = await call_workflow(client, "java_apply_changes", args)
                    assert applied["pid"] == app["pid"] and body("late") == b"C", applied
                    assert builds() == count and applied["compiled"] == 0, applied
                    assert applied["timing_ms"]["publish_main"] >= 0, applied
                    edit("D")
                    direct = await call_workflow(client, "java_apply_changes", args)
                    assert direct["compiled"] == 1 and body("late") == b"D", direct
                    assert (await call_workflow(client, "java_compile", args))["compiled"] == 0
                    restart = await call_workflow(client, "java_restart_app", args)
                    assert restart["pid"] != app["pid"] and body("late") == b"D", restart
                    assert restart["timing_ms"]["publish_main"] >= 0, restart
                    await call_workflow(client, "java_stop_app", args)
                    edit("E")
                    assert (await call_workflow(client, "java_compile", args))["compiled"] == 1
                    count = builds()
                    started = await call_workflow(client, "java_start_app", launch)
                    assert started["ok"] and body("late") == b"E" and builds() == count, started
                    assert log.read_text().count("jdt.main.published mode=initial") == 1
                    assert "mode=delta publish_main_ms=" in log.read_text()
                finally:
                    await call_workflow(client, "java_stop_app", args)

    anyio.run(scenario)


@pytest.mark.parametrize("system", ["maven", "gradle"])
@pytest.mark.parametrize("reopen", [False, True])
def test_app_first_attaches_tests_without_rebuilding_main(tmp_path, system, reopen):
    env = environment(tmp_path)
    root, _, _, source, port = project_fixture(tmp_path, system, False)
    source.with_name("Untouched.java").write_text("package example; public class Untouched {}")
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace('System.getProperty("expected")', '"B"'))
    original = source.read_text()
    edited = original.replace("(char)s.read()", "(char)(s.read()+1)")
    args = {"project_path": str(root)}
    tests = dict(args, tests=["example.ReadyTest"])
    launch = dict(args, main_class="example.App", ready_port=port,
                  launch_options={"jdwp_port": reserve_local_port()})
    cache = tmp_path / "cache"
    log = tmp_path / "mcp.log"

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
            return reply.read()

    def workers():
        return log.read_text().count("jdt.worker.ready")

    async def scenario():
        with log.open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as client:
                started = await call_workflow(client, "java_start_app", launch)
                try:
                    assert started["ok"] and http() == b"A", started
                    check = await call_workflow(client, "java_compile", args)
                    assert check["compiled"] == 0 and check["environment"]["cache_reason"] == "memory", check
                    spec, = cache.rglob("modules.properties")
                    assert ".scope=test" not in spec.read_text()
                    untouched, = cache.rglob("Untouched.class")
                    stamp = untouched.stat().st_mtime_ns
                    assert workers() == 1
                    if not reopen:
                        source.write_text(edited)
                        result = await call_workflow(client, "java_run_tests", tests)
                        assert result["passed"] and result["compiled"] == 2, result
                        assert "main_compiled=1 test_compiled=1" in log.read_text()
                        assert workers() == 1 and http() == b"A"
                        applied = await call_workflow(client, "java_apply_changes", args)
                        assert applied["compiled"] == 0 and applied["pid"] == started["pid"] and http() == b"B", applied
                        restarted = await call_workflow(client, "java_restart_app", args)
                        assert restarted["compiled"] == 0 and restarted["pid"] != started["pid"] and http() == b"B"
                        assert "build_kind" not in restarted.get("environment", {}), restarted
                        assert "bootstrap" not in restarted["timing_ms"], restarted
                        assert restarted["timing_ms"]["publish_main"] >= 0, restarted
                finally:
                    await call_workflow(client, "java_stop_app", args)

            async with open_mcp_session(stderr, environment=env) as client:
                if reopen:
                    source.write_text(edited)
                result = await call_workflow(client, "java_run_tests", tests)
                assert result["passed"] and result["compiled"] == (2 if reopen else 0), result
                assert untouched.stat().st_mtime_ns == stamp
                assert ".scope=test" in spec.read_text()
                source.write_text(edited.replace("value()", "renamed()"))
                main = await call_workflow(client, "java_compile", args)
                assert main["ok"] and main["compiled"] == 1, main

            async with open_mcp_session(stderr, environment=env) as client:
                stale = await call_workflow(client, "java_run_tests", tests)
                assert not stale["ok"] and "value" in str(stale["diagnostics"]), stale
                source.write_text(edited)
                fixed = await call_workflow(client, "java_compile", dict(args, scope="test"))
                assert fixed["ok"] and fixed["compiled"] == 2, fixed
                passed = await call_workflow(client, "java_run_tests", tests)
                assert passed["passed"] and passed["compiled"] == 0
                assert untouched.stat().st_mtime_ns == stamp and workers() == 3
    anyio.run(scenario)


@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_only_dependency_rebuilds_test_not_main_live_and_on_disk(tmp_path, system):
    from pathlib import Path
    import uuid
    from test_dependency_mirror_reuse import _build_jar, _install_local_maven_artifact

    env = environment(tmp_path)
    root, _, config, _, port = project_fixture(tmp_path, system, False)
    project = {"project_path": str(root)}
    tests = dict(project, tests=["example.ReadyTest"])
    template = config.read_text()
    name = "test-only-" + uuid.uuid4().hex[:10]
    repo = tmp_path / "repository"
    if system == "maven":
        env.pop("MAVEN_ARGS")
    def version(v):
        jar = _build_jar(Path(env["JAVA_HOME"]), tmp_path, v, {
            "com/dep/Support.java": 'package com.dep; public class Support { public static final String V="' + v + '"; }'
        })
        if system == "maven":
            _install_local_maven_artifact(repo, name, v, jar)
            config.write_text(template.replace("<dependencies>",
                f"<repositories><repository><id>fixture</id><url>{repo.as_uri()}</url></repository></repositories>"
                f"<dependencies><dependency><groupId>com.dep</groupId><artifactId>{name}</artifactId>"
                f"<version>{v}</version><scope>test</scope></dependency>"))
        else:
            config.write_text(template + f"\ndependencies {{ testImplementation files('{jar.as_posix()}') }}\n")
    version("one")
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text("""package example;
public class ReadyTest {
 @org.junit.Test public void value() throws Exception {
    org.junit.Assert.assertEquals(com.dep.Support.class.getField("V").get(null), com.dep.Support.V);
    System.out.println("test-value="+com.dep.Support.V);
 }
}""")
    log = tmp_path / "mcp.log"

    async def scenario():
        with log.open("w") as stderr:
            for v in ("one", "three"):
                if v == "three":
                    version(v)
                async with open_mcp_session(stderr, environment=env) as client:
                    async def verify(expected, compiled):
                        result = await call_workflow(client, "java_run_tests", tests)
                        assert result["passed"] and result["compiled"] == compiled, result
                        outputs = await call_workflow(client, "java_logs", {"source":"test"})
                        assert "test-value="+expected in outputs["output"], outputs
                    if v == "one":
                        await verify(v, 2)
                        main, = (tmp_path / "cache").rglob("App.class")
                        stamp = (main.stat().st_mtime_ns, main.read_bytes())
                        version("two")
                        await verify("two", 1)
                    else:
                        await verify(v, 1)
                    assert (main.stat().st_mtime_ns, main.read_bytes()) == stamp
                    await verify("two" if v == "one" else v, 0)
            trace = log.read_text()
            assert trace.count("jdt.worker.ready") == 2
            assert trace.count("main_compiled=0 test_compiled=1") == 2, trace
    anyio.run(scenario)


@pytest.mark.parametrize("system", ["maven", "gradle"])
@pytest.mark.parametrize("launch_from_parent", [False, True])
def test_parent_and_child_entry_share_the_resolved_module(tmp_path, system, launch_from_parent):
    env = environment(tmp_path)
    root, app, build, source, port = project_fixture(tmp_path, system, True)
    if system == "gradle":
        (root / "settings.gradle").write_text("include 'app', 'lib'")
        (app / "build.gradle").write_text(build.read_text() + "\ndependencies { implementation project(':lib') }")
        build.write_text("subprojects { apply plugin: 'java-library'; sourceCompatibility='8'; targetCompatibility='8' }")
        lib = root / "lib/src/main/java/example/Library.java"
        lib.parent.mkdir(parents=True)
        lib.write_text("package example; public class Library {}")
    test = app / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace('System.getProperty("expected")', '"B"'))
    parent = {"project_path": str(root)}
    child = {"project_path": str(app)}
    app_args, test_args = (parent, child) if launch_from_parent else (child, parent)
    launch = dict(app_args, main_class="example.App", ready_port=port,
                  launch_options={"jdwp_port": reserve_local_port()})
    log = tmp_path / "mcp.log"

    async def scenario():
        with log.open("w") as stderr:
            for reopen in (False, True):
                async with open_mcp_session(stderr, environment=env) as client:
                    started = await call_workflow(client, "java_start_app", launch)
                    try:
                        assert started["ok"], started
                        if not reopen:
                            source.write_text(source.read_text().replace("(char)s.read()", "(char)(s.read()+1)"))
                        run = await call_workflow(client, "java_run_tests", dict(test_args, tests=["example.ReadyTest"]))
                        assert run["passed"] and run["compiled"] == (0 if reopen else 2), run
                        updated = await call_workflow(client, "java_apply_changes", app_args)
                        assert updated["pid"] == started["pid"] and updated["compiled"] == 0, updated
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                            assert response.read() == b"B"
                    finally:
                        await call_workflow(client, "java_stop_app", app_args)
            assert log.read_text().count("jdt.worker.ready") == 2
    anyio.run(scenario)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_switch_compiler_keeps_old_app_view_until_shutdown(tmp_path, system):
    env = environment(tmp_path)
    temp = tmp_path / "temp"
    temp.mkdir()
    env.update(TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
    root, _, _, source, port = project_fixture(tmp_path, system, False)
    other, *_ = project_fixture(tmp_path / "other", system, False)
    source.with_name("Late.java").write_text(
        'package example; public class Late { public static String get(){return "original";}}')
    source.write_text(source.read_text().replace("byte[] b=value()", "byte[] b=Late.get()"))

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as stderr:
            async with open_mcp_session(stderr, environment=env) as client:
                started = await call_workflow(client, "java_start_app", {
                    "project_path": str(root), "ready_port": port,
                    "main_class": "example.App", "launch_options": {"jdwp_port": reserve_local_port()},
                })
                assert started["startup_state"] == "ready", started
                view, = temp.glob("jolink-main-*")
                # Drop the compiler, then load Late for the very first time.
                compiled = await call_workflow(client, "java_compile", {"project_path": str(other)})
                assert compiled["ok"] and compiled["compiled"] == 1, compiled
                assert list(view.rglob("Late.class"))
                with urlopen(f"http://127.0.0.1:{port}/", timeout=4) as reply:
                    assert reply.read() == b"original"
            assert not view.exists()

    anyio.run(scenario)
