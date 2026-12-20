"""Use the actual Boot plugin and processor; exercise both public compiler clients."""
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
@pytest.mark.parametrize("version,processor", [
    ("3.5.0", True), ("4.0.10", False), ("4.1.1", False), ("4.2.0", True), ("4.2.0", False),
])
def test_boot_compile_actions_keep_processor_inputs_and_other_arguments(tmp_path, version, processor):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java or not os.environ.get("JOLINK_FAST_TEST_GRADLE"):
        pytest.skip("Gradle and JDK 17 required")
    cache = Path(os.environ.get("GRADLE_USER_HOME", Path.home() / ".gradle"))
    boot = cache / "caches/modules-2/files-2.1/org.springframework.boot"
    if not (boot / "spring-boot-gradle-plugin" / version).exists():
        pytest.skip(f"cached Spring Boot {version} plugin required")

    def jar(name):
        result = next((boot / name / version).glob(f"*/{name}-{version}.jar"), None)
        if not result:
            base = Path(os.environ.get("JOLINK_BOOT_PROCESSOR_HOME", Path.home() / ".m2/repository"))
            result = base / f"{name}-{version}.jar"
            if not result.is_file():
                result = base / "org/springframework/boot" / name / version / result.name
        if not result.is_file():
            pytest.skip(f"cached Spring Boot {version} {name} required")
        return result.as_posix()

    root, _, config, source, port = project_fixture(tmp_path, "gradle", False)
    props = root / "gradle/wrapper/gradle-wrapper.properties"
    props.write_text(props.read_text().replace("8.14-bin", os.getenv("JOLINK_FAST_TEST_GRADLE_VERSION", "8.14") + "-bin"))
    plugin = f"""buildscript {{
    repositories {{ mavenCentral() }}
    dependencies {{ classpath 'org.springframework.boot:spring-boot-gradle-plugin:{version}' }}
}}
"""
    base = config.read_text().replace("sourceCompatibility='8'; targetCompatibility='8'",
                                      "java {sourceCompatibility='17'; targetCompatibility='17'}")
    if version == "3.5.0":
        base = base.replace("id 'java'", "id 'java'; id 'org.springframework.boot' version '3.5.0'")
    else:
        base = plugin + base + "\napply plugin:'org.springframework.boot'\n"
    config.write_text(base + (f"""
sourceSets.main.resources.srcDirs = ['resourcesA', 'metadata folder']
dependencies {{
    compileOnly files('{jar("spring-boot")}')
    annotationProcessor files('{jar("spring-boot-configuration-processor")}')
}}
class ExtraOptions implements org.gradle.process.CommandLineArgumentProvider {{
    Iterable<String> asArguments() {{ ['-Aextra=two words', '-parameters'] }}
}}
tasks.withType(JavaCompile).configureEach {{
    options.compilerArgs.addAll(['-Xlint:unchecked', '-Xmaxwarns', '5', '-Xmaxerrs', '8'])
    options.compilerArgumentProviders.add(new ExtraOptions())
}}
""" if processor else ""))
    if processor:
        (source.parent / "Config.java").write_text("""package example;
@org.springframework.boot.context.properties.ConfigurationProperties("sample")
public class Config { public String getName(){return "name";} public void setName(String name){} }
""")
    metadata = root / "metadata folder/META-INF/additional-spring-configuration-metadata.json"
    metadata.parent.mkdir(parents=True)

    def change(name):
        metadata.write_text(json.dumps({"properties": [{"name": "sample.note", "type": "java.lang.String",
                                                       "description": name}]}))

    change("first")
    expected = tmp_path / "expected.txt"
    expected.write_text("A")
    test = root / "src/test/java/example/ReadyTest.java"
    test.write_text(test.read_text().replace('System.getProperty("expected")',
                    f"java.nio.file.Files.readString(java.nio.file.Path.of({json.dumps(expected.as_posix())}))"))
    if processor:
        source.write_text(source.read_text().replace("try(java.io.InputStream s=App.class.getResourceAsStream(\"/value.txt\")){return Character.toString((char)s.read());}",
        """try(java.io.InputStream s=App.class.getResourceAsStream("/META-INF/spring-configuration-metadata.json")){
          if(!App.class.getDeclaredMethod("main",String[].class).getParameters()[0].isNamePresent())return "lost";
          String json=new String(s.readAllBytes(),"UTF-8");
          return json.contains("first") ? "A" : json.contains("second") ? "B" : "missing";}"""))
    env = {**os.environ, "JAVA_HOME": java, "GRADLE_ARGS": "--offline",
           "XDG_CACHE_HOME": str(tmp_path / "cache")}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    oracle = tmp_path / "native"
    shutil.copytree(root, oracle)
    native = subprocess.run([os.environ["JOLINK_FAST_TEST_GRADLE"], "--offline", "--no-scan", "--no-daemon",
                             "test", "--tests", "example.ReadyTest"], cwd=oracle, env=env,
                            capture_output=True, text=True, timeout=180)
    assert native.returncode == 0, native.stdout + native.stderr
    common = dict(project_path=str(root), build_java_home=java, java_home=java, timeout=30)

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def run(reopened):
        with (tmp_path / f"mcp-{reopened}.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as s:
                async def call(tool, **args):
                    return await call_workflow(s, tool, args, tmp_path / "calls.jsonl")

                async def check():
                    r = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                    assert r.get("passed") and r.get("tests") == 1 and not r.get("compile_backend"), r
                    return r

                try:
                    first = await check()
                    assert (first["compiled_source_count"] == 0) == reopened
                    assert (await check())["compiled_source_count"] == 0
                    started = await call("java_application", **common, action="launch", main_class="example.App",
                                         ready_port=port, jdwp_port=reserve_local_port())
                    assert started.get("startup_state") == "ready" and http() == "A", started
                    assert started["fast_update"]["strategy"] == "jdt_incremental"
                    if version == "4.2.0":
                        cache_file = "previous-spring-configuration-metadata.json"
                        assert not list(root.rglob(cache_file))
                        private = list((tmp_path / "cache").rglob(cache_file))
                        assert len(private) == (2 if processor else 0) and all("apt-cache" in path.parts for path in private)
                    if not reopened:
                        return
                    if processor:
                        change("second")
                    else:
                        source.write_text(source.read_text().replace("return Character.toString((char)s.read());",
                                                                      'return "B";'))
                    updated = await call("java_application", action="restart", hotswap=False)
                    assert updated.get("ok") and http() == "B", updated
                    expected.write_text("B")
                    assert (await check())["compiled_source_count"] > 0
                    assert (await check())["compiled_source_count"] == 0
                    # An opaque user action alongside Boot still belongs to
                    # Gradle. It must not run as a side effect of exporting the model.
                    marker = tmp_path / "action-runs"
                    config.write_text(config.read_text() + """
compileJava.doFirst { file(MARKER).append('run;') }
""".replace("MARKER", json.dumps(marker.as_posix())))
                    r = await call("java_fast_test", **common, tests=["example.ReadyTest"])
                    assert r.get("passed") and r.get("compile_backend") == "gradle_native", r
                    assert marker.read_text() == "run;"
                    r = await call("java_application", action="restart", hotswap=False)
                    assert r.get("ok") and http() == "B", r
                    assert r["fast_update"]["strategy"] == "gradle_native"
                finally:
                    await s.call_tool("java_application", {"action": "stop"})

    anyio.run(run, False)
    anyio.run(run, True)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("kind", ["provider", "literal", "generated"])
def test_declared_compile_argument_inputs_follow_file_changes(tmp_path, kind):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
    if not java or not gradle:
        pytest.skip("Gradle and JDK 17 required")
    root, _, config, source, port = project_fixture(tmp_path, "gradle", False)
    base = config.read_text().replace("='8'", "='17'")
    if kind == "literal":
        mode = root / "buildSrc/src/main/java/buildlogic/ExtraArgs.java"
        mode.parent.mkdir(parents=True)
        enabled = """package buildlogic;
import org.gradle.api.*;
import org.gradle.api.tasks.compile.JavaCompile;
public final class ExtraArgs implements Action<Task> {
    public void execute(Task task) {
        JavaCompile compile = (JavaCompile) task;
        compile.getOptions().getCompilerArgs().add("-Xlint:none");
        compile.getOptions().getCompilerArgs().add("-parameters");
    }
}"""
        disabled = enabled.replace("-parameters", "-Xlint:unchecked")
        config.write_text(base + "\ncompileJava.doFirst(new buildlogic.ExtraArgs())\n")
    else:
        mode = root / "parameter mode"
        enabled, disabled = "on", "off"
        provider = """
class ParameterPlugin implements Plugin<Project> {
    void apply(Project project) {
        project.tasks.withType(JavaCompile).configureEach { t ->
            t.options.compilerArgumentProviders.add(new Parameters(file: project.file("parameter mode")))
        }
    }
}
class Parameters implements org.gradle.process.CommandLineArgumentProvider {
    @InputFile @PathSensitive(PathSensitivity.RELATIVE) File file
    Iterable<String> asArguments() { file.text.trim() == "on" ? ["-parameters"] : [] }
}
apply plugin: ParameterPlugin
"""
        if kind == "generated":
            provider = provider.replace('project.file("parameter mode")', 'project.file("build/flags/parameter mode")')
            provider += """
def prepare = tasks.register("stageFlags", Copy) {
    from "parameter mode"
    into "build/flags"
}
tasks.withType(JavaCompile).configureEach { dependsOn prepare }
"""
        config.write_text(base + provider)
    mode.write_text(enabled)
    source.write_text(source.read_text().replace(
        "return Character.toString((char)s.read());",
        'return App.class.getDeclaredMethod("main",String[].class).getParameters()[0].isNamePresent() ? "A" : "B";'))
    env = {**os.environ, "JAVA_HOME": java, "GRADLE_ARGS": "--offline", "XDG_CACHE_HOME": str(tmp_path / "cache")}
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    oracle = tmp_path / "native"
    shutil.copytree(root, oracle)
    common = dict(project_path=str(root), build_java_home=java, java_home=java, timeout=30)

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    for value, expected in ((enabled, "A"), (disabled, "B")):
        (oracle / mode.relative_to(root)).write_text(value)
        native = subprocess.run([gradle, "--offline", "--no-scan", "--no-daemon", "clean", "test", "--tests", "example.ReadyTest"],
                                cwd=oracle, env=env, capture_output=True, text=True, timeout=180)
        assert (native.returncode == 0) == (expected == "A"), native.stdout + native.stderr
        if expected == "B":
            assert "ComparisonFailure" in native.stdout

    async def scenario():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as s:
                async def check():
                    return await call_workflow(s, "java_fast_test", dict(common, tests=["example.ReadyTest"]))

                try:
                    first = await check()
                    assert first.get("passed") and not first.get("compile_backend"), first
                    assert (await check())["compiled_source_count"] == 0
                    started = await call_workflow(s, "java_application", dict(common, action="launch",
                        main_class="example.App", ready_port=port, jdwp_port=reserve_local_port()))
                    assert started["fast_update"]["strategy"] == "jdt_incremental" and http() == "A"
                    for value, expected in ((disabled, "B"), (enabled, "A")):
                        mode.write_text(value)
                        result = await check()
                        assert result.get("failed_count") == int(expected == "B") and not result.get("compile_backend"), result
                        assert http() != expected
                        restarted = await call_workflow(s, "java_application", dict(action="restart", hotswap=False))
                        assert restarted.get("ok") and http() == expected, restarted
                        assert (await check())["compiled_source_count"] == 0
                    if kind == "literal":
                        # Same class and same prefix, but now there's a side effect.
                        marker = tmp_path / "executed.txt"
                        extra = """try {
            java.nio.file.Files.write(java.nio.file.Paths.get(MARKER), new byte[]{1},
                java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND);
        } catch (java.io.IOException ex) { throw new RuntimeException(ex); }"""
                        mode.write_text(enabled.replace('add("-parameters");',
                            'add("-parameters");\n        ' + extra.replace("MARKER", json.dumps(marker.as_posix()))))
                        result = await check()
                        assert result.get("passed") and result.get("compile_backend") == "gradle_native", result
                        assert marker.read_bytes() == b"\x01"
                finally:
                    await s.call_tool("java_application", {"action":"stop"})
    anyio.run(scenario)
