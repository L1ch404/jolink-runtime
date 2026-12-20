"""Compile, execute and re-open real Gradle/Maven projects with non-default javac options."""

import os
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
@pytest.mark.parametrize("mode", ["modules", "preview", "legacy-preview", "doclint", "javac-preferences"])
def test_compiler_options_across_tests_launch_and_restart(tmp_path, system, mode):
    require_real_mcp_java_e2e()
    level = 26 if mode == "preview" else 17
    backend = f"{system}_native" if mode == "legacy-preview" else "jdt"
    java = os.environ.get(f"JOLINK_TEST_JAVA{level}_HOME")
    if not java:
        pytest.skip(f"JDK {level} required")
    root, _, config, source, port = project_fixture(tmp_path, system, False)
    env = {**os.environ, "JAVA_HOME": java, "PATH": str(Path(java) / "bin") + os.pathsep + os.environ["PATH"],
           "GRADLE_ARGS": "--offline", "XDG_CACHE_HOME": str(tmp_path / "cache"), "JOLINK_LOG_LEVEL": "INFO"}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    flags = {
        "modules": ["--add-modules", "jdk.incubator.vector,java.sql"],
        "preview": ["--enable-preview"],
        "legacy-preview": ["--enable-preview"],
        "doclint": ["-Xdoclint:all", "-Xdoclint:-missing"],
        "javac-preferences": ["-XDcompilePolicy=byfile", "-XDignore.symbol.file", "-parameters"],
    }[mode]
    if system == "maven":
        options = ("<enablePreview>true</enablePreview>" if mode == "preview" else
                   "<compilerArgs>" + "".join(f"<arg>{flag}</arg>" for flag in flags) + "</compilerArgs>")
        config.write_text(config.read_text().replace(">8</maven.compiler.", f">{level}</maven.compiler.")
                          .replace("</plugin>", f"<configuration>{options}</configuration></plugin>", 1))
    else:
        if mode == "preview":
            gradle = os.environ.get("JOLINK_TEST_GRADLE_JAVA26")
            if not gradle:
                pytest.skip("Gradle with JDK 26 support required")
            wrapper = root / ("gradlew.bat" if os.name == "nt" else "gradlew")
            wrapper.write_text(wrapper.read_text().replace(os.environ["JOLINK_FAST_TEST_GRADLE"], gradle))
            properties = root / "gradle/wrapper/gradle-wrapper.properties"
            properties.write_text(properties.read_text().replace("8.14", Path(gradle).parents[1].name.removeprefix("gradle-")))
        if mode == "modules":
            flags = ["--add-modules=jdk.incubator.vector", "--add-modules=java.sql"]
        config.write_text(config.read_text().replace("sourceCompatibility='8'; targetCompatibility='8'",
                          f"java {{ sourceCompatibility='{level}'; targetCompatibility='{level}' }}")
                          + f"tasks.withType(JavaCompile).configureEach {{ options.compilerArgs += {flags!r} }}\n")
    body = {
        "modules": "if (jdk.incubator.vector.IntVector.SPECIES_128.length() != 4 || java.sql.Types.INTEGER != 4) throw new AssertionError();",
        "preview": "int i = 42; if (!(i instanceof byte b) || b != 42) throw new AssertionError();",
        "legacy-preview": 'Object i = 42; int n = switch(i) { case Integer v -> v; default -> 0; }; if(n != 42) throw new AssertionError();',
        "doclint": "",
        "javac-preferences": "",
    }[mode]
    original = source.read_text().replace("public class App", "/** App. */ public class App")
    original = original.replace('try(java.io.InputStream s=App.class.getResourceAsStream("/value.txt")){return Character.toString((char)s.read());}',
                                body + ' return "A";')
    source.write_text(original)
    test_file = root / "src/test/java/example/ReadyTest.java"
    build_home = java
    if mode == "modules" and os.getenv("JOLINK_TEST_JAVA21_HOME"):
        build_home = os.environ["JOLINK_TEST_JAVA21_HOME"]
        if system == "gradle":
            config.write_text(config.read_text() + "tasks.withType(JavaCompile).configureEach { options.release = 17 }\n")
        else:
            config.write_text(config.read_text().replace("<properties>", "<properties><maven.compiler.release>17</maven.compiler.release>"))
    common = dict(project_path=str(root), build_java_home=build_home, java_home=java, timeout=30)

    def http():
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def scenario(reopened):
        with (tmp_path / "mcp.log").open("a") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def test():
                    result = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                    assert result.get("passed"), result
                    assert result.get("compile_backend", "jdt") == backend, result
                    assert ("DocLint" in result.get("skipped_compiler_checks", [])) == (mode == "doclint")
                    return result

                try:
                    initial = await test()
                    if reopened:
                        assert initial["compiled_source_count"] == 0
                    assert (await test())["compiled_source_count"] == 0
                    start = await call("java_application", action="launch", **common, ready_port=port,
                                       main_class="example.App", jdwp_port=reserve_local_port())
                    assert start.get("startup_state") == "ready" and http() == ("B" if reopened else "A"), start
                    assert start["fast_update"]["strategy"] == ("jdt_incremental" if backend == "jdt" else backend)
                    assert any("DocLint" in w for w in start.get("warnings", ())) == (mode == "doclint")
                    if reopened:
                        assert start["jdt_bootstrap_reused"]
                        return
                    source.write_text(original.replace('return "A"', 'return "B"'))
                    test_file.write_text(test_file.read_text().replace('System.getProperty("expected")', '"B"'))
                    changed = await test()
                    if backend == "jdt":
                        assert changed["compiled_source_count"] > 0
                    assert http() == "A"
                    updated = await call("java_application", action="restart", timeout=30)
                    assert updated.get("ok") and http() == "B", updated
                    restarted = await call("java_application", action="restart", hotswap=False, timeout=30)
                    assert restarted.get("startup_state") == "ready" and http() == "B", restarted
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(scenario, False)
    anyio.run(scenario, True)
