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
def test_boot_compile_actions_keep_processor_inputs_and_other_arguments(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java or not os.environ.get("JOLINK_FAST_TEST_GRADLE"):
        pytest.skip("Gradle and JDK 17 required")
    cache = Path(os.environ.get("GRADLE_USER_HOME", Path.home() / ".gradle"))
    boot = cache / "caches/modules-2/files-2.1/org.springframework.boot"

    def jar(name):
        result = next((boot / name / "3.5.0").glob(f"*/{name}-3.5.0.jar"), None)
        if not result:
            pytest.skip(f"cached Spring Boot 3.5.0 {name} required")
        return result.as_posix()

    root, _, config, source, port = project_fixture(tmp_path, "gradle", False)
    config.write_text(config.read_text().replace("id 'java'", "id 'java'; id 'org.springframework.boot' version '3.5.0'")
                      .replace("='8'", "='17'") + f"""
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
""")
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
    native = subprocess.run([os.environ["JOLINK_FAST_TEST_GRADLE"], "--offline", "--no-daemon",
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
                    if not reopened:
                        return
                    change("second")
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
