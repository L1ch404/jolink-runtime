"""Real Gradle SourceSet outputs must stay distinct in one incremental JDT workspace."""

import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import ProxyHandler, build_opener

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("mode", ["output", "fixtures", "custom-entry"])
def test_source_set_graph_across_test_launch_and_reopen(tmp_path, mode):
    require_real_mcp_java_e2e()
    version = os.environ.get("JOLINK_FAST_TEST_GRADLE_VERSION", "8.14")
    java = os.environ.get("JOLINK_FAST_TEST_JAVA11_HOME" if version.startswith("6.") else "JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("A matching JDK for this Gradle version is required")
    root, _, config, _, port = project_fixture(tmp_path, "gradle", False)
    (root / "gradle/wrapper/gradle-wrapper.properties").write_text(
        f"distributionUrl=https://services.gradle.org/distributions/gradle-{version}-bin.zip\n"
    )
    # Use the repository fixture's wrapper, not its sample application.
    shutil.rmtree(root / "src")
    shutil.rmtree(root / ".idea")
    config.write_text("subprojects { apply plugin: 'java-library' }\n")
    (root / "settings.gradle").write_text("rootProject.name='auxiliary'\ninclude 'lib', 'app'\n")
    env = {**os.environ, "JAVA_HOME": java, "PATH": str(Path(java) / "bin") + os.pathsep + os.environ["PATH"],
           "GRADLE_ARGS": "--offline", "XDG_CACHE_HOME": str(tmp_path / "cache"), "JOLINK_LOG_LEVEL": "INFO"}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]

    def write(path, contents):
        f = root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(contents, encoding="utf-8")
        return f

    fixtures = mode == "fixtures"
    entry = "desktop" if mode == "custom-entry" else "main"
    source = "testFixtures" if fixtures else "codec"
    write("lib/build.gradle", ("apply plugin: 'java-test-fixtures'" if fixtures else
          """sourceSets { codec; unused }
compileCodecJava { exclude '**/Filtered.java' }
"""))
    if not fixtures:
        write("lib/src/unused/java/Bad.java", "must not be compiled")
        write("lib/src/main/java/Bad.java", "main is not a dependency")
        write("lib/src/codec/java/Filtered.java", "excluded from compileCodecJava")
    original = 'package upstream; public class Wire {public static String value(){return "A";}}'
    producer = write(f"lib/src/{source}/java/upstream/Wire.java", original)
    payload = write(f"lib/src/{source}/resources/payload.txt", "one")
    junit = Path.home() / ".m2/repository"
    dep = "testFixtures(project(':lib'))" if fixtures else "rootProject.project(':lib').sourceSets.codec.output"
    custom = """sourceSets { desktop }
dependencies { desktopImplementation sourceSets.codec.output; testImplementation sourceSets.desktop.output }
""" if entry == "desktop" else "sourceSets.main.compileClasspath += sourceSets.codec.output\nsourceSets.main.runtimeClasspath += sourceSets.codec.output\n"
    run = ""
    if mode == "output":
        # Only the JavaExec classpath, not main.runtimeClasspath, uses this set.
        run = """sourceSets {
    banner
    codec { java.srcDirs = ['src/shared']; java.include 'local/**' }
    main { java.srcDirs = ['src/shared']; java.include 'example/**' }
}
tasks.register('run', JavaExec) {
    mainClass = 'example.App'
    classpath = sourceSets.main.runtimeClasspath + sourceSets.banner.output
}
"""
        write("app/src/banner/java/banner/Banner.java", "package banner; public class Banner {}")
    suite = "acceptance" if mode == "custom-entry" else "test"
    if suite != "test":
        write("app/src/test/java/checks/Base.java", "package checks; public class Base {}")
        custom += """
sourceSets { acceptance }
configurations.acceptanceImplementation.extendsFrom(configurations.testImplementation)
dependencies { acceptanceImplementation sourceSets.test.output }
tasks.register('acceptance', Test) {
    testClassesDirs = sourceSets.acceptance.output.classesDirs
    classpath = sourceSets.acceptance.runtimeClasspath
}
"""
    write("app/build.gradle", f"""evaluationDependsOn(':lib')
sourceSets {{ codec }}
dependencies {{
    codecImplementation {dep}
    {"testImplementation sourceSets.codec.output" if not fixtures else "implementation testFixtures(project(':lib'))"}
    testImplementation files('{junit.as_posix()}/junit/junit/4.13.2/junit-4.13.2.jar',
        '{junit.as_posix()}/org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar')
}}
{custom}
sourceSets.{suite}.runtimeClasspath += sourceSets.codec.runtimeClasspath
sourceSets.{entry}.runtimeClasspath += sourceSets.codec.runtimeClasspath
{run}
gradle.taskGraph.whenReady {{ g ->
  file('tasks.txt').append(g.allTasks.collect {{ it.path }}.join(',')+'\\n')
}}
""")
    codec_root = "shared" if run else "codec/java"
    entry_root = "shared" if run else f"{entry}/java"
    codec = write(f"app/src/{codec_root}/local/Codec.java", """package local;
public class Codec {
    public static String value() throws Exception {
        try (java.io.InputStream data=Codec.class.getResourceAsStream("/payload.txt")) {
            return upstream.Wire.value()+":"+new String(data.readAllBytes(),"UTF-8");
        }
    }
}""")
    write(f"app/src/{entry_root}/example/App.java", """package example;
import com.sun.net.httpserver.HttpServer;
public class App {
    public static String value() throws Exception {return local.Codec.value();}
    public static void main(String[] args) throws Exception {
        BANNER
        HttpServer server=HttpServer.create(new java.net.InetSocketAddress("127.0.0.1",PORT),0);
        server.createContext("/", e -> {
            try { byte[] b=value().getBytes("UTF-8"); e.sendResponseHeaders(200,b.length);
                  e.getResponseBody().write(b); e.close(); }
            catch(Exception failure){throw new RuntimeException(failure);}
        });
        server.start();
    }
}""".replace("PORT", str(port)).replace("BANNER", 'Class.forName("banner.Banner");' if run else ""))
    expected = write("app/expected", "A:one")
    write(f"app/src/{suite}/java/example/ApiTest.java", """package example;
public class ApiTest BASE {
    @org.junit.Test public void read() throws Exception {
        org.junit.Assert.assertEquals(java.nio.file.Files.readString(java.nio.file.Paths.get("expected")), App.value());
    }
}""".replace("BASE", "extends checks.Base" if suite != "test" else ""))
    oracle = tmp_path / "oracle"
    shutil.copytree(root, oracle)
    result = subprocess.run([str(oracle / ("gradlew.bat" if os.name == "nt" else "gradlew")),
                             "--offline", "--no-daemon", f":app:{suite}", "--tests", "example.ApiTest"],
                            cwd=oracle, env=env, capture_output=True, timeout=150)
    (tmp_path / "native.log").write_bytes(result.stdout + result.stderr)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)

    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/", timeout=5) as r:
            return r.read().decode()

    async def scenario(reopen):
        with (tmp_path / "mcp.log").open("a") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def test():
                    r = await call("java_fast_test", **common, tests=["example.ApiTest"])
                    assert r.get("compile_backend", "jdt") == "jdt", r
                    return r

                try:
                    first = await test()
                    assert first.get("passed"), first
                    if reopen:
                        assert first["compiled_source_count"] == 0
                    assert (await test())["compiled_source_count"] == 0
                    start = await call("java_application", **common, action="launch", main_class="example.App",
                                       ready_port=port, jdwp_port=reserve_local_port())
                    assert start.get("startup_state") == "ready" and http() == expected.read_text(), start
                    assert start["fast_update"]["strategy"] == "jdt_incremental"
                    if reopen:
                        assert start["jdt_bootstrap_reused"]
                        return

                    if mode == "output":
                        # Two sets share one physical directory. An error in the
                        # filtered codec must be reported, and recovery must stay incremental.
                        contents = codec.read_text()
                        codec.write_text(contents.replace("upstream.Wire", "Missing"))
                        failed = await test()
                        assert failed.get("error_code") == "JDT_TEST_COMPILE_FAILED", failed
                        codec.write_text(contents)
                        assert (await test()).get("passed")
                    producer.write_text(original.replace('"A"', '"B"'))
                    red = await test()
                    assert red.get("failed_count") == 1 and red["compiled_source_count"] == 1, red
                    expected.write_text("B:one")
                    assert (await test()).get("passed") and http() == "A:one"
                    updated = await call("java_application", action="restart", timeout=30)
                    assert updated.get("apply_method") == "hotswap" and http() == "B:one", updated

                    payload.write_text("two")
                    expected.write_text("B:two")
                    refreshed = await test()
                    assert refreshed.get("passed"), refreshed
                    restarted = await call("java_application", action="restart", hotswap=False, timeout=30)
                    assert restarted.get("startup_state") == "ready" and http() == "B:two", restarted
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario, False)
    anyio.run(scenario, True)
    tasks = (root / "app/tasks.txt").read_text()
    assert ":compile" not in tasks and ":testFixturesJar" not in tasks, tasks
