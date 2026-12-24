"""Configured source roots and build-logic refresh through the product MCP."""

from java_support import fixture_call
import json
import os
import socket
from pathlib import Path

import anyio
import pytest
from java_support import (
    open_mcp_session,
    require_real_mcp_java_e2e,
    reserve_local_port,
    temporary_stderr,
)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("kind", ["buildSrc", "included", "buildSrc-script", "included-script"])
def test_build_logic_and_custom_roots_survive_mcp_reopen(tmp_path, kind):
    require_real_mcp_java_e2e()
    included = kind.startswith("included")
    gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
    if not gradle:
        pytest.skip("set JOLINK_FAST_TEST_GRADLE")
    project = tmp_path / "custom project"
    project.mkdir()
    wrapper = project / ("gradlew.bat" if os.name == "nt" else "gradlew")
    wrapper.write_text(
        f'@echo off\r\ncall "{gradle}" %*\r\n'
        if os.name == "nt"
        else f'#!/bin/sh\nexec "{gradle}" "$@"\n'
    )
    wrapper.chmod(0o755)
    properties = project / "gradle/wrapper/gradle-wrapper.properties"
    properties.parent.mkdir(parents=True)
    version = os.environ.get("JOLINK_FAST_TEST_GRADLE_VERSION", "8.14")
    properties.write_text(
        f"distributionUrl=https\\://services.gradle.org/distributions/gradle-{version}-bin.zip\n"
    )
    logic = project / ("gradle/convention-tools" if included else "buildSrc")
    source = logic / "implementation/fixture/Convention.java"
    source.parent.mkdir(parents=True)
    (project / "settings.gradle").write_text(
        (
            "pluginManagement { includeBuild 'gradle/convention-tools' }\n"
            if included
            else ""
        )
        + "rootProject.name='application'\n"
    )
    nested = project / "shared-tools"
    if included:
        nested.mkdir()
        (nested / "settings.gradle").write_text("rootProject.name='layout'\n")
        (nested / "build.gradle").write_text(
            "plugins { id 'java-library' }; group='fixture.logic'; version='1'\nsourceSets.main.java.setSrcDirs(['toolsrc'])\n"
        )
        helper = nested / "toolsrc/fixture/Layout.java"
        helper.parent.mkdir(parents=True)
        helper.write_text(
            'package fixture; public class Layout { public static String main(){return "business-java";} }'
        )
        (logic / "settings.gradle").write_text(
            "rootProject.name='conventions'; includeBuild '../../shared-tools'\n"
        )
    else:
        helper = source
    (logic / "build.gradle").write_text(
        """plugins { id 'java-gradle-plugin' }
sourceSets.main.java.setSrcDirs(['implementation'])
gradlePlugin { plugins { layout { id='fixture.layout'; implementationClass='fixture.Convention' } } }
"""
        + (
            "dependencies { implementation 'fixture.logic:layout:1' }\n"
            if included
            else ""
        )
    )
    source.write_text(
        """package fixture;
import java.util.Collections;
import org.gradle.api.*;
import org.gradle.api.plugins.JavaPluginExtension;
import org.gradle.api.tasks.SourceSetContainer;
import org.gradle.api.tasks.compile.JavaCompile;
public class Convention implements Plugin<Project> {
 public void apply(Project p) {
  p.getPluginManager().apply("java");
  JavaPluginExtension java=p.getExtensions().getByType(JavaPluginExtension.class);
  java.setSourceCompatibility(JavaVersion.VERSION_1_8); java.setTargetCompatibility(JavaVersion.VERSION_1_8);
  SourceSetContainer sets=p.getExtensions().getByType(SourceSetContainer.class);
  sets.getByName("main").getJava().setSrcDirs(Collections.singleton(MAIN_ROOT));
  sets.getByName("test").getJava().setSrcDirs(Collections.singleton("checks-java"));
  p.getTasks().withType(JavaCompile.class).configureEach(task ->
    task.getOptions().getCompilerArgumentProviders().add(() -> Collections.singleton("-parameters")));
 }
}""".replace(
            "MAIN_ROOT",
            "fixture.Layout.main()" if included else '"business-java"',
        )
    )
    junit = Path.home() / ".m2/repository/junit/junit/4.13.2/junit-4.13.2.jar"
    hamcrest = (
        Path.home()
        / ".m2/repository/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar"
    )
    (project / "build.gradle").write_text(f"""plugins {{ id 'fixture.layout' }}
dependencies {{ testImplementation files('{junit.as_posix()}', '{hamcrest.as_posix()}') }}
new File(rootDir, 'configuration-count.txt').append('loaded\\n')
// Absence of Gradle class outputs is checked after the run. A custom
// JavaCompile action would itself request the native compiler backend.
tasks.withType(Test).configureEach {{ doFirst {{ throw new GradleException('Gradle test task must not run') }} }}
""")
    main = project / "business-java/example/Value.java"
    main.parent.mkdir(parents=True)
    original = "package example; public class Value { public static int get(){return 1;} public static int echo(int named){return named;} }"
    main.write_text(original)
    alternate = project / "alternate-java/example/Value.java"
    alternate.parent.mkdir(parents=True)
    alternate.write_text(original.replace("return 1", "return 2"))
    app_source = """package example; public class App {
 public static void main(String[] args) throws Exception {
  try(java.net.ServerSocket server=new java.net.ServerSocket(Integer.parseInt(args[0]))) {
   while(true) { try(java.net.Socket socket=server.accept()) {
    socket.getOutputStream().write(String.valueOf(Value.get()).getBytes("UTF-8"));
   }}
  }
 }
}"""
    (main.parent / "App.java").write_text(app_source)
    (alternate.parent / "App.java").write_text(app_source)
    test = project / "checks-java/example/AppTest.java"
    test.parent.mkdir(parents=True)
    test.write_text(
        'package example; public class AppTest { @org.junit.Test public void value() throws Exception {org.junit.Assert.assertEquals(1,Value.get()); org.junit.Assert.assertTrue(Value.class.getMethod("echo", int.class).getParameters()[0].isNamePresent());} }'
    )
    port, debug = reserve_local_port(), reserve_local_port()
    (project / ".run").mkdir()
    (project / ".run/App.xml").write_text(
        f'''<component name="ProjectRunConfigurationManager"><configuration name="App" type="Application"><option name="MAIN_CLASS_NAME" value="example.App"/><option name="WORKING_DIRECTORY" value="$PROJECT_DIR$"/><option name="PROGRAM_PARAMETERS" value="{port}"/><method v="2"><option name="Make" enabled="true"/></method></configuration></component>'''
    )
    env = {
        **os.environ,
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "GRADLE_ARGS": "--offline",
    }
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(tmp_path / "cache")
    if kind.endswith("-script"):
        # Applied outside the build-logic source roots: editing only this script
        # changes the convention plugin generated during native Gradle setup.
        script = tmp_path / "configuration outside/build-logic.inc"
        script.parent.mkdir()
        script.write_text(
            "new File(" + json.dumps(helper.as_posix()) + ").setText("
            + json.dumps(helper.read_text()) + ", 'UTF-8')\n"
        )
        build_file = logic / "build.gradle"
        build_file.write_text(build_file.read_text() + "\napply from: " + json.dumps(script.as_posix()) + "\n")
        helper = script
    original_logic = helper.read_text()

    def loads():
        return (project / "configuration-count.txt").read_text().count("loaded")

    async def scenario():
        for cycle in range(2):
            with temporary_stderr() as stderr:
                async with open_mcp_session(stderr, environment=env) as session:

                    async def call(tool, args):
                        return dict(
                            (await fixture_call(session, tool, args)).structuredContent
                            or {}
                        )

                    async def run_test():
                        state = await call(
                            "tests",
                            {
                                "action": "run",
                                "build_system": "gradle",
                                "project_path": str(project),
                                "tests": ["example.AppTest"],
                                "timeout": 20,
                            },
                        )
                        with anyio.fail_after(120):
                            while state.get("status") in {
                                "starting",
                                "bootstrapping",
                                "compiling",
                                "running",
                            }:
                                await anyio.sleep(0.05)
                                state = (
                                    await call("java_status", {"action": "status"})
                                )["test"]
                        if not state.get("passed"):
                            state = await call("tests", {"action": "result", "test_run_id": state["test_run_id"]})
                        return state

                    first = await run_test()
                    assert first.get("passed"), json.dumps(first)
                    count = loads()
                    if included:
                        (logic / ".gradle/cache-noise").write_text(str(cycle))
                    assert (await run_test())["passed"]
                    assert loads() == count
                    if cycle == 0:
                        main.write_text(original.replace("return 1", "return 3"))
                        result = await run_test()
                        assert result.get("failed") == 1, json.dumps(result)
                        assert loads() == count
                        main.write_text(original)
                        assert (await run_test())["passed"]
                        helper.write_text(
                            original_logic.replace("business-java", "alternate-java")
                        )
                        result = await run_test()
                        assert result.get("failed") == 1, result
                        assert loads() > count
                        helper.write_text(original_logic)
                        assert (await run_test())["passed"]
                    state = await call(
                        "app",
                        {
                            "action": "launch",
                            "project_path": str(project),
                            "launch_name": "App",
                            "ready_port": port,
                            "jdwp_port": debug,
                            "timeout": 10,
                        },
                    )
                    try:
                        with anyio.fail_after(120):
                            while state.get("launch_phase") != "runtime_active":
                                assert (
                                    state.get("ok") is not False
                                    and state.get("launch_phase") != "failed"
                                ), state
                                await anyio.sleep(0.05)
                                state = (await call("java_status", {"action": "status"}))["app"]

                        def value():
                            with socket.create_connection(
                                ("127.0.0.1", port), timeout=10
                            ) as stream:
                                return stream.recv(100).decode()

                        assert await anyio.to_thread.run_sync(value) == "1"
                        if cycle:
                            state = await call("java_status", {"action": "status", "details": True})
                            assert (
                                state["app"]["environment"]["probe_cache_reused"]
                                and state["app"]["environment"]["workspace_reused"]
                            ), state
                    finally:
                        await call("app", {"action": "stop"})
        assert not (project / "build/classes/java/main").exists()
        assert not (project / "build/classes/java/test").exists()

    anyio.run(scenario)
