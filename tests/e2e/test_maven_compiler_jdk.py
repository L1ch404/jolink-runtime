"""A Maven JVM, the two compilers and the application/test JVMs need not coincide."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from urllib.request import urlopen
from xml.sax.saxutils import escape

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("selection", ["executable", "inline", "empty", "plugin", "split", "precedence", "select", "release"])
def test_maven_compiler_jdk_is_shared_by_launch_and_test(tmp_path, selection):
    require_real_mcp_java_e2e()
    java11 = os.environ.get("JOLINK_TEST_JAVA11_HOME")
    java17 = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java11 or not java17:
        pytest.skip("JDK 11 and 17 required")
    root, _, pom, source, port = project_fixture(tmp_path, "maven", False)
    shutil.rmtree(root / ".idea")
    (root / ".mvn").mkdir(exist_ok=True)
    tc = root / "toolchains.xml"
    (root / ".mvn/maven.config").write_text("-t\ntoolchains.xml\n")
    def tools(home):
        tc.write_text(f"""<toolchains><toolchain><type>jdk</type><provides><version>17</version>
<vendor>fixture</vendor></provides><configuration><jdkHome>{escape(home)}</jdkHome></configuration>
</toolchain></toolchains>""")
    tools(java17)
    split = selection == "split"
    main_release = 11 if selection in {"split", "release"} else 17
    test_release = 17 if split else main_release
    plugin = ""
    javac = escape((Path(java17) / "bin" / ("javac.exe" if os.name == "nt" else "javac")).as_posix())
    toolchain = "<jdkToolchain><version>17</version><vendor>fixture</vendor></jdkToolchain>"
    if selection in {"plugin", "select"}:
        plugin = """<plugin><artifactId>maven-toolchains-plugin</artifactId><version>3.2.0</version>
<executions><execution><goals><goal>toolchain</goal></goals></execution></executions>
<configuration><toolchains><jdk><version>17</version></jdk></toolchains></configuration></plugin>"""
        if selection == "select":
            plugin = plugin.replace("<goal>toolchain</goal>", "<goal>select-jdk-toolchain</goal>").replace(
                "<toolchains><jdk><version>17</version></jdk></toolchains>",
                "<version>17</version><discoverToolchains>false</discoverToolchains>")
    option = {"executable": f"<fork>true</fork><executable>{javac}</executable>",
              "inline": toolchain, "release": toolchain, "empty": "<jdkToolchain/>", "plugin": "", "select": "", "split": "",
              "precedence": f"<fork>true</fork><executable>{javac}</executable><jdkToolchain/>"}[selection]
    if selection == "precedence":
        tools(java11)
    test_execution = f"""<executions><execution><id>default-testCompile</id>
<configuration><testRelease>17</testRelease>{toolchain}</configuration></execution></executions>""" if split else ""
    compiler = f"""<configuration><release>{main_release}</release>{option}</configuration>{test_execution}"""
    pom.write_text(pom.read_text().replace("<plugins>", "<plugins>" + plugin)
                   .replace("<version>3.13.0</version>", "<version>3.13.0</version>" + compiler))
    if main_release == 17:
        source.write_text(source.read_text().replace("public class App {", "public class App { record Item(int i) {}"))
    test = root / "src/test/java/example/ReadyTest.java"
    if test_release == 17:
        test.write_text(test.read_text().replace("public class ReadyTest {", "public class ReadyTest { record Sample() {}"))
    cache = tmp_path / "cache"
    env = {**os.environ, "JAVA_HOME": java11, "PATH": str(Path(java11) / "bin") + os.pathsep + os.environ["PATH"],
           "MAVEN_ARGS": "-o", "XDG_CACHE_HOME": str(cache)}
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(cache)
    # Compare against the project's actual Maven compiler without seeding joLink's outputs.
    native = tmp_path / "native"
    shutil.copytree(root, native)
    result = subprocess.run(["mvn.cmd" if os.name == "nt" else "mvn", "-B", "-o", "test-compile"],
                            env=env, cwd=native, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    expected = (("classes", "App", main_release + 44), ("test-classes", "ReadyTest", test_release + 44))
    for scope, name, major in expected:
        assert int.from_bytes((native / "target" / scope / "example" / (name + ".class")).read_bytes()[6:8], "big") == major

    common = dict(project_path=str(root), build_java_home=java11, timeout=30)
    async def run():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def check():
                    return await call_workflow(session, "java_fast_test", dict(common, tests=["example.ReadyTest"]),
                                               tmp_path / "calls.jsonl")
                try:
                    first = await check()
                    assert first.get("passed") and first.get("compiled_source_count") == 2, first
                    result = await call_workflow(session, "java_fast_test",
                        dict(action="result", test_run_id=first["test_run_id"]), tmp_path / "calls.jsonl")
                    facts = result["compile_details"]["environment"]
                    assert facts["build_jdk"]["major"] == facts["build_jvm"]["major"] == 11
                    assert facts["main"]["compiler_jdk"] == (11 if split else 17)
                    assert facts["test"]["compiler_jdk"] == 17
                    selected = "maven_fork" if selection in {"executable", "precedence"} else "maven_toolchain"
                    assert facts["main"]["compiler_source"] == ("build_jdk" if split else selected)
                    assert facts["test"]["compiler_source"] == selected
                    assert (facts["main"]["release"], facts["test"]["release"]) == (main_release, test_release)
                    world = json.loads(next(cache.rglob("build-world.json")).read_text())["world"]
                    owner = world["modules"][0]
                    assert "native_compile" not in owner
                    assert Path(owner["compiler_java_home"]).samefile(java11 if split else java17)
                    assert Path(owner["test_compiler"]["compiler_java_home"]).samefile(java17)
                    assert Path(owner["target_java_home"]).samefile(java11 if split else java17)
                    assert Path(owner["test_compiler"]["target_java_home"]).samefile(java17)
                    assert owner.get("release_level") == (11 if selection == "release" else None)
                    assert owner["test_compiler"].get("release_level") == (11 if selection == "release" else None)
                    for _, name, major in expected:
                        output = next(cache.rglob("bin/example/" + name + ".class"))
                        assert int.from_bytes(output.read_bytes()[6:8], "big") == major
                    assert (await check())["compiled_source_count"] == 0
                    app = await call_workflow(session, "java_application", dict(common, action="launch",
                        main_class="example.App", ready_port=port, jdwp_port=reserve_local_port()), tmp_path / "calls.jsonl")
                    assert app.get("startup_state") == "ready", app
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                        assert response.read() == b"A"
                    source.write_text(source.read_text().replace("Character.toString((char)s.read())", '"B"'))
                    restart = await call_workflow(session, "java_application", dict(action="restart", hotswap=False),
                                                  tmp_path / "calls.jsonl")
                    assert restart.get("ok") and restart.get("compiled_source_count") == 1, restart
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                        assert response.read() == b"B"
                    if selection == "inline":
                        # Remove only the selected toolchain. JDK 11 cannot compile
                        # release 17; neither consumer may keep its previous model.
                        tc.write_text("<toolchains/>")
                        failed = await check()
                        assert failed.get("error_code") == "FAST_COMPILE_JDK_INCOMPATIBLE", failed
                        failed = await call_workflow(session, "java_application",
                            dict(action="restart", hotswap=False), tmp_path / "calls.jsonl")
                        assert failed.get("error_code") == "FAST_COMPILE_JDK_INCOMPATIBLE", failed
                        tools(java17)
                        source.write_text(source.read_text().replace('return "B";', 'return "A";'))
                        assert (await check()).get("passed")
                finally:
                    await session.call_tool("java_application", {"action":"stop"})

    anyio.run(run)


@pytest.mark.mcp_java_e2e
@pytest.mark.skipif(os.name == "nt", reason="POSIX javac wrapper")
def test_only_active_custom_compiler_uses_maven(tmp_path):
    require_real_mcp_java_e2e()
    home = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("JDK 17 required")
    root, _, pom, source, port = project_fixture(tmp_path, "maven", False)
    executed = root / "invocations"
    wrapper = root / "custom-compiler"
    wrapper.write_text('#!/bin/sh\necho compiled >> "' + str(executed) + '"\nexec "$JAVA_HOME/bin/javac" "$@"\n')
    wrapper.chmod(0o755)
    config = pom.read_text().replace("<version>3.13.0</version>", """<version>3.13.0</version>
<configuration><compilerVersion>1.8</compilerVersion><executable>${project.basedir}/custom-compiler</executable>
<fork>false</fork></configuration>""")
    pom.write_text(config)
    env = {**os.environ, "JAVA_HOME": home, "MAVEN_ARGS": "-o", "XDG_CACHE_HOME": str(tmp_path / "cache")}
    common = dict(project_path=str(root), build_java_home=home, timeout=30)

    async def run():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def check():
                    return await call_workflow(session, "java_fast_test", dict(common, tests=["example.ReadyTest"]),
                                               tmp_path / "calls.jsonl")

                try:
                    first = await check()
                    assert first.get("passed") and first.get("compiled_source_count") == 2, first
                    app = await call_workflow(session, "java_application", dict(common, action="launch",
                        main_class="example.App", ready_port=port, jdwp_port=reserve_local_port()), tmp_path / "calls.jsonl")
                    assert app.get("startup_state") == "ready" and not executed.exists(), app
                    pom.write_text(config.replace("<fork>false", "<fork>true"))
                    result = await check()
                    assert result.get("passed") and result.get("compile_backend") == "maven_native", result
                    assert executed.is_file()
                    executed.unlink()
                    # The preceding native test already built A. Force a real
                    # source change so Maven must invoke the launcher again.
                    source.write_text(source.read_text().replace("Character.toString((char)s.read())", '"B"'))
                    restart = await call_workflow(session, "java_application", dict(action="restart", hotswap=False),
                                                  tmp_path / "calls.jsonl")
                    assert restart.get("ok") and restart.get("compile_backend") == "maven_native", restart
                    assert executed.is_file()
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                        assert response.read() == b"B"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run)
