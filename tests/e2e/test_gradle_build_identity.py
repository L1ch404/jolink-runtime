"""Build identity must survive API removal without confusing composite projects."""

import os
import subprocess
from pathlib import Path

import pytest

from java_support import require_real_mcp_java_e2e
from jolink_runtime.launch.gradle_probe import GradleArguments, ProductGradleProbe
from test_lombok_configuration import _write


pytestmark = pytest.mark.mcp_java_e2e


@pytest.mark.parametrize("included", [False, True])
@pytest.mark.parametrize("scope", ["runtime", "test"])
def test_resolved_projects_preserve_build_identity(tmp_path, included, scope, additional_exec=False):
    require_real_mcp_java_e2e()
    gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
    if not gradle:
        pytest.skip("JOLINK_FAST_TEST_GRADLE is required")
    project = tmp_path / "project"
    _write(project / "settings.gradle", "rootProject.name='root'; include 'lib'\n" + (
        "includeBuild('foreign') { dependencySubstitution { substitute module('example:foreign') using project(':lib') } }\n"
        if included else ""))
    _write(project / "build.gradle", """allprojects { apply plugin: 'java'; java {sourceCompatibility='17'; targetCompatibility='17'} }
dependencies { implementation project(':lib') }
def producedMain = tasks.register('produceMainName') {
 outputs.file(layout.buildDirectory.file('main-name.txt'))
 doLast { throw new GradleException('entry-point producer must not execute') }
}
tasks.register('lazyExec', JavaExec) {
 mainClass = producedMain.map { it.outputs.files.singleFile.text }
 classpath = sourceSets.main.runtimeClasspath
}
""" + ("dependencies { implementation 'example:foreign:1' }\n" if included else ""))
    if additional_exec:
        build = project / "build.gradle"
        build.write_text(build.read_text() + "\ntasks.register('anotherExec', JavaExec) { mainClass='example.App'; classpath=sourceSets.main.runtimeClasspath }\n")
    _write(project / "lib/src/main/java/example/Library.java", "package example; public class Library {}")
    _write(project / "src/main/java/example/App.java", "package example; public class App {public static void main(String[] args){}}")
    _write(project / "src/test/java/example/AppTest.java", "package example; public class AppTest {}")
    if included:
        _write(project / "foreign/settings.gradle", "rootProject.name='foreign'; include 'lib'")
        _write(project / "foreign/lib/build.gradle", "plugins { id 'java' }; group='example'; version='1'")
        _write(project / "foreign/lib/src/main/java/foreign/Library.java", "package foreign; public class Library {}")
    probe = ProductGradleProbe.load()
    prepared = probe.prepare(tmp_path / "probe", scope=scope)
    command = probe.command(wrapper=Path(gradle), prepared=prepared, arguments=GradleArguments(offline=True),
                            main_class="example.App" if scope == "runtime" else None,
                            tests=("example.AppTest",) if scope == "test" else ())
    result = subprocess.run(command, cwd=project, env=os.environ, capture_output=True, text=True, timeout=180)
    (tmp_path / "probe.log").write_text(result.stdout + result.stderr)
    assert result.returncode == 0, result.stdout + result.stderr
    model = probe.load_model(prepared)
    assert {item["projectPath"] for item in model["modules"]} == {":", ":lib"}
    expected = {str(project), str(project / "lib")}
    if included:
        expected.add(str(project / "foreign/lib"))
        assert model["compositeCompilation"]
    assert {item["projectDirectory"] for item in model["modules"]} == expected
    assert {facts["projectDirectory"] for facts in model["projectArtifacts"].values()
            if facts["projectDirectory"] != str(project)} == expected - {str(project)}
    if scope == "runtime":
        if additional_exec:
            assert model["runtimeLaunch"]["taskPath"] == ":anotherExec"
        else:
            assert "runtimeLaunch" not in model
    assert not (project / "build/main-name.txt").exists()


def test_multiple_javaexec_tasks_do_not_force_entry_point_evaluation(tmp_path):
    test_resolved_projects_preserve_build_identity(tmp_path, False, "runtime", additional_exec=True)
