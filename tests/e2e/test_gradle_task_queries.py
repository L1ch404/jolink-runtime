"""Read related tasks under their own project; do not query unrelated output Providers."""

import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import ProxyHandler, build_opener
import anyio
import pytest
from java_support import (
    open_mcp_session,
    call_workflow,
    require_real_mcp_java_e2e,
    reserve_local_port,
)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize(
    "mode", ["ownership", "lazy-output", "parent-wrapper", "native-parent-wrapper", "source-set-output"]
)
def test_task_queries_on_test_launch_and_restart(tmp_path, mode):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
    if not home or not gradle:
        pytest.skip("JDK and Gradle required")
    root = tmp_path / "project"

    def write(p, text):
        p = root / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    wrapper = write(
        "gradlew.bat" if os.name == "nt" else "gradlew",
        f'@call "{gradle}" %*\r\n'
        if os.name == "nt"
        else f'#!/bin/sh\nexec "{gradle}" "$@"\n',
    )
    wrapper.chmod(0o755)
    write(
        "gradle/wrapper/gradle-wrapper.properties",
        "distributionUrl=https://services.gradle.org/distributions/gradle-"
        + os.environ.get("JOLINK_FAST_TEST_GRADLE_VERSION", "9.5.1")
        + "-bin.zip\n",
    )
    if mode.endswith("parent-wrapper"):
        write(
            "settings.gradle",
            "throw new GradleException('UNRELATED_PARENT_SETTINGS_EVALUATED')\n",
        )
        root = root / "child"
    write("settings.gradle", "rootProject.name='queries';include 'app','lib','tool'\n")
    write("gradle.properties", "org.gradle.parallel=true\n")
    write(
        "build.gradle",
        "subprojects { apply plugin:'java-library'; java {sourceCompatibility=JavaVersion.VERSION_11;targetCompatibility=JavaVersion.VERSION_11} }\n",
    )
    if mode == "native-parent-wrapper":
        with (root / "build.gradle").open("a") as script:
            script.write(
                "subprojects { tasks.withType(JavaCompile).configureEach { doLast { logger.lifecycle('CUSTOM_COMPILE_ACTION') } } }\n"
            )
    junit = (
        Path.home() / ".m2/repository/junit/junit/4.13.2/junit-4.13.2.jar"
    ).as_posix()
    ham = (
        Path.home()
        / ".m2/repository/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar"
    ).as_posix()
    write(
        "app/build.gradle",
        f"dependencies {{implementation project(':lib');testImplementation files('{junit}','{ham}')}}\n"
        + (
            "tasks.register('unrelatedDocumentation') { outputs.file(providers.provider { throw new GradleException('UNRELATED_OUTPUT_EVALUATED') }) }\n"
            if mode == "lazy-output"
            else ""
        ),
    )
    write(
        "lib/build.gradle",
        "configurations { toolInputs };dependencies {toolInputs project(':tool')};compileJava.inputs.files(configurations.toolInputs).withPropertyName('toolInputs')\n"
        if mode == "ownership"
        else "",
    )
    write("tool/build.gradle", "")
    write("tool/src/main/java/tool/Tool.java", "package tool; public class Tool {}")
    source = write(
        "lib/src/main/java/lib/Value.java",
        'package lib; public class Value {public static String value(){return "A";}}',
    )
    port = reserve_local_port()
    write(
        "app/src/main/java/example/App.java",
        """package example; public class App {
 public static void main(String[] args)throws Exception {
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",PORT),0);
  s.createContext("/",e->{byte[] b=lib.Value.value().getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();});s.start();
 }}""".replace("PORT", str(port)),
    )
    expected = tmp_path / "expected"
    expected.write_text("A")
    test_source = write(
        "app/src/test/java/example/AppTest.java",
        """package example; public class AppTest { @org.junit.Test public void value()throws Exception {
 org.junit.Assert.assertEquals(new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(EXPECTED)),"UTF-8"),lib.Value.value()); }}""".replace(
            "EXPECTED", json.dumps(str(expected))
        ),
    )
    if mode == "source-set-output":
        with (root / "app/build.gradle").open("a") as script:
            script.write("""dependencies {
 testImplementation project(':tool').sourceSets.main.output
 testImplementation project(':lib').sourceSets.test.output
}
""")
        helper = write("lib/src/test/java/lib/Helper.java",
                       'package lib; public class Helper { public static int n(){return 42;} }')
        write("lib/src/test/resources/helper.txt", "present")
        test_source.write_text(test_source.read_text().replace("org.junit.Assert.assertEquals(",
            """org.junit.Assert.assertEquals(42, lib.Helper.n());
 org.junit.Assert.assertNotNull(tool.Tool.class.getResourceAsStream("/helper.txt"));
 org.junit.Assert.assertEquals("""))
    env = {
        **os.environ,
        "JAVA_HOME": home,
        "PATH": home + "/bin" + os.pathsep + os.environ["PATH"],
        "GRADLE_ARGS": "--offline",
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    oracle = tmp_path / "native"
    shutil.copytree(root, oracle)
    native = subprocess.run(
        [
            str(wrapper),
            "--offline",
            "--no-daemon",
            ":app:test",
            "--tests",
            "example.AppTest",
        ],
        cwd=oracle,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=180,
    )
    (tmp_path / "native.log").write_text(native.stdout)
    assert native.returncode == 0, native.stdout
    common = dict(
        project_path=str(root), java_home=home, build_java_home=home, timeout=30
    )

    def http():
        with build_opener(ProxyHandler({})).open(
            f"http://127.0.0.1:{port}/", timeout=5
        ) as r:
            return r.read().decode()

    async def scenario():
        for reopen in (False, True):
            with (tmp_path / f"mcp-{reopen}.log").open("w") as log:
                async with open_mcp_session(log, environment=env) as session:

                    async def call(tool, **args):
                        return await call_workflow(
                            session, tool, args, tmp_path / "calls.jsonl"
                        )

                    async def test():
                        r = await call(
                            "java_fast_test", **common, tests=["example.AppTest"]
                        )
                        if not r.get("passed") and r.get("test_run_id"):
                            r = await call(
                                "java_fast_test",
                                action="result",
                                test_run_id=r["test_run_id"],
                            )
                        assert r.get("passed"), r
                        return r

                    try:
                        cold = await test()
                        if mode == "source-set-output":
                            assert not cold.get("compile_backend"), cold
                            if not reopen:
                                original = helper.read_text()
                                helper.write_text(original.replace("42", "41"))
                                failed = await call("java_fast_test", **common, tests=["example.AppTest"])
                                assert failed.get("failed_count") == 1, failed
                                helper.write_text(original)
                                await test()
                            else:
                                assert cold["compiled_source_count"] == 0, cold
                        assert "compile_ms" not in await test()
                        r = await call(
                            "java_application",
                            **common,
                            action="launch",
                            main_class="example.App",
                            ready_port=port,
                            jdwp_port=reserve_local_port(),
                        )
                        assert r.get("ok") and http() == ("B" if reopen else "A"), r
                        if mode == "native-parent-wrapper":
                            assert r["fast_update"]["strategy"] == "gradle_native", r
                        if reopen:
                            continue
                        source.write_text(source.read_text().replace('"A"', '"B"'))
                        expected.write_text("B")
                        await test()
                        assert http() == "A"
                        r = await call("java_application", action="restart", timeout=30)
                        assert r.get("ok") and http() == "B", r
                        r = await call(
                            "java_application",
                            action="restart",
                            hotswap=False,
                            timeout=30,
                        )
                        assert r.get("ok") and http() == "B", r
                    finally:
                        await call("java_application", action="stop")

    anyio.run(scenario)
