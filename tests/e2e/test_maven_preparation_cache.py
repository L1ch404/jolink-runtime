"""Real stdio MCP: distinguish Maven preparation from JDT source changes."""
import os
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


pytestmark = pytest.mark.mcp_java_e2e


def fixture(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("set JOLINK_TEST_JAVA17_HOME")
    cache = str(tmp_path / "cache")
    env = {**os.environ, "JAVA_HOME": java, "MAVEN_ARGS": "--offline", "XDG_CACHE_HOME": cache}
    if os.name == "nt":
        env["LOCALAPPDATA"] = cache
    root, _, pom, src, port = project_fixture(tmp_path, "maven", False)
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)
    return root, pom, src, port, env, common


def http(port):
    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
        return response.read().decode()


def test_generated_source_refresh_is_shared_across_test_and_application(tmp_path):
    root, pom, src, port, env, common = fixture(tmp_path)
    template = root / "inputs" / "Value.java"
    template.parent.mkdir()
    generated = root / "custom-build/generated/example/Value.java"
    template.write_text('package example; public class Value { public static String get(){return "A";} }')
    src.write_text(src.read_text().replace("return Character.toString((char)s.read());", "return Value.get();"))
    expected = root / "expected"
    expected.write_text("A")
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace('System.getProperty("expected")',
                    'new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("expected")), "UTF-8")'))
    pom.write_text(pom.read_text().replace("<build>", "<build><directory>custom-build</directory>").replace(
        "</plugins>", """<plugin><artifactId>maven-antrun-plugin</artifactId><version>3.2.0</version>
<executions><execution><id>emit</id><phase>generate-sources</phase><goals><goal>run</goal></goals>
<configuration><target><copy todir="${project.build.directory}/generated/example" overwrite="true">
<fileset dir="${project.basedir}/inputs"/></copy></target></configuration></execution></executions></plugin>
<plugin><groupId>org.codehaus.mojo</groupId><artifactId>build-helper-maven-plugin</artifactId><version>3.5.0</version>
<executions><execution><id>register</id><phase>generate-sources</phase><goals><goal>add-source</goal></goals>
<configuration><sources><source>${project.build.directory}/generated</source></sources></configuration>
</execution></executions></plugin></plugins>"""))

    async def run(reopen):
        with (tmp_path / "mcp.log").open("a") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def check():
                    r = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                    assert r.get("passed"), r
                    return r

                try:
                    first = await check()
                    if reopen:
                        assert first["compiled_source_count"] == 0
                    launch = await call("java_application", action="launch", main_class="example.App",
                                        ready_port=port, jdwp_port=reserve_local_port(), **common)
                    assert launch.get("startup_state") == "ready" and http(port) == ("B!" if reopen else "A"), launch
                    if reopen:
                        assert launch.get("probe_cache_reused") and launch.get("jdt_bootstrap_reused"), launch
                        return
                    stamp = generated.stat()
                    os.utime(generated, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 5_000_000_000))
                    warm = await check()
                    assert "bootstrap_ms" not in warm and warm["compiled_source_count"] == 0, warm
                    changed = src.read_text().replace("return Value.get();", 'return Value.get()+"!";')
                    src.write_text(changed)
                    expected.write_text("A!")
                    assert "bootstrap_ms" not in await check()
                    hot = await call("java_application", action="restart", timeout=30)
                    assert hot.get("apply_method") == "hotswap" and http(port) == "A!", hot
                    assert generated.stat().st_mtime_ns == stamp.st_mtime_ns + 5_000_000_000
                    generated.unlink()
                    assert "bootstrap_ms" in await check()
                    assert generated.read_bytes() == template.read_bytes()
                    template.write_text(template.read_text().replace('"A"', '"B"'))
                    expected.write_text("B!")
                    updated = await call("java_application", action="restart", timeout=30)
                    assert updated.get("ok") and http(port) == "B!", updated
                    assert "bootstrap_ms" in await check()
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run, False)
    anyio.run(run, True)


def test_whitespace_does_not_own_java_edits_or_rewrite_sources(tmp_path):
    root, pom, src, port, env, common = fixture(tmp_path)
    plugin = "com.github.hazendaz.maven:whitespace-maven-plugin"
    jar = Path.home() / ".m2/repository/com/github/hazendaz/maven/whitespace-maven-plugin/1.4.0/whitespace-maven-plugin-1.4.0.jar"
    if not jar.is_file():
        pytest.skip("offline fixture requires whitespace-maven-plugin 1.4.0")
    config = pom.read_text().replace("</plugins>", """<plugin>
<groupId>com.github.hazendaz.maven</groupId><artifactId>whitespace-maven-plugin</artifactId><version>1.4.0</version>
<executions><execution><id>clean-source</id><phase>process-sources</phase><goals><goal>trim</goal></goals></execution>
<execution><id>check-source</id><phase>process-test-sources</phase><goals><goal>verify</goal></goals></execution>
</executions></plugin></plugins>""")
    pom.write_text(config)
    original = src.read_text().replace("s.read());", "s.read());   ")
    src.write_text(original)
    test = root / "src/test/java/example/ReadyTest.java"
    trim, verify = f"{plugin}:trim@clean-source", f"{plugin}:verify@check-source"

    async def run():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def check():
                    result = await call("java_fast_test", tests=["example.ReadyTest"], **common)
                    assert result.get("passed"), result
                    return result

                try:
                    assert {trim, verify} <= set((await check())["skipped_build_steps"])
                    assert src.read_text() == original
                    app = await call("java_application", action="launch", main_class="example.App",
                                     ready_port=port, jdwp_port=reserve_local_port(), **common)
                    assert app.get("startup_state") == "ready" and http(port) == "A", app
                    assert trim in str(app.get("warnings")) and verify not in str(app.get("warnings"))
                    assert src.read_text() == original
                    edited = original.replace("Character.toString((char)s.read())", '"B"')
                    src.write_text(edited)
                    test.write_text(test.read_text().replace('System.getProperty("expected")', '"B"'))
                    assert "bootstrap_ms" not in await check()
                    assert http(port) == "A"
                    update = await call("java_application", action="restart", hotswap=False, timeout=30)
                    assert update.get("ok") and http(port) == "B", update
                    assert src.read_text() == edited

                    # Only this project instruction may opt back into trimming on disk.
                    pom.write_text(config.replace("<id>clean-source", "<?m2e execute?><id>clean-source"))
                    override = await check()
                    assert verify in override["skipped_build_steps"] and trim not in override["skipped_build_steps"]
                    assert src.read_text() == edited.replace(";   \n", ";\n")
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run)


def test_development_defaults_override_plugin_metadata_but_not_project_instructions(tmp_path):
    root, pom, _, port, env, common = fixture(tmp_path)
    plugins = [
        ("org.apache.maven.plugins", "maven-checkstyle-plugin", "3.6.0", ["check"]),
        ("org.apache.rat", "apache-rat-plugin", "0.18", ["check"]),
        ("com.diffplug.spotless", "spotless-maven-plugin", "3.10.2", ["apply", "check"]),
    ]
    steps = set()
    entries = []
    for group, plugin, version, goals in plugins:
        local = Path.home() / ".m2/repository" / group.replace(".", "/") / plugin / version
        if not (local / f"{plugin}-{version}.jar").is_file():
            pytest.skip(f"Offline fixture requires {plugin} {version}")
        executions = []
        for goal in goals:
            steps.add(f"{group}:{plugin}:{goal}@do-{goal}")
            executions.append(f"""<execution><id>do-{goal}</id><phase>process-sources</phase>
<goals><goal>{goal}</goal></goals></execution>""")
        config = ""
        if "apply" in goals:
            config = """<configuration><formats><format><includes><include>sample.txt</include></includes>
<trimTrailingWhitespace/></format></formats></configuration>"""
        entries.append(f"""<plugin><groupId>{group}</groupId><artifactId>{plugin}</artifactId>
<version>{version}</version>{config}<executions>{''.join(executions)}</executions></plugin>""")
    config = pom.read_text().replace("</plugins>", "".join(entries) + "</plugins>")
    pom.write_text(config)
    sample = root / "sample.txt"
    sample.write_bytes(b"unformatted   \n")

    async def run():
        with (tmp_path / "mcp.log").open("a") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                try:
                    result = await call("java_fast_test", tests=["example.ReadyTest"], **common)
                    assert result.get("passed") and steps <= set(result["skipped_build_steps"]), result
                    launched = await call("java_application", action="launch", main_class="example.App",
                                          ready_port=port, jdwp_port=reserve_local_port(), **common)
                    assert launched.get("startup_state") == "ready" and http(port) == "A", launched
                    assert all(step in str(launched.get("warnings")) for step in steps), launched
                    assert sample.read_bytes() == b"unformatted   \n"
                    assert pom.read_text() == config

                    # Explicit project action wins over both development and JAR defaults.
                    pom.write_text(config.replace("<id>do-apply", "<?m2e execute?><id>do-apply"))
                    refreshed = await call("java_application", action="restart", timeout=30)
                    assert refreshed.get("ok") and http(port) == "A", refreshed
                    assert sample.read_bytes().strip(b"\r\n") == b"unformatted"
                    sample.write_bytes(b"again   \n")
                    result = await call("java_fast_test", tests=["example.ReadyTest"], **common)
                    assert result.get("passed") and sample.read_bytes().strip(b"\r\n") == b"again", result
                    assert set(result["skipped_build_steps"]) == {step for step in steps if ":apply@" not in step}
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run)
