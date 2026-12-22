"""Cold compiler compatibility decisions; no backend switch on ordinary edits."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, require_real_mcp_java_e2e, reserve_local_port
from test_build_configuration_mcp import project_fixture
from test_gradle_backend_selection import javac_only_processor


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system,case", [
    ("maven", "plain"), ("gradle", "plain"), ("maven", "hidden-api"), ("maven", "upstream"),
    ("maven", "proc-full"),
])
def test_cold_compiler_choice_is_shared_not_retried_after_a_warm_edit(tmp_path, system, case):
    require_real_mcp_java_e2e()
    major = {"hidden-api": 8, "proc-full": 25}.get(case, 17)
    home = os.getenv(f"JOLINK_TEST_JAVA{major}_HOME")
    if not home:
        pytest.skip(f"JDK {major} required")
    root, app_root, config, source, port = project_fixture(tmp_path, system, case == "upstream")
    if case == "upstream":
        # Maven prepared the producer before the consumer's JDT failure. A
        # retry must restore the full graph, including runtime dependencies.
        lib = root / "lib"
        pom = lib / "pom.xml"
        pom.write_text(pom.read_text().replace("</project>", """<build><plugins><plugin>
          <artifactId>maven-compiler-plugin</artifactId><configuration><implicit>none</implicit></configuration>
          </plugin></plugins></build></project>"""))
        producer = lib / "src/main/java/example/Library.java"
        producer.write_text(producer.read_text().replace("VALUE=42", "VALUE=Integer.parseInt(\"42\")"))
    if case == "hidden-api":
        config.write_text(config.read_text().replace("</plugin>", """
          <configuration><fork>true</fork><compilerArgs><arg>-XDignore.symbol.file</arg></compilerArgs>
          </configuration></plugin>""", 1))
        source.write_text(source.read_text().replace("try(java.io.InputStream",
            "if (sun.invoke.util.Wrapper.INT.wrapperType() != Integer.class) throw new AssertionError(); "
            "try(java.io.InputStream"))
    if case == "proc-full":
        # Same JAR, same --source 8: the compiler JDK decides whether service
        # discovery alone activates the processor. Explicit full must run it.
        jar = javac_only_processor(tmp_path, home)
        config.write_text(config.read_text().replace("<dependencies>", f"""<dependencies>
            <dependency><groupId>example</groupId><artifactId>processor</artifactId><version>1</version>
            <scope>system</scope><systemPath>{jar}</systemPath></dependency>""")
            .replace("</plugin>", "<configuration><proc>full</proc></configuration></plugin>", 1))
    else:
        shutil.copy2(Path(__file__).parents[1] / "fixtures/compiler_compatibility/CapturedCast.java",
                     app_root / "src/main/java")
    env = dict(os.environ, JAVA_HOME=home, XDG_CACHE_HOME=str(tmp_path / "cache"),
               PATH=str(Path(home) / "bin") + os.pathsep + os.environ["PATH"],
               JOLINK_LOG_LEVEL="INFO", GRADLE_ARGS="--offline", MAVEN_ARGS="--offline")
    if os.name == "nt":
        env["LOCALAPPDATA"] = env["XDG_CACHE_HOME"]
    native = tmp_path / "native"
    shutil.copytree(root, native)
    cmd = ([shutil.which("mvn.cmd" if os.name == "nt" else "mvn"), "-o", "-B",
            "-Dtest=example.ReadyTest", "-Dsurefire.failIfNoSpecifiedTests=false", "test"] if system == "maven" else
           [str(native / ("gradlew.bat" if os.name == "nt" else "gradlew")),
            "--offline", "test", "--tests", "example.ReadyTest"])
    result = subprocess.run(cmd, cwd=native, env=env, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    common = dict(project_path=str(app_root), java_home=home, build_java_home=home, build_system=system, timeout=30)
    backend = system + "_native"

    def http():
        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            return response.read()

    async def scenario(reopen):
        log = tmp_path / f"mcp-{reopen}.log"
        with log.open("w") as stream:
            async with open_mcp_session(stream, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                async def test():
                    return await call("java_fast_test", **common, tests=["example.ReadyTest"])

                try:
                    cold = await test()
                    assert cold.get("passed") and cold.get("compile_backend") == backend, cold
                    report = await call("java_fast_test", action="result", test_run_id=cold["test_run_id"])
                    details = report["compile_details"]
                    assert details["backend"] == backend
                    assert details["environment"]["test_jvm"]["started"]
                    assert ("native_fallback" in details.get("timing_ms", {})) == (not reopen)
                    assert "diagnostic" not in cold
                    if reopen:
                        assert "fallback_file" not in details
                    else:
                        evidence = json.loads(Path(details["fallback_file"]).read_text(encoding="utf-8"))
                        assert evidence["outcome"] == "recovered"
                        assert evidence["operation_id"] == cold["test_run_id"]
                    if reopen:
                        assert cold["compiled_source_count"] == 0
                    assert (await test())["compiled_source_count"] == 0
                    app = await call("java_application", **common, action="launch", main_class="example.App",
                                     ready_port=port, jdwp_port=reserve_local_port())
                    assert app.get("startup_state") == "ready" and app["fast_update"]["strategy"] == backend, app
                    assert http() == b"A"
                    saved = list((tmp_path / "cache").rglob("summary.json"))
                    assert len(saved) == 2  # No new diagnostics from warm tests or reopening.
                    if reopen:
                        # Resource preparation can re-export the model without
                        # changing the compiler. Do not re-try the failed JDT build.
                        (app_root / "resourcesA/value.txt").write_text("A updated")
                        refreshed = await test()
                        assert refreshed.get("passed") and refreshed.get("compile_backend") == backend, refreshed
                        restarted = await call("java_application", action="restart", timeout=30, hotswap=False)
                        assert restarted.get("applied") and http() == b"A", restarted
                        source.write_text(source.read_text().replace("return Character", 'if (true) return "B"; return Character'))
                        assert (await test()).get("failed_count") == 1
                        assert http() == b"A"
                        updated = await call("java_application", action="restart", hotswap=False)
                        assert updated.get("applied") and http() == b"B", updated
                        # A new build configuration is a new decision, not a
                        # permanent "use native" flag attached to a project path.
                        if case == "proc-full":
                            config.write_text(config.read_text().replace("<proc>full</proc>", ""))
                        else:
                            (app_root / "src/main/java/CapturedCast.java").unlink()
                            config.write_text(config.read_text() + "\n")
                        source.write_text(source.read_text().replace('if (true) return "B"; ', ""))
                        recovered = await test()
                        assert recovered.get("passed") and not recovered.get("compile_backend"), recovered
                        restored = await call("java_application", action="restart", hotswap=False, timeout=30)
                        assert restored["fast_update"]["strategy"] == "jdt_incremental" and http() == b"A", restored
                finally:
                    await session.call_tool("java_application", {"action": "stop"})
        assert log.read_text().count(f"{system}.backend.retry ") == (0 if reopen else 2)

    anyio.run(scenario, False)
    anyio.run(scenario, True)


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
def test_two_failed_compilers_never_pin_a_backend(tmp_path, system):
    require_real_mcp_java_e2e()
    java = os.environ.get("JOLINK_TEST_JAVA17_HOME")
    if not java:
        pytest.skip("JDK 17 required")
    root, _, _, source, port = project_fixture(tmp_path, system, False)
    cache = tmp_path / "cache"
    env = {**os.environ, "JAVA_HOME": java, "GRADLE_ARGS": "--offline",
           "XDG_CACHE_HOME": str(cache), "JOLINK_LOG_LEVEL": "INFO"}
    if os.name == "nt":
        env["LOCALAPPDATA"] = str(cache)
    common = dict(project_path=str(root), java_home=java, build_java_home=java, timeout=30)
    test = dict(common, tests=["example.ReadyTest"])
    launch = dict(common, action="launch", main_class="example.App", ready_port=port,
                  jdwp_port=reserve_local_port())
    valid = source.read_text()
    broken = valid.replace("return Character", "return missing + Character")
    source.write_text(broken)

    async def run():
        with (tmp_path / "mcp.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                async def call(tool, **args):
                    return await call_workflow(session, tool, args, tmp_path / "calls.jsonl")

                try:
                    failed = await call("java_fast_test", **test)
                    assert failed.get("error_code") == "JDT_TEST_FULL_COMPILE_FAILED", failed
                    assert failed["diagnostics"] and "missing" in str(failed["diagnostics"])
                    assert failed[system + "_error_code"] == system.upper() + "_NATIVE_COMPILE_FAILED"
                    assert "missing" in failed["diagnostic"]["first_error"]
                    assert "diagnostic_file" in json.dumps(failed)[:1500]
                    result = await call("java_fast_test", action="result", test_run_id=failed["test_run_id"])
                    test_details = result["compile_details"]
                    assert not test_details["environment"]["test_jvm"]["started"]
                    failed = await call("java_application", **launch)
                    error = failed.get("launch_error") or failed
                    assert error.get("error_code") == "JDT_STARTUP_COMPILE_FAILED", failed
                    assert error[system + "_error_code"] == system.upper() + "_NATIVE_COMPILE_FAILED"
                    assert "missing" in error["diagnostic"]["first_error"]
                    assert "diagnostic_file" in json.dumps(failed)[:1500]
                    assert "build_log_tail" not in failed and "log_tail" not in failed.get("build", {})
                    status = await call("java_status", action="status", details=True)
                    assert not status["launch_error"]["compile_details"]["environment"]["application_jvm"]["started"]
                    archive = {}
                    compact = await call("java_status", action="status")
                    for data, owner, summary in (
                        (result, result["test_run_id"], compact["fast_test"]),
                        (status["launch_error"], status["attempt_id"], compact["launch_error"]),
                    ):
                        d = data["diagnostic"]
                        assert d["stage"] == "native_fallback"
                        assert d["native_failure"]["return_code"] != 0
                        assert "missing" in str(d["native_failure"]["first_errors"]), d
                        assert "App.java" in summary["diagnostic"]["first_error"]
                        assert summary["diagnostic"]["diagnostic_file"] == d["diagnostic_file"]
                        assert "native_failure" not in summary["diagnostic"]
                        path = Path(d["diagnostic_file"])
                        assert json.loads(path.read_text(encoding="utf-8"))["operation_id"] == owner
                        log_copy = Path(data["compile_log"])
                        assert log_copy.parent == path.parent and "missing" in log_copy.read_text(encoding="utf-8")
                        archive[path] = path.read_bytes()
                        archive[log_copy] = log_copy.read_bytes()
                    assert len(archive) == 4
                    for info in (test_details, status["launch_error"]["compile_details"]):
                        assert info["backend"] == system + "_native"
                        assert info["environment"]["worker_java"]["major"] >= 21
                        assert info["environment"]["main"]["compiler_jdk"]
                        times = info["timing_ms"]
                        assert times["workspace_cleanup"] >= 0
                        assert times["worker_start"] > 0 and times["jdt_compile"] > 0
                        assert times["native_fallback"] >= times["native_compile"] > 0
                    assert not list(cache.rglob("build-world.json"))
                    source.write_text(valid)
                    assert (await call("java_fast_test", **test)).get("passed")
                    app = await call("java_application", **launch)
                    assert app.get("startup_state") == "ready" and app["fast_update"]["strategy"] == "jdt_incremental", app
                    source.write_text(broken)
                    typo = await call("java_fast_test", **test)
                    assert typo.get("error_code") == "JDT_TEST_COMPILE_FAILED" and "diagnostic" not in typo
                    assert (await call("java_application", action="restart")).get("error_code") == "JDT_COMPILE_FAILED"
                    assert len(list(cache.rglob("summary.json"))) == 2
                    assert all(path.read_bytes() == old for path, old in archive.items())
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                        assert response.read() == b"A"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})

    anyio.run(run)
    assert (tmp_path / "mcp.log").read_text().count(f"{system}.backend.retry ") == 2
