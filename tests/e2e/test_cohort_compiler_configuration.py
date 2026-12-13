"""Real MCP cross-path regressions for Maven bindings and Gradle source producers."""
import os
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("mode", ["properties", "logging", "werror", "failOnWarning", "gradle-werror", "jupiter-api", "jupiter-mixed", "jupiter-plugin", "generated", "generated-indirect"])
def test_compiler_configuration_on_test_launch_restart_and_reopen(tmp_path, mode):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    system = "gradle" if mode.startswith("generated") or mode == "gradle-werror" else "maven"
    root, app, config, source, port = project_fixture(tmp_path, system, False)
    test_source = app / "src/test/java/example/ReadyTest.java"
    strict = mode in {"werror", "failOnWarning", "gradle-werror"}
    check = "failOnWarning" if mode == "failOnWarning" else "-Werror"
    # The HTTP and test assertion must observe executable class content, not
    # merely a successful tool envelope or a fresh output timestamp.
    source.write_text(source.read_text().replace('Character.toString((char)s.read())', '"A"'))
    if mode == "gradle-werror":
        config.write_text(config.read_text() + "\ntasks.withType(JavaCompile).configureEach { options.compilerArgs += ['-Xlint:rawtypes','-Werror'] }\n")
    elif system == "maven":
        text = config.read_text().replace('<maven.compiler.source>8</maven.compiler.source><maven.compiler.target>8</maven.compiler.target>',
                                          '<maven.compiler.release>17</maven.compiler.release>')
        options = ""
        if mode == "properties":
            text = text.replace('<properties>', '<properties><maven.compiler.proc>none</maven.compiler.proc>'
                                '<maven.compiler.verbose>true</maven.compiler.verbose><maven.compiler.parameters>true</maven.compiler.parameters>')
            options = '<annotationProcessors><annotationProcessor>missing.MustNotRun</annotationProcessor></annotationProcessors>'
        if mode == "logging":
            options = '<verbose>true</verbose><showCompilationChanges>true</showCompilationChanges><staleMillis>1000</staleMillis>' \
                      '<failOnWarning>false</failOnWarning><enablePreview>false</enablePreview><compilerId>javac</compilerId><failOnError>true</failOnError>' \
                      '<compilerArgs><arg>-verbose</arg><arg>-Xdiags:verbose</arg><arg>-Xmaxwarns</arg><arg>5</arg></compilerArgs>'
        if strict:
            options = '<compilerArgs><arg>-Xlint:rawtypes</arg>' + ('<arg>-Werror</arg>' if mode == "werror" else '') + '</compilerArgs>'
            if mode == "failOnWarning":
                text = text.replace('<properties>', '<properties><maven.compiler.failOnWarning>true</maven.compiler.failOnWarning>')
        text = text.replace('<version>3.13.0</version>', '<version>3.13.0</version><configuration>' + options + '</configuration>')
        if mode.startswith("jupiter"):
            text = text.replace('<groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version>',
                                '<groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter-api</artifactId><version>5.8.2</version>')
            test_source.write_text(test_source.read_text().replace('@org.junit.Test', '@org.junit.jupiter.api.Test')
                                   .replace('org.junit.Assert', 'org.junit.jupiter.api.Assertions'))
            if mode == "jupiter-mixed":
                text = text.replace('</dependencies>', '<dependency><groupId>junit</groupId><artifactId>junit</artifactId>'
                    '<version>4.13.2</version><scope>test</scope></dependency></dependencies>', 1)
                test_source.write_text(test_source.read_text().replace('public class ReadyTest {',
                    'public class ReadyTest { @org.junit.Test public void vintage(){org.junit.Assert.assertTrue(true);}'))
            if mode == "jupiter-plugin":
                text = text.replace('<version>5.8.2</version>', '<version>5.8.1</version>')
                text = text.replace('<version>3.2.5</version>', '<version>3.2.5</version><dependencies><dependency>'
                    '<groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter-engine</artifactId><version>5.8.2</version>'
                    '</dependency></dependencies>')
        config.write_text(text)
    else:
        # Deliberately non-executable, matching a clean Git checkout of the report.
        if os.name != "nt":
            (root / "gradlew").chmod(0o644)
        (root / "grammar.txt").write_text("A")
        config.write_text(config.read_text() + """
def generated = layout.buildDirectory.dir('generated/java')
sourceSets.main.java.srcDir(generated)
tasks.register('generateDomain') {
  inputs.file('grammar.txt'); outputs.dir(generated)
  doLast {
    def out = generated.get().file('example/Generated.java').asFile
    out.parentFile.mkdirs()
    out.text = 'package example; public class Generated { public static String value(){return "' + file('grammar.txt').text.trim() + '";} }'
  }
}
compileJava.dependsOn('generateDomain')
""")
        if mode == "generated-indirect":
            config.write_text(config.read_text().replace("compileJava.dependsOn('generateDomain')",
                "tasks.register('prepareDomain') { dependsOn 'generateDomain' }; compileJava.dependsOn('prepareDomain')"))
        source.write_text(source.read_text().replace('return "A"', 'return Generated.value()'))

    env = {**os.environ, "JAVA_HOME": java, "PATH": str(Path(java)/"bin") + os.pathsep + os.environ["PATH"],
           "MAVEN_ARGS": "--offline", "GRADLE_ARGS": "--offline", "XDG_CACHE_HOME": str(tmp_path/"cache")}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)
    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def scenario():
        for reopened in (False, True):
            with (tmp_path / f"mcp-{reopened}.log").open("w") as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def call(tool, args):
                        result = await call_workflow(session, tool, args, tmp_path / "calls.jsonl")
                        if tool == "java_fast_test" and not result.get("ok", True) and result.get("test_run_id"):
                            result = await call_workflow(session, tool, dict(action="result", test_run_id=result["test_run_id"]), tmp_path / "calls.jsonl")
                        return result
                    async def test():
                        return await call("java_fast_test", dict(common, tests=["example.ReadyTest"]))
                    try:
                        first = await test()
                        assert first.get("passed") is True, first
                        assert first.get("tests") == (2 if mode == "jupiter-mixed" else 1), first
                        warm = await test()
                        assert warm.get("passed") is True, warm
                        assert warm.get("compiled_source_count") == 0, warm
                        if strict:
                            for result in (first, warm):
                                assert result.get("skipped_compiler_checks") == [check], result
                                assert any("Warnings were not treated as errors" in w for w in result["warnings"])
                                assert not result.get("compile_backend")
                        started = await call("java_application", dict(common, action="launch", main_class="example.App",
                            ready_port=port, jdwp_port=reserve_local_port()))
                        assert started.get("ok") is True and http() == ("B" if reopened else "A"), started
                        if strict:
                            assert any(check in w for w in started["warnings"]), started
                        if reopened:
                            continue
                        if strict:
                            warning = app / "src/main/java/example/Warning.java"
                            warning.write_text('package example; class Warning { java.util.List raw; }')
                            warned = await test()
                            assert warned["passed"] and warned["skipped_compiler_checks"] == [check], warned
                            restart = await call("java_application", dict(action="restart", hotswap=False, timeout=30))
                            assert restart.get("ok") and http() == "A", restart
                            assert any(check in w for w in restart["warnings"]), restart
                            warning.write_text('package example; class Warning { MissingType broken; }')
                            failed = await test()
                            assert failed.get("error_code") == "JDT_TEST_COMPILE_FAILED", failed
                            restart = await call("java_application", dict(action="restart", hotswap=False, timeout=30))
                            assert restart.get("error_code") == "JDT_COMPILE_FAILED", restart
                            assert http() == "A"  # No failed compiler output published to the running application.
                            warning.write_text('package example; class Warning { java.util.List raw; }')
                            assert (await test()).get("passed") is True
                        if mode.startswith("generated"):
                            (root / "grammar.txt").write_text("B")
                        else:
                            source.write_text(source.read_text().replace('return "A"', 'return "B"'))
                        test_source.write_text(test_source.read_text().replace('System.getProperty("expected")', '"B"'))
                        changed = await test()
                        assert changed.get("passed") is True, changed
                        assert http() == "A", "Fast Test must not update the running application"
                        restarted = await call("java_application", dict(action="restart", hotswap=strict, timeout=30))
                        assert restarted.get("ok") is True and http() == "B", restarted
                        if strict:
                            assert restarted["apply_method"] == "hotswap"
                            assert any(check in w for w in restarted["warnings"]), restarted
                    finally:
                        await call("java_application", dict(action="stop"))
    anyio.run(scenario)
