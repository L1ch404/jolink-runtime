"""Exercise first-build decisions with real JavaBuilder, Gradle, MCP and HTTP."""
import json
import os
import subprocess
import zipfile
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


def javac_only_processor(root, home):
    source = root / "OnlyJavac.java"
    source.write_text("""import java.util.Set;
import javax.annotation.processing.*;
import javax.lang.model.element.Element;
import javax.lang.model.element.TypeElement;
@SupportedAnnotationTypes("*")
public class OnlyJavac extends AbstractProcessor {
 public boolean process(Set<? extends TypeElement> types, RoundEnvironment round) {
  if (!round.processingOver() && processingEnv.getClass().getName().startsWith("org.eclipse."))
   for (Element source : round.getRootElements())
    processingEnv.getMessager().printMessage(javax.tools.Diagnostic.Kind.ERROR, "JAVAC_NEEDED", source);
  return false;
 }
}""")
    subprocess.run([str(Path(home)/"bin"/("javac.exe" if os.name=="nt" else "javac")),
                    "--release", "8", "-proc:none", str(source)], check=True)
    jar = root / "processor.jar"
    with zipfile.ZipFile(jar, "w") as z:
        z.write(source.with_suffix(".class"), "OnlyJavac.class")
        z.writestr("META-INF/services/javax.annotation.processing.Processor", "OnlyJavac\n")
    return jar.as_posix()


@pytest.mark.mcp_java_e2e
def test_gradle_first_build_decision_crosses_sessions_not_scopes(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    root, _, config, source, port = project_fixture(tmp_path, "gradle", False)
    jar = javac_only_processor(tmp_path, java)
    cache = tmp_path / "cache"
    env = {**os.environ, "JAVA_HOME": java, "XDG_CACHE_HOME": str(cache),
           "GRADLE_ARGS": "--offline", "JOLINK_LOG_LEVEL": "INFO"}
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(cache)
    events = tmp_path / "tasks.txt"
    original = config.read_text() + """
gradle.taskGraph.whenReady { g ->
    file(EVENTS).append(g.allTasks.collect { it.name }.join(',') + '\\n')
}
""".replace("EVENTS", json.dumps(events.as_posix()))
    config.write_text(original + f"dependencies {{ testAnnotationProcessor files('{jar}') }}\n")
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def run(reopen):
        with (tmp_path / f"mcp-{reopen}.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def test():
                    return await call("java_fast_test", **common, tests=["example.ReadyTest"])

                try:
                    before = events.read_text() if reopen else ""
                    first = await test()
                    assert first.get("passed") and first.get("compile_backend") == "gradle_native", first
                    if not reopen:
                        assert events.read_text().count("jolinkExportBuildWorld") == 1
                        assert events.read_text().count("compileTestJava") == 1
                    assert (await test())["compiled_source_count"] == 0
                    app = await call("java_application", **common, action="launch", main_class="example.App",
                                     ready_port=port, jdwp_port=reserve_local_port())
                    assert app.get("ok") and http() == "A", app
                    assert app["fast_update"]["strategy"] == "jdt_incremental"
                    if not reopen:
                        assert events.read_text().count("jolinkExportBuildWorld") == 2
                        assert events.read_text().count("compileTestJava") == 1
                        return
                    assert events.read_text() == before
                    valid = source.read_text()
                    source.write_text(valid.replace("return Character", "return broken + Character"))
                    failed = await call("java_application", action="restart")
                    assert not failed.get("ok") and http() == "A", failed
                    assert events.read_text() == before  # no retry for a warm edit
                    source.write_text(valid)
                    config.write_text(original + f"dependencies {{ annotationProcessor files('{jar}') }}\n")
                    changed = await call("java_application", action="restart", hotswap=False)
                    assert changed.get("ok") and http() == "A", changed
                    assert changed["fast_update"]["strategy"] == "gradle_native", changed
                    assert events.read_text()[len(before):].count("jolinkExportBuildWorld") == 1
                    config.write_text(original)
                    recovered = await test()
                    assert recovered.get("passed") and not recovered.get("compile_backend"), recovered
                    restored = await call("java_application", action="restart", hotswap=False)
                    assert restored.get("ok") and http() == "A", restored
                    assert restored["fast_update"]["strategy"] == "jdt_incremental"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run, False)
    anyio.run(run, True)
