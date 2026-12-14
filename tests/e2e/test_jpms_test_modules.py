"""A test module descriptor can replace the main descriptor or require it."""
import json
import shutil

import anyio
import pytest

from java_support import call_workflow, open_mcp_session, reserve_local_port
from test_jpms_runtime import _fixture, _http, _native, _native_command, _write


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("same_name", [False, True])
def test_explicit_test_module_cold_edits_and_reopen(tmp_path, same_name):
    project, app, source, old_test, expected, java, env = _fixture(tmp_path, "maven", False, True)
    old_test.unlink()
    pom = app / "pom.xml"
    pom.write_text(pom.read_text().replace("3.11.0", "3.16.0").replace("3.2.5", "3.6.1")
                   .replace("junit</groupId><artifactId>junit</artifactId><version>4.13.2",
                            "org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>6.0.3"))
    name = "example.app" if same_name else "example.tests"
    if same_name:
        _write(app / "src/test/resources/example/message.txt", "test-v1")
    edge = "requires jdk.httpserver; opens example;" if same_name else "requires example.app;"
    _write(app / "src/test/java/module-info.java",
           f"module {name} {{ requires org.junit.jupiter.api; opens checks; {edge} }}")
    revision = _write(project / "test-revision.txt", "first")
    test = _write(app / "src/test/java/checks/ViewTest.java", """package checks;
import example.Service;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
public class ViewTest {
 @Test public void check() throws Exception {
  assertEquals("TEST_MODULE", getClass().getModule().getName());
  assertEquals("example.app", Service.class.getModule().getName());
  String value = java.nio.file.Files.readString(java.nio.file.Paths.get(EXPECTED)).trim();
  assertEquals("example.app|none|" + value + "|RESOURCE", Service.describe());
  assertEquals("first", java.nio.file.Files.readString(java.nio.file.Paths.get(REVISION)).trim());
 }
}
""".replace("TEST_MODULE", name).replace("EXPECTED", json.dumps(expected.as_posix()))
   .replace("REVISION", json.dumps(revision.as_posix())).replace("RESOURCE", "test-v1" if same_name else "resource-v1"))
    native = tmp_path / "native"
    shutil.copytree(project, native)
    _native(_native_command(native, "maven", clean=False), native, env, tmp_path / "native.log")
    assert (native / "target/surefire-reports/TEST-checks.ViewTest.xml").is_file()

    port = reserve_local_port()
    common = dict(project_path=str(app), java_home=str(java), build_java_home=str(java), timeout=30)
    if env.get("JOLINK_TEST_MAVEN_SETTINGS"):
        common["maven_settings"] = env["JOLINK_TEST_MAVEN_SETTINGS"]
    launch = dict(common, action="launch", main_class="example.App", ready_port=port,
                  jdwp_port=reserve_local_port(), app_args=[str(port)])

    async def tests(session):
        result = await call_workflow(session, "java_fast_test", dict(common, tests=["checks.ViewTest"]))
        if not result.get("passed") and result.get("test_run_id"):
            result = await call_workflow(session, "java_fast_test",
                                         dict(action="result", test_run_id=result["test_run_id"]), tmp_path / "failure.jsonl")
        assert result.get("passed") and result["tests"] == 1, result
        return result["compiled_source_count"]

    async def scenario():
        with (tmp_path / "stderr.log").open("w") as log:
            async with open_mcp_session(log, environment=env) as session:
                assert await tests(session) > 0
                assert await tests(session) == 0
                revision.write_text("second")
                test.write_text(test.read_text().replace('"first"', '"second"'))
                assert await tests(session) == 1
                try:
                    started = await call_workflow(session, "java_application", launch)
                    assert started["ok"], started
                    assert _http(port) == "example.app|none|v1|resource-v1"
                    source.write_text(source.read_text().replace('"v1"', '"v2"'))
                    expected.write_text("v2")
                    assert await tests(session) == 1
                    assert _http(port) == "example.app|none|v1|resource-v1"
                    restarted = await call_workflow(session, "java_application",
                                                    dict(action="restart", hotswap=False, timeout=30))
                    assert restarted["ok"], restarted
                    assert _http(port) == "example.app|none|v2|resource-v1"
                finally:
                    await session.call_tool("java_application", {"action": "stop"})
            async with open_mcp_session(log, environment=env) as session:
                assert await tests(session) == 0
                revision.write_text("third")
                test.write_text(test.read_text().replace('"second"', '"third"'))
                assert await tests(session) == 1

    anyio.run(scenario)
