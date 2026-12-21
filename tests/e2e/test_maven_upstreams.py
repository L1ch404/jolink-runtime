"""Real two-module controls: isolate native upstreams and keep consumers incremental."""

import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("mode", ["passes", "javac", "lombok"])
def test_maven_native_upstream_reuse_and_revision(tmp_path, mode):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA8_HOME")
    if not java:
        pytest.skip("requires JDK 8")
    root, app, _, source, port = project_fixture(tmp_path, "maven", True)
    lib = root / "lib"
    upstream = lib / "src/main/java/example/Library.java"
    upstream.write_text('package example; public class Library { public static String value(){return "A";} }')
    pom = lib / "pom.xml"
    if mode == "passes":
        # An unchanged second pass must not retain an inlined old constant.
        upstream.write_text('package example; public class Library { public static final String VALUE="A"; }')
        config = """<executions><execution><id>default-compile</id><configuration>
<excludes><exclude>**/Second.java</exclude></excludes></configuration></execution>
<execution><id>second</id><phase>compile</phase><goals><goal>compile</goal></goals>
<configuration><includes><include>**/Second.java</include></includes></configuration></execution></executions>"""
        upstream.with_name("Second.java").write_text(
            'package example; public class Second { public static String value(){return Library.VALUE;} }')
        expression = "Second.value()"
    elif mode == "javac":
        config = "<configuration><implicit>none</implicit></configuration>"
        expression = "Library.value()"
    else:
        # Keep testing native producer caching. Legacy Lombok alone now runs on JDT.
        config = "<configuration><implicit>none</implicit></configuration>"
        pom.write_text(pom.read_text().replace("</project>", """<dependencies><dependency>
<groupId>org.projectlombok</groupId><artifactId>lombok</artifactId><version>1.16.16</version>
<scope>provided</scope></dependency></dependencies></project>"""))
        config_file = lib / "lombok.config"
        config_file.write_text("config.stopBubbling = true\nlombok.accessors.chain = false\n")
        upstream.write_text('package example; public class Library { @lombok.Getter @lombok.Setter private String text="A"; }')
        expression = ('new Library().getText() + (Library.class.getMethod("setText", String.class)'
                      '.getReturnType() == void.class ? "" : "C")')

    if config:
        pom.write_text(pom.read_text().replace("</project>", "<build><plugins><plugin>"
            "<artifactId>maven-compiler-plugin</artifactId>" + config + "</plugin></plugins></build></project>"))
    start = source.read_text()
    source.write_text(start[:start.index("if(Library.VALUE")] + "return " + expression + ' + "1"; }\n'
                      + start[start.index("public static void main"):])
    expected = tmp_path / "expected"
    expected.write_text("A1")
    test = app / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace('System.getProperty("expected")',
        'new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get(' +
        json.dumps(str(expected)) + ')), "UTF-8")'))
    oracle = tmp_path / "native"
    shutil.copytree(root, oracle)
    cache = tmp_path / "cache"
    env = dict(os.environ, JAVA_HOME=java, PATH=java+"/bin"+os.pathsep+os.environ["PATH"],
               XDG_CACHE_HOME=str(cache), JOLINK_LOG_LEVEL="INFO", MAVEN_ARGS="--offline")
    if os.name=="nt":
        env["LOCALAPPDATA"]=str(cache)
    native = subprocess.run([shutil.which("mvn"), "-o", "-B", "-pl", "app", "-am",
        "-Dtest=ReadyTest", "-Dsurefire.failIfNoSpecifiedTests=false", "test"], cwd=oracle,
        env=env, text=True, capture_output=True, timeout=160)
    assert native.returncode == 0, native.stdout[-1900:] + native.stderr[-400:]
    common = dict(project_path=str(app), java_home=java, build_java_home=java, timeout=30)

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    def compiled_at():
        output = lib / "target/classes/example/Library.class"
        # A recovered private JAR need not recreate target/classes.
        return output.stat().st_mtime_ns if output.exists() else None

    async def run(reopen):
        with (tmp_path / f"mcp-{reopen}.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def check():
                    result = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                    assert result.get("passed") and not result.get("compile_backend"), result
                    return result

                try:
                    first = await check()
                    assert first["compiled_source_count"] == (0 if reopen else 2), first
                    original = compiled_at()
                    if not reopen:
                        assert original is not None
                    assert (await check())["compiled_source_count"] == 0
                    started = await call("java_application", **common, action="launch", main_class="example.App",
                                         jdwp_port=reserve_local_port(), ready_port=port)
                    assert started.get("startup_state") == "ready", started
                    assert started["fast_update"]["strategy"] == "jdt_incremental"
                    assert http() == expected.read_text() and compiled_at() == original
                    if reopen:
                        return
                    source.write_text(source.read_text().replace('"1"', '"2"'))
                    expected.write_text("A2")
                    assert (await check())["compiled_source_count"] == 1
                    assert http() == "A1"
                    update = await call("java_application", action="restart", timeout=30)
                    assert update.get("apply_method") == "hotswap" and http() == "A2", update
                    assert original == compiled_at()
                    upstream.write_text(upstream.read_text().replace('"A"', '"B"'))
                    expected.write_text("B2")
                    await check()
                    edited = compiled_at()
                    assert edited is not None and edited != original and http() == "A2"
                    restarted = await call("java_application", action="restart", timeout=30)
                    assert restarted.get("applied") and http() == "B2", restarted
                    assert compiled_at() == edited
                    assert (await check())["compiled_source_count"] == 0
                    if mode == "javac":
                        # Failure in the isolated producer must still reach both surfaces.
                        valid = upstream.read_text()
                        upstream.write_text("invalid java")
                        for tool, args in (("java_fast_test", {**common, "tests": ["example.ReadyTest"]}),
                                           ("java_application", {"action": "restart", "timeout": 30})):
                            failed = await call(tool, **args)
                            assert failed.get("error_code") == "MAVEN_NATIVE_COMPILE_FAILED", failed
                            assert http() == "B2"
                        upstream.write_text(valid)
                        await check()
                    if mode == "lombok":
                        config_file.write_text("config.stopBubbling = true\nlombok.accessors.chain = true\n")
                        expected.write_text("BC2")
                        await check()
                        assert http() == "B2"
                        restarted = await call("java_application", action="restart", timeout=30)
                        assert restarted.get("applied") and http() == "BC2", restarted
                    files = [upstream]
                    if mode == "passes":
                        files.insert(0, upstream.with_name("Second.java"))
                    for removed in files:
                        saved = removed.read_text()
                        removed.unlink()
                        failed = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                        assert failed.get("error_code") in {
                            "MAVEN_NATIVE_COMPILE_FAILED", "JDT_TEST_FULL_COMPILE_FAILED"
                        } and http() == expected.read_text(), failed
                        removed.write_text(saved)
                        await check()
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run, False)
    anyio.run(run, True)
