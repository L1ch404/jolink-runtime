"""Exercise the Probe using the selected Gradle distribution, including Gradle 4.10.2."""
import os
import shutil
import subprocess
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("layout", [
    "buildSrc", "resources", "archive", "subproject", "included-dependency", "included-target",
])
def test_gradle_build_boundaries(tmp_path, layout):
    require_real_mcp_java_e2e()
    gradle = os.getenv("JOLINK_FAST_TEST_GRADLE")
    version = os.getenv("JOLINK_FAST_TEST_GRADLE_VERSION")
    if not gradle or not version:
        pytest.skip("set JOLINK_FAST_TEST_GRADLE and JOLINK_FAST_TEST_GRADLE_VERSION")
    major = int(version.split(".")[0])
    home = os.getenv("JOLINK_TEST_JAVA8_HOME" if major < 7 else "JOLINK_TEST_JAVA17_HOME")
    if not home:
        pytest.skip("set the build JDK for this distribution")
    root, _, config, source, port = project_fixture(tmp_path, "gradle", False)
    props = root / "gradle/wrapper/gradle-wrapper.properties"
    props.write_text(props.read_text().replace("8.14-bin", version + "-bin"))
    settings = root / "settings.gradle"
    build = config.read_text()
    if major >= 9:
        build = build.replace("sourceCompatibility='8'; targetCompatibility='8'",
                              "java { sourceCompatibility='8'; targetCompatibility='8' }")
    native_task = "test"
    if layout == "archive":
        def archive(value):
            with ZipFile(root / "mode.zip", "w") as z:
                z.writestr("mode.txt", value)

        archive("A")
        (source.parent / "Library.java").write_text(
            'package example; public class Library {public static String value(){return "mode-X".substring(5);}}')
        config.write_text(build + """
def mode = zipTree(file("mode.zip"))
compileJava {
    inputs.files(mode)
    doLast { task ->
        def dir = task.hasProperty("destinationDirectory") ? task.destinationDirectory.get().asFile : task.destinationDir
        def output = new File(dir, "example/Library.class")
        def raw = new String(output.bytes, "ISO-8859-1")
        output.bytes = raw.replaceAll("mode-[XAB]", "mode-" + mode.singleFile.text.trim()).getBytes("ISO-8859-1")
    }
}
""")
    elif layout in ("buildSrc", "resources"):
        changed = root / "buildSrc/src/main/java/logic/Version.java"
        changed.parent.mkdir(parents=True)
        changed.write_text('package logic; public class Version {public static String pick(){return "A";}}')
        if layout == "resources":
            rule = "sourceSets.main.resources.srcDirs=['resources'+logic.Version.pick()]"
        else:
            rule = "sourceSets.main.java.srcDir('src/version'+logic.Version.pick())"
            for value in ("A", "B"):
                lib = root / f"src/version{value}/example/Library.java"
                lib.parent.mkdir(parents=True)
                lib.write_text('package example; public class Library {public static String value(){return "'
                               + value + '";}}')
        (root / "layout.gradle").write_text(rule)
        config.write_text(build + "\napply from: 'layout.gradle'\n")
    else:
        lib = root / "lib"
        lib.mkdir()
        if layout == "subproject":
            settings.write_text("rootProject.name='consumer'; include 'lib'")
            dependency = "project(':lib')"
        else:
            settings.write_text("rootProject.name='consumer'; includeBuild 'lib'")
            (lib / "settings.gradle").write_text("rootProject.name='lib'")
            dependency = "'sample:lib:1'"

        if layout == "included-target":
            (root / "src").rename(lib / "src")
            (root / "resourcesA").rename(lib / "resourcesA")
            config.write_text("task selectedTest { dependsOn gradle.includedBuild('lib').task(':test') }")
            native_task = "selectedTest"
            (lib / "build.gradle").write_text(build)
        else:
            config.write_text(build + f"\ndependencies {{ implementation {dependency} }}\n")
            level = "sourceCompatibility='1.8'; targetCompatibility='1.8'"
            (lib / "build.gradle").write_text("apply plugin:'java-library'; group='sample'; version='1'\n"
                                              + (f"java {{ {level} }}" if major >= 9 else level))
        changed = lib / "src/main/java/example/Library.java"
        changed.parent.mkdir(parents=True, exist_ok=True)
        changed.write_text('package example; public class Library {public static String value(){return "A";}}')

    if layout != "resources":
        if layout == "included-target":
            source = lib / source.relative_to(root)
        source.write_text(source.read_text().replace("return Character.toString((char)s.read());",
                                                     "return Library.value();"))
    env = {**os.environ, "JAVA_HOME": home, "PATH": str(Path(home) / "bin") + os.pathsep + os.environ["PATH"],
           "GRADLE_ARGS": "--offline", "XDG_CACHE_HOME": str(tmp_path / "cache")}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    oracle = tmp_path / "native"
    shutil.copytree(root, oracle)
    native = subprocess.run([gradle, "--no-scan", "--offline", "--no-daemon", native_task],
                            cwd=oracle, env=env, capture_output=True, text=True, timeout=180)
    assert native.returncode == 0, native.stdout + native.stderr

    common = dict(project_path=str(root), build_system="gradle", build_java_home=home, java_home=home, timeout=30)

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def check():
                    result = await call_workflow(session, "java_fast_test", dict(common, tests=["example.ReadyTest"]))
                    if not result.get("passed") and result.get("test_run_id"):
                        result = await call_workflow(session, "java_fast_test",
                                                     dict(action="result", test_run_id=result["test_run_id"]))
                    return result

                first = await check()
                assert first.get("passed") and first["passed_count"] == 1, first
                assert (first.get("compile_backend") == "gradle_native") == (layout in ("included-dependency", "archive"))
                warm = await check()
                assert warm.get("passed") and warm.get("compiled_source_count") == 0, warm
                try:
                    started = await call_workflow(session, "java_application", dict(
                        common, action="launch", main_class="example.App", ready_port=port, jdwp_port=reserve_local_port()))
                    assert started.get("startup_state") == "ready" and http() == "A", started
                    if layout == "archive":
                        archive("B")
                    else:
                        changed.write_text(changed.read_text().replace('return "A";', 'return "B";'))
                    # Only the producer changed. The original test still expects A.
                    updated = await check()
                    assert updated.get("failed_count") == 1, updated
                    live = http()
                    restart = await call_workflow(session, "java_application",
                                                  dict(action="restart", hotswap=False, timeout=30))
                    assert restart.get("ok") and http() == "B", restart
                    return live
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    live = anyio.run(scenario)
    if layout == "resources" and live == "B":
        pytest.xfail("Fast Test refreshed the live Gradle resources directory before restart")
    assert live == "A"
