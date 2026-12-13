"""Unlocated processor errors must block both JDT consumers, including warm edits."""

import os
import subprocess
import zipfile
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest
from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture


def _processor(tmp_path, home):
    source = tmp_path / "Gate.java"
    source.write_text("""import java.util.Set;
import javax.annotation.processing.*;
import javax.lang.model.SourceVersion;
import javax.lang.model.element.*;
import javax.tools.Diagnostic.Kind;

@SupportedAnnotationTypes("*") @SupportedSourceVersion(SourceVersion.RELEASE_8)
public class Gate extends AbstractProcessor {
 private boolean last, reported;
 public boolean process(Set<? extends TypeElement> annotations, RoundEnvironment round) {
  Messager m = processingEnv.getMessager();
  if (round.processingOver()) {
   if (last) m.printMessage(Kind.ERROR, "gate");
   if (reported && !round.errorRaised()) m.printMessage(Kind.ERROR, "lost round error");
  }
  for (Element root : round.getRootElements()) for (Element e : root.getEnclosedElements()) {
   if (!e.getSimpleName().contentEquals("SIGNAL")) continue;
   String signal = (String)((VariableElement)e).getConstantValue();
   switch (signal) {
    case "located": m.printMessage(Kind.ERROR, "gate", root); break;
    case "binary": m.printMessage(Kind.ERROR, "gate", processingEnv.getElementUtils().getTypeElement("java.lang.String")); break;
    case "error": m.printMessage(Kind.ERROR, "gate"); break;
    case "final": last = true; continue;
    default: m.printMessage(Kind.WARNING, "gate"); m.printMessage(Kind.NOTE, "gate"); continue;
   }
   reported = true;
  }
  return false;
 }
}""")
    javac = Path(home) / "bin" / ("javac.exe" if os.name == "nt" else "javac")
    subprocess.run([javac, "--release", "8", "-proc:none", source], check=True)
    jar = tmp_path / "gate.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.write(source.with_suffix(".class"), "Gate.class")
        archive.writestr("META-INF/services/javax.annotation.processing.Processor", "Gate\n")
    return jar.as_posix()


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_processor_diagnostics_block_tests_and_application(tmp_path, system):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    root, _, config, source, port = project_fixture(tmp_path, system, False)
    jar = _processor(tmp_path, java)
    if system == "gradle":
        config.write_text(config.read_text() + f"""
dependencies {{
    annotationProcessor files('{jar}')
    testAnnotationProcessor files('{jar}')
}}
""")
    else:
        config.write_text(config.read_text().replace("</dependencies>", f"""
<dependency><groupId>example</groupId><artifactId>gate</artifactId><version>1</version>
<scope>system</scope><systemPath>{jar}</systemPath></dependency></dependencies>"""))
    cache = str(tmp_path / "cache")
    env = {**os.environ, "JAVA_HOME": java, "XDG_CACHE_HOME": cache, "GRADLE_ARGS": "--offline"}
    if os.name == "nt":
        env["LOCALAPPDATA"] = cache
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)
    test_source = root / "src/test/java/example/ReadyTest.java"
    original = source.read_text().replace("public class App {", 'public class App { static final String SIGNAL="error";')

    def edit(signal, version):
        source.write_text(original.replace('"error"', f'"{signal}"').replace(
            "return Character.toString((char)s.read());", f'return "{version}";'))

    def test_signal(signal):
        test_source.write_text(f"""package example;
public class ReadyTest {{
 static final String SIGNAL="{signal}";
 @org.junit.Test public void check() throws Exception {{org.junit.Assert.assertNotNull(App.value());}}
}}""")

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read().decode()

    async def run(phase):
        with (tmp_path / "mcp.log").open("a") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def test():
                    return await call("java_fast_test", **common, tests=["example.ReadyTest"])

                async def launch():
                    return await call("java_application", action="launch", **common, main_class="example.App",
                                      ready_port=port, jdwp_port=reserve_local_port())

                async def restart():
                    return await call("java_application", action="restart", timeout=30)

                try:
                    if phase == "reopen":
                        # An unrelated edit must not hide the error across Worker lifetimes.
                        source.with_name("Next.java").write_text("package example; class Next {}")
                        failed = await test()
                        assert not failed.get("passed") and "gate" in str(failed.get("diagnostics")), failed
                        failed = await launch()
                        error = failed.get("launch_error") or failed
                        assert error.get("error_code") == "JDT_COMPILE_FAILED", failed
                        assert not failed.get("running") and "gate" in str(error.get("diagnostics")), failed
                        edit("ok", "D")
                        assert (await test()).get("passed")
                        app = await launch()
                        assert app.get("startup_state") == "ready" and http() == "D", app
                        return
                    if phase == "reuse":
                        result = await test()
                        assert result.get("passed") and result["compiled_source_count"] == 0, result
                        app = await launch()
                        assert app.get("jdt_bootstrap_reused") and http() == "D", app
                        return
                    test_signal("error")
                    failed = await test()
                    assert failed.get("error_code") == "JDT_TEST_FULL_COMPILE_FAILED", failed
                    assert failed["error_count"] == 1 and "gate" in str(failed["diagnostics"]), failed
                    edit("error", "X")
                    failed = await launch()
                    assert (failed.get("launch_error") or failed).get("error_code") == "JDT_STARTUP_COMPILE_FAILED", failed
                    assert not failed.get("running")
                    test_signal("ok")
                    edit("ok", "A")
                    assert (await test()).get("passed")
                    assert (await test())["compiled_source_count"] == 0
                    app = await launch()
                    assert app.get("startup_state") == "ready" and http() == "A", app

                    test_signal("final")
                    failed = await test()
                    assert failed.get("main_compile_ok") and failed["test_compile_ok"] is False, failed
                    assert failed["error_count"] == 1
                    test_signal("ok")
                    assert (await test()).get("passed")
                    for signal in ("error", "binary", "located"):
                        edit(signal, "B")
                        failed = await test()
                        assert failed.get("main_compile_ok") is False and failed["test_compile_ok"], failed
                        assert failed["error_count"] == 1 and "gate" in str(failed["diagnostics"]), failed
                        if signal == "located":
                            assert "App.java" in str(failed["diagnostics"]), failed
                        failed = await restart()
                        assert failed.get("error_code") == "JDT_COMPILE_FAILED" and http() == "A", failed
                        if signal == "error":
                            assert not (await test()).get("passed")
                            source.with_name("Other.java").write_text("package example; class Other {}")
                            assert (await test()).get("main_compile_ok") is False
                            assert (await restart()).get("error_code") == "JDT_COMPILE_FAILED"
                            assert http() == "A"
                    edit("ok", "C")
                    assert (await test()).get("passed")
                    assert http() == "A"
                    updated = await restart()
                    assert updated.get("ok") and http() == "C", updated
                    edit("error", "X")
                    assert (await test()).get("main_compile_ok") is False
                    assert (await restart()).get("error_code") == "JDT_COMPILE_FAILED"
                    assert http() == "C"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    for phase in ("cold", "reopen", "reuse"):
        anyio.run(run, phase)
