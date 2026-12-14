from __future__ import annotations

import zipfile
import io
import hashlib
import threading
import time
import socket
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from jolink_runtime.adapters.java.jdwp_adapter import JavaRuntime
from jolink_runtime.core.models import RuntimeAction
from jolink_runtime.core.dispatcher import Dispatcher
from jolink_runtime.launch.fast_test import (
    FastTestAssets,
    FastTestError,
    complete_test_runtime_classpath,
    detect_test_framework,
    FastTestRunner,
)
from jolink_runtime.launch.fast_test_manager import (
    FastTestManager,
    FastTestManagerError,
    TestAttempt as FastTestAttempt,
    _redacted_build_log_tail,
)
from jolink_runtime.launch.jdt_compile_session import JdtCompileError
from jolink_runtime.launch.process_supervisor import (
    AttemptToken,
    OperationResult,
)
from jolink_runtime.launch.process_tree import TerminationReport
from jolink_runtime.launch.maven_probe import MavenProbeError, PreparedMavenProbe, ProductMavenProbe
from jolink_runtime.launch.maven_compile_scope import compiler_parameters, compiler_scope
from jolink_runtime.launch.gradle_probe import (
    GradleArguments,
    ProductGradleProbe,
    gradle_configuration_environment_names,
    gradle_configuration_inputs,
)
from jolink_runtime.server.tool_schema import (
    JAVA_APPLICATION_INPUT_SCHEMA,
    JAVA_DEBUGGER_INPUT_SCHEMA,
    JAVA_FAST_TEST_INPUT_SCHEMA,
)


def test_fast_test_assets_are_locked_java8_bytecode() -> None:
    assets = FastTestAssets.load()

    with zipfile.ZipFile(assets.runner_jar) as archive:
        majors = {
            int.from_bytes(archive.read(name)[6:8], "big")
            for name in archive.namelist()
            if name.endswith(".class")
        }

    assert majors == {52}
    assert assets.java_minimum == 8
    assert assets.runner_main_class.endswith(".TestRunner")


@pytest.mark.parametrize("name", ["preparation-mapping.xml", "development-mapping.xml"])
def test_probe_packages_its_development_preparation_mapping(name):
    resource = "META-INF/jolink/" + name
    source = Path(__file__).resolve().parents[2] / "java/maven-probe/src/main/resources" / resource
    with zipfile.ZipFile(io.BytesIO(ProductMavenProbe.load().jar)) as archive:
        assert archive.read(resource).replace(b"\r\n", b"\n") == source.read_bytes().replace(b"\r\n", b"\n")


def test_development_mapping_only_skips_named_cleanup_goals():
    with zipfile.ZipFile(io.BytesIO(ProductMavenProbe.load().jar)) as archive:
        mapping = ET.fromstring(archive.read("META-INF/jolink/development-mapping.xml"))
    skipped = set()
    for entry in mapping.findall("./pluginExecutions/pluginExecution"):
        if entry.find("action/ignore") is None:
            continue
        selector = entry.find("pluginExecutionFilter")
        group, artifact = selector.findtext("groupId"), selector.findtext("artifactId")
        assert group and artifact and selector.findall("goals/goal")
        skipped.update((group, artifact, goal.text) for goal in selector.findall("goals/goal"))

    for group in ("com.github.hazendaz.maven", "com.github.dantwining.whitespace-maven-plugin"):
        for goal in ("trim", "verify"):
            assert (group, "whitespace-maven-plugin", goal) in skipped
    for group in ("com.coveo", "com.spotify.fmt"):
        assert (group, "fmt-maven-plugin", "format") in skipped
    assert ("io.spring.javaformat", "spring-javaformat-maven-plugin", "apply") in skipped
    assert ("net.revelc.code", "impsort-maven-plugin", "sort") in skipped
    # The same plugin also produces resources. Never opt those goals out.
    assert ("org.codehaus.mojo", "license-maven-plugin", "update-file-header") in skipped
    for goal in ("add-third-party", "aggregate-add-third-party", "download-licenses"):
        assert ("org.codehaus.mojo", "license-maven-plugin", goal) not in skipped


def test_product_probe_creates_private_mirror_safe_settings(
    tmp_path: Path,
) -> None:
    source = tmp_path / "settings.xml"
    source.write_text(
        """<settings xmlns="http://maven.apache.org/SETTINGS/1.0.0">
  <mirrors><mirror><id>corp</id><url>https://example.invalid</url>
    <mirrorOf>*</mirrorOf></mirror></mirrors>
</settings>\n""",
        encoding="utf-8",
    )
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    probe = ProductMavenProbe.load()

    prepared = probe.prepare(
        attempt_directory=attempt,
        source_settings=source,
        local_repository=tmp_path / "repo",
        offline=False,
    )

    rendered = prepared.settings_file.read_text(encoding="utf-8")
    assert f"!{prepared.repository_id}" in rendered
    assert prepared.repository_id in rendered
    assert probe.goal == prepared.goal
    assert prepared.output_directory.is_dir()
    assert (
        tmp_path
        / "repo/io/jolink/jolink-maven-probe"
        / probe.version
        / f"jolink-maven-probe-{probe.version}.jar"
    ).is_file()


def test_product_probe_accepts_crlf_pom_but_rejects_changed_content() -> None:
    probe = ProductMavenProbe.load()
    crlf = probe.pom.replace(b"\n", b"\r\n")

    loaded = ProductMavenProbe(
        lock=probe.lock,
        jar=probe.jar,
        pom=crlf,
    )
    assert b"\r\n" not in loaded.pom

    changed = probe.pom + b"<!-- changed -->\n"
    with pytest.raises(MavenProbeError) as captured:
        ProductMavenProbe(
            lock=probe.lock,
            jar=probe.jar,
            pom=changed,
        )
    assert captured.value.error_code == "MAVEN_PROBE_INTEGRITY_MISMATCH"
    assert captured.value.context == {
        "artifact": "maven-build-world-probe.pom",
        "expected_sha256": probe.lock["maven_probe"]["pom_sha256"],
        "actual_sha256": hashlib.sha256(changed).hexdigest(),
    }


def test_product_gradle_probe_assets_are_content_checked(
    tmp_path: Path,
) -> None:
    probe = ProductGradleProbe.load()

    prepared = probe.prepare(tmp_path / "attempt")

    assert prepared.probe_jar.is_file()
    assert prepared.probe_sha256 == probe.sha256
    assert prepared.task_name.endswith(probe.sha256[:12])
    if os.name != "nt":  # Windows chmod does not implement POSIX owner bits.
        assert prepared.init_script.stat().st_mode & 0o777 == 0o600

    runtime = probe.prepare(tmp_path / "runtime-attempt", scope="runtime")
    command = probe.command(
        wrapper=tmp_path / "gradlew", prepared=runtime, arguments=GradleArguments(offline=True)
    )
    assert "-Djolink.gradle.scope=runtime" in command
    assert "--offline" in command
    runtime.output_file.write_text("private", encoding="utf-8")
    started = runtime.output_file.with_name(f"{runtime.output_file.name}.started")
    started.write_text("started", encoding="utf-8")
    probe.cleanup(runtime)
    assert not runtime.init_script.exists()
    assert not runtime.output_file.exists()
    assert not started.exists()


def test_gradle_freshness_tracks_optional_configuration_and_environment(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("GRADLE_USER_HOME", str(tmp_path / "gradle-home"))
    monkeypatch.setenv("ORG_GRADLE_PROJECT_privateRepo", "configured")

    inputs = gradle_configuration_inputs(project)

    assert (
        project / "gradle/libs.versions.toml"
    ).resolve(strict=False) in inputs
    assert (project / "gradle/wrapper/gradle-wrapper.jar").resolve(
        strict=False
    ) in inputs
    key = "ORG_GRADLE_PROJECT_privateRepo"
    assert (key.upper() if os.name == "nt" else key) in (
        gradle_configuration_environment_names()
    )


def test_framework_detection_uses_project_runtime_classes(
    tmp_path: Path,
) -> None:
    junit4 = tmp_path / "junit4"
    (junit4 / "org/junit/runner").mkdir(parents=True)
    (junit4 / "org/junit/runner/JUnitCore.class").write_bytes(b"class")
    assert detect_test_framework((junit4,)) == "junit4"
    legacy = tmp_path / "junit3"
    (legacy / "junit/framework").mkdir(parents=True)
    for cls in ("TestSuite", "TestResult"):
        (legacy / "junit/framework" / (cls + ".class")).touch()
    assert detect_test_framework((legacy,)) == "junit3"
    assert detect_test_framework((legacy, junit4)) == "junit4"

    junit5 = tmp_path / "junit5"
    for relative in (
        "org/junit/platform/launcher/core/LauncherFactory.class",
        "org/junit/platform/engine/discovery/DiscoverySelectors.class",
        "org/junit/platform/launcher/listeners/SummaryGeneratingListener.class",
    ):
        output = junit5 / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"class")
    assert detect_test_framework((junit4, junit5)) == "auto"

    testng = tmp_path / "testng"
    for relative in (
        "org/testng/TestNG.class",
        "org/testng/TestListenerAdapter.class",
        "org/testng/xml/XmlSuite.class",
    ):
        output = testng / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"class")
    assert detect_test_framework((testng,)) == "testng"
    assert detect_test_framework((junit4, testng)) == "auto"

    with pytest.raises(FastTestError) as captured:
        detect_test_framework((tmp_path / "missing",))
    assert captured.value.error_code == "TEST_FRAMEWORK_UNAVAILABLE"


def test_fast_test_adds_exact_maven_junit_platform_launcher_companion(
    tmp_path: Path,
) -> None:
    platform = tmp_path / "repository/org/junit/platform"
    engine = (
        platform
        / "junit-platform-engine/1.7.2/junit-platform-engine-1.7.2.jar"
    )
    launcher = (
        platform
        / "junit-platform-launcher/1.7.2/junit-platform-launcher-1.7.2.jar"
    )
    engine.parent.mkdir(parents=True)
    launcher.parent.mkdir(parents=True)
    with zipfile.ZipFile(engine, "w") as archive:
        archive.writestr(
            "org/junit/platform/engine/TestEngine.class", b"class"
        )
        archive.writestr(
            "org/junit/platform/engine/discovery/DiscoverySelectors.class",
            b"class",
        )
    with zipfile.ZipFile(launcher, "w") as archive:
        archive.writestr(
            "org/junit/platform/launcher/core/LauncherFactory.class",
            b"class",
        )
        archive.writestr(
            "org/junit/platform/launcher/listeners/"
            "SummaryGeneratingListener.class",
            b"class",
        )

    completed = complete_test_runtime_classpath((engine,))

    assert completed == (engine.resolve(), launcher.resolve())
    assert detect_test_framework(completed) == "junit5"


def test_fast_test_uses_the_nearest_compatible_junit_launcher_version(
    tmp_path: Path,
) -> None:
    platform = tmp_path / "repository/org/junit/platform"
    engine = (
        platform
        / "junit-platform-engine/1.7.2/junit-platform-engine-1.7.2.jar"
    )
    launcher = (
        platform
        / "junit-platform-launcher/1.8.2/junit-platform-launcher-1.8.2.jar"
    )
    engine.parent.mkdir(parents=True)
    launcher.parent.mkdir(parents=True)
    with zipfile.ZipFile(engine, "w") as archive:
        archive.writestr(
            "org/junit/platform/engine/TestEngine.class", b"class"
        )
    with zipfile.ZipFile(launcher, "w") as archive:
        archive.writestr(
            "org/junit/platform/launcher/core/LauncherFactory.class",
            b"class",
        )
        archive.writestr(
            "org/junit/platform/launcher/listeners/"
            "SummaryGeneratingListener.class",
            b"class",
        )

    assert complete_test_runtime_classpath((engine,)) == (
        engine.resolve(),
        launcher.resolve(),
    )


def test_fast_test_rejects_a_different_junit_platform_major(
    tmp_path: Path,
) -> None:
    platform = tmp_path / "repository/org/junit/platform"
    engine = (
        platform
        / "junit-platform-engine/1.7.2/junit-platform-engine-1.7.2.jar"
    )
    launcher = (
        platform
        / "junit-platform-launcher/2.0.0/junit-platform-launcher-2.0.0.jar"
    )
    engine.parent.mkdir(parents=True)
    launcher.parent.mkdir(parents=True)
    with zipfile.ZipFile(engine, "w") as archive:
        archive.writestr(
            "org/junit/platform/engine/TestEngine.class", b"class"
        )
    with zipfile.ZipFile(launcher, "w") as archive:
        archive.writestr(
            "org/junit/platform/launcher/core/LauncherFactory.class",
            b"class",
        )
        archive.writestr(
            "org/junit/platform/launcher/listeners/"
            "SummaryGeneratingListener.class",
            b"class",
        )

    assert complete_test_runtime_classpath((engine,)) == (engine.resolve(),)


def test_fast_test_manager_starts_idle_and_closes() -> None:
    manager = FastTestManager()
    assert manager.status() == {
        "ok": True,
        "status": "idle",
        "test_compile_ready": False,
    }
    assert manager.close() is True


def test_runtime_classpath_preserves_optional_missing_entries_and_order(tmp_path):
    missing_output = tmp_path / "classes/unused-language"
    missing_jar = tmp_path / "optional.jar"
    junit = tmp_path / "junit"
    for relative in ("org/junit/Test.class", "org/junit/runner/JUnitCore.class"):
        file = junit / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"class")
    paths = complete_test_runtime_classpath((missing_output, junit, missing_jar))
    assert paths == (missing_output.resolve(), junit.resolve(), missing_jar.resolve())
    assert detect_test_framework(paths) == "junit4"
    assert not missing_output.exists() and not missing_jar.exists()


def test_missing_runtime_framework_still_has_a_meaningful_failure(tmp_path):
    paths = complete_test_runtime_classpath((tmp_path / "missing-junit.jar",))
    with pytest.raises(FastTestError) as error:
        detect_test_framework(paths)
    assert error.value.error_code == "TEST_FRAMEWORK_UNAVAILABLE"


@pytest.mark.parametrize("invalid", ["", "bad\nvalue", "bad\rvalue", "bad\x00value"])
def test_runner_still_rejects_invalid_arguments(tmp_path, invalid):
    with pytest.raises(FastTestError) as error:
        FastTestRunner().run(java_executable=Path("java"), classpath=(), selectors=("example.Test",),
                             working_directory=tmp_path, attempt_directory=tmp_path / "attempt",
                             timeout_seconds=5, owner=AttemptToken("invalid_arg", 1), jvm_arguments=(invalid,))
    assert error.value.error_code == "TEST_JVM_ARGUMENTS_INVALID"


def test_runner_reports_an_unusable_working_directory_without_starting_java(tmp_path):
    directory = tmp_path / "not-a-directory"
    directory.write_text("existing file")
    class Supervisor:
        def run(self, *args, **kwargs):
            pytest.fail("must not launch a process with invalid cwd")
    runner = FastTestRunner(Supervisor())
    with pytest.raises(FastTestError) as error:
        runner.run(java_executable=Path("java"), classpath=(), selectors=("example.Test",),
                   working_directory=directory, attempt_directory=tmp_path / "attempt",
                   timeout_seconds=5, owner=AttemptToken("bad_working_directory", 1))
    assert error.value.error_code == "TEST_WORKING_DIRECTORY_UNAVAILABLE"
    assert error.value.context["working_directory"] == str(directory)


def test_fast_test_manager_rejects_unknown_build_system(tmp_path: Path) -> None:
    manager = FastTestManager()
    try:
        with pytest.raises(FastTestManagerError) as captured:
            manager.start(
                project_path=tmp_path,
                source_files=(),
                tests=("example.AppTest#works",),
                timeout_seconds=30,
                build_system="ant",
            )
        assert captured.value.error_code == "INVALID_ARGUMENT"
        assert captured.value.context == {"argument": "build_system"}
    finally:
        manager.close()


def test_fast_test_attempt_reports_source_count_without_bulk_inventory(tmp_path: Path) -> None:
    attempt = FastTestAttempt(
        test_run_id="test_compiled_identity",
        generation=1,
        owner=AttemptToken("test_compiled_identity", 1),
        project_path=tmp_path,
        source_files=("src/test/java/example/AppTest.java",),
        tests=("example.AppTest#works",),
        timeout_seconds=30,
        compiled_source_count=1,
        compiled_source_units=("test-src/example/AppTest.java",),
    )

    snapshot = attempt.snapshot()

    assert snapshot["compiled_source_count"] == 1
    assert "compiled_source_units" not in snapshot
    assert attempt.compiled_source_units == ("test-src/example/AppTest.java",)
    assert snapshot["build_system"] == "auto"


def test_fast_test_bootstrap_log_tail_is_bounded_and_redacted(
    tmp_path: Path,
) -> None:
    log = tmp_path / "build.log"
    log.write_text(
        "[INFO] compiling\n"
        "Authorization: Bearer secret-value\n"
        "https://user:password@example.invalid/repository\n"
        "[ERROR] ordinary failure\n",
        encoding="utf-8",
    )

    tail = _redacted_build_log_tail(log)

    rendered = "\n".join(tail)
    assert "secret-value" not in rendered
    assert "user:password" not in rendered
    assert "ordinary failure" in rendered


def test_fast_test_accepts_shared_test_compile_source_target_encoding() -> None:
    project = ET.fromstring(
        """
<project>
  <properties><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
  <build><plugins><plugin>
    <artifactId>maven-compiler-plugin</artifactId>
    <configuration><source>1.8</source><target>1.8</target><encoding>UTF-8</encoding></configuration>
    <executions><execution><goals><goal>testCompile</goal></goals><configuration>
      <source>1.8</source><target>1.8</target><encoding>UTF-8</encoding>
    </configuration></execution></executions>
  </plugin></plugins></build>
</project>
"""
    )
    manager = FastTestManager()
    try:
        unsupported = manager._unshared_test_compiler_configuration(
            compiler_scope(project, test=True, configuration=ET.tostring(
                project.find(".//executions/execution/configuration"), encoding="unicode")),
            (
                "testCompile.source",
                "testCompile.target",
                "testCompile.encoding",
            ),
            compiler_model={"source_level": 8, "target_level": 8},
        )
        assert unsupported == []
        project.find(
            ".//executions/execution/configuration/target"
        ).text = "11"
        unsupported = manager._unshared_test_compiler_configuration(
            compiler_scope(project, test=True, configuration=ET.tostring(
                project.find(".//executions/execution/configuration"), encoding="unicode")),
            ("testCompile.target",),
            compiler_model={"source_level": 8, "target_level": 8},
        )
        assert unsupported == ["testCompile.target"]
    finally:
        manager.close()




def test_fast_test_schema_exposes_independent_test_intent() -> None:
    actions = JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["action"]["enum"]
    assert actions == ["run", "cancel", "result"]
    assert "test" not in JAVA_APPLICATION_INPUT_SCHEMA["properties"]["action"]["enum"]
    assert "tests" not in JAVA_APPLICATION_INPUT_SCHEMA["properties"]
    assert "tests" in JAVA_FAST_TEST_INPUT_SCHEMA["properties"]
    assert JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["build_system"][
        "enum"
    ] == ["maven", "gradle"]
    assert "build_system" not in JAVA_DEBUGGER_INPUT_SCHEMA["properties"]
    assert "test_run_id" in JAVA_FAST_TEST_INPUT_SCHEMA["properties"]
    assert "test_run_id" not in JAVA_DEBUGGER_INPUT_SCHEMA["properties"]
    description = JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["project_path"][
        "description"
    ]
    assert "Gradle Wrapper" in description


def test_runtime_status_exposes_headless_fast_test_state() -> None:
    runtime = JavaRuntime()
    try:
        action = RuntimeAction(action="status")
        action._product_status = True
        payload = runtime.status(action).data
        assert payload["process_state"] == "absent"
        assert payload["fast_test"]["status"] == "idle"
    finally:
        runtime.close()


def test_fast_test_status_is_product_only_not_legacy_lineage() -> None:
    dispatcher = Dispatcher()
    product = dispatcher.dispatch("java_status", {"action": "status"})
    legacy = dispatcher.dispatch("java_runtime", {"action": "status"})
    try:
        assert product["fast_test"]["status"] == "idle"
        assert "fast_test" not in legacy
    finally:
        dispatcher.close_all_sessions()


def test_cancel_interrupts_an_inflight_jdt_compile(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source_root = tmp_path / "src/main/java"
    source = source_root / "example/App.java"
    source.parent.mkdir(parents=True)
    source.write_text("package example; class App {}\n", encoding="utf-8")
    entered = threading.Event()
    interrupted = threading.Event()

    class Compiler:
        ready = True
        source_roots = (source_root,)
        test_source_roots = ()

        @staticmethod
        def workspace_source_changes():
            return (source.resolve(),)

        def compile(self, _sources):
            entered.set()
            assert interrupted.wait(5)
            self.ready = False
            raise JdtCompileError("FAST_TEST_CANCELLED", "cancelled")

        @staticmethod
        def interrupt(_reason):
            interrupted.set()

        @staticmethod
        def close():
            return True

    compiler = Compiler()
    project = SimpleNamespace(
        project_root=tmp_path,
        module_root=tmp_path,
        compiler=compiler,
        close=lambda: True,
    )
    manager = FastTestManager()
    manager._project = project
    monkeypatch.setattr(manager, "_ensure_project", lambda _attempt: project)

    started = manager.start(
        project_path=tmp_path,
        source_files=("src/main/java/example/App.java",),
        tests=("example.AppTest#works",),
        timeout_seconds=30,
        short_wait_seconds=0,
    )
    assert entered.wait(5)

    cancelled = manager.cancel(started["test_run_id"])
    deadline = time.monotonic() + 5
    while manager.status()["status"] not in {"cancelled", "failed"}:
        assert time.monotonic() < deadline
        time.sleep(0.01)

    assert interrupted.is_set()
    assert cancelled["status"] == "cancel_requested"
    assert manager.status()["status"] == "cancelled"
    assert manager.status()["error_code"] == "TEST_CANCELLED"
    manager.close()


@pytest.mark.parametrize("cancel_requested", [False, True])
def test_runner_exit_distinguishes_cancellation_from_failure(tmp_path, monkeypatch, cancel_requested):
    attempt = FastTestAttempt(
        test_run_id="test-cancel-result", generation=1,
        owner=AttemptToken("test-cancel-result", 1), project_path=tmp_path,
        source_files=(), tests=("ExampleTest",), timeout_seconds=30,
    )
    compiler = SimpleNamespace(
        ready=True, working_compile_state="valid", source_roots=(), test_source_roots=(),
        workspace_source_changes=lambda: (), output_directory=tmp_path, test_output_directory=tmp_path,
    )
    project = SimpleNamespace(
        compiler=compiler, project_root=tmp_path, module_root=tmp_path, session_root=tmp_path,
        test_java_executable=tmp_path / "java", test_framework="junit4",
        runtime_classpath=(), test_working_directory=tmp_path, runner_environment={}, runner_jvm_arguments=(),
        test_run_order="",
    )
    manager = FastTestManager()
    monkeypatch.setattr(manager, "_ensure_project", lambda _attempt: project)
    def runner_exit(**_kwargs):
        attempt.cancel_requested = cancel_requested
        raise FastTestError("TEST_RUNNER_FAILED", "no terminal result", context={"return_code":143})
    monkeypatch.setattr(manager._runner, "run", runner_exit)
    try:
        manager._run_attempt(attempt)
        assert attempt.state == ("cancelled" if cancel_requested else "failed")
        assert attempt.result["error_code"] == ("TEST_CANCELLED" if cancel_requested else "TEST_RUNNER_FAILED")
    finally:
        manager.close()


def test_runner_rejects_an_unsettled_process_tree_and_uses_classpath_file(
    tmp_path: Path,
) -> None:
    junit = tmp_path / "junit"
    (junit / "org/junit/runner").mkdir(parents=True)
    (junit / "org/junit/runner/JUnitCore.class").write_bytes(b"class")

    class Supervisor:
        observed_argv = ()
        observed_spec = None

        def run(self, spec, *, owner):
            self.observed_spec = spec
            self.observed_argv = spec.argv
            values = list(spec.argv)

            def argument(name: str) -> str:
                return values[values.index(name) + 1]

            with socket.create_connection(
                (argument("--host"), int(argument("--port")))
            ) as connection, connection.makefile("w", encoding="utf-8") as stream:
                identity = {
                    "token": argument("--token"),
                    "test_run_id": argument("--run-id"),
                }
                stream.write(json.dumps({"event": "runner_ready", **identity}) + "\n")
                stream.write(
                    json.dumps(
                        {
                            "event": "run_finished",
                            **identity,
                            "framework": "junit4",
                            "tests": 1,
                            "passed_count": 1,
                            "failed_count": 0,
                            "failed_test_count": 0,
                            "failed_container_count": 0,
                            "skipped_count": 0,
                            "passed": True,
                            "failures": [],
                        }
                    )
                    + "\n"
                )
            now = time.monotonic()
            return OperationResult(
                operation_name=spec.operation_name,
                return_code=0,
                cancelled=False,
                timed_out=False,
                started_at=now,
                finished_at=now,
                output_capture=spec.output_capture,
                termination=TerminationReport(
                    pid=123,
                    terminated=False,
                    forced=True,
                    remaining_pids=(124,),
                ),
            )

        @staticmethod
        def close(*, deadline):
            return SimpleNamespace(settled=True)

    supervisor = Supervisor()
    runner = FastTestRunner(supervisor)

    with pytest.raises(FastTestError) as captured:
        runner.run(
            java_executable=Path("/fake/java"),
            classpath=(junit,),
            selectors=("example.Test#works",),
            working_directory=tmp_path,
            attempt_directory=tmp_path / "attempt",
            timeout_seconds=5,
            owner=AttemptToken("test_tree", 1),
            environment={"JOLINK_TEST_ENV": "preserved"},
            jvm_arguments=("-Dexample.mode=test", "-Xmx256m", "-da", "-ea:example.selected..."),
        )

    assert captured.value.error_code == "TEST_PROCESS_TREE_NOT_SETTLED"
    assert captured.value.context["remaining_process_count"] == 1
    assert "-cp" not in supervisor.observed_argv
    assert "--classpath-file" in supervisor.observed_argv
    assert "-Dexample.mode=test" in supervisor.observed_argv
    assert "-Xmx256m" in supervisor.observed_argv
    assert supervisor.observed_argv.index("-ea") < supervisor.observed_argv.index("-da")
    assert supervisor.observed_argv.index("-da") < supervisor.observed_argv.index("-ea:example.selected...")
    assert supervisor.observed_argv.index("-Xmx256m") < (
        supervisor.observed_argv.index("-jar")
    )
    assert supervisor.observed_spec.environment == {
        "JOLINK_TEST_ENV": "preserved"
    }
    pathing = Path(
        supervisor.observed_argv[
            supervisor.observed_argv.index("-jar") + 1
        ]
    )
    with zipfile.ZipFile(pathing) as archive:
        manifest = archive.read("META-INF/MANIFEST.MF")
    assert b"Main-Class: net.jolink.runtime.test.TestRunner" in manifest
    assert b"Class-Path:" in manifest
    assert all(len(line) <= 70 for line in manifest.split(b"\r\n") if line)


def test_cancel_settled_waits_for_the_whole_attempt(
    tmp_path: Path,
    monkeypatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()

    class Compiler:
        ready = True
        source_roots = ()
        test_source_roots = ()

        @staticmethod
        def workspace_source_changes():
            return ()

        @staticmethod
        def interrupt(_reason):
            return None

        @staticmethod
        def close():
            return True

    project = SimpleNamespace(
        project_root=tmp_path,
        module_root=tmp_path,
        compiler=Compiler(),
        close=lambda: True,
    )

    class Runner:
        calls = 0

        def run(self, **_kwargs):
            self.calls += 1
            raise AssertionError("cancelled attempt must not start Runner")

        @staticmethod
        def close(*, deadline=None):
            return True

    runner = Runner()
    manager = FastTestManager()
    manager._project = project
    manager._runner = runner

    def blocked(_attempt):
        entered.set()
        assert release.wait(5)
        return project

    monkeypatch.setattr(manager, "_ensure_project", blocked)
    started = manager.start(
        project_path=tmp_path,
        source_files=(),
        tests=("example.Test#works",),
        timeout_seconds=30,
        short_wait_seconds=0,
    )
    assert entered.wait(5)

    cancelled = manager.cancel(started["test_run_id"])
    assert cancelled["settled"] is False
    release.set()
    deadline = time.monotonic() + 5
    while manager.status()["status"] != "cancelled":
        assert time.monotonic() < deadline
        time.sleep(0.01)

    assert runner.calls == 0
    manager.close()


def test_probe_settings_are_deleted_when_maven_bootstrap_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    settings = tmp_path / "maven-probe-settings.xml"
    settings.write_text("<settings/>\n", encoding="utf-8")
    output = tmp_path / "probe-output"
    output.mkdir()
    pom = tmp_path / "pom.xml"
    pom.write_text("<project/>\n", encoding="utf-8")
    attempt = SimpleNamespace(
        owner=AttemptToken("test_settings", 1),
        project_path=tmp_path, tests=("example.Test",), source_files=(),
        timeout_seconds=30.0,
        require_not_cancelled=lambda: None,
    )
    manager = FastTestManager()
    now = time.monotonic()
    monkeypatch.setattr(
        manager._supervisor,
        "run",
        lambda *_args, **_kwargs: OperationResult(
            operation_name="maven_fast_test_bootstrap",
            return_code=1,
            cancelled=False,
            timed_out=False,
            started_at=now,
            finished_at=now,
            output_capture=tmp_path / "build.log",
        ),
    )

    with pytest.raises(Exception):
        manager._run_maven_probe_bootstrap(
            attempt=attempt,
            probe=SimpleNamespace(load_snapshot=lambda *_args, **_kwargs: {}),
            prepared_probe=PreparedMavenProbe(
                version="1", implementation_id="fixture", repository_id="local",
                settings_file=settings,
                output_directory=output,
                goal="io.jolink:probe:1:export",
            ),
            maven=SimpleNamespace(argv_prefix=("mvn",)),
            preferences=SimpleNamespace(active_profiles=()),
            workspace=SimpleNamespace(root_pom=pom, build_root=tmp_path),
            build_jdk=SimpleNamespace(
                java_executable=tmp_path / "java",
                source="PATH",
                home=tmp_path,
            ),
            local_repository=tmp_path / "repo",
            offline=False,
            effective_pom=tmp_path / "effective.xml",
            log=tmp_path / "build.log",
        )

    assert settings.exists() is False
    manager.close()


@pytest.mark.parametrize("selection_pass", [False, True])
def test_maven_bootstrap_timeout_is_structured_and_uses_long_budget(
    tmp_path: Path,
    monkeypatch,
    selection_pass,
) -> None:
    settings = tmp_path / "maven-probe-settings.xml"
    settings.write_text("<settings/>\n", encoding="utf-8")
    output = tmp_path / "probe-output"
    output.mkdir()
    pom = tmp_path / "pom.xml"
    pom.write_text("<project/>\n", encoding="utf-8")
    log = tmp_path / "build.log"
    log.write_text("still downloading\n", encoding="utf-8")
    attempt = SimpleNamespace(
        owner=AttemptToken("test_timeout", 1),
        project_path=tmp_path, tests=("example.Test",), source_files=(),
        timeout_seconds=30.0,
        bootstrap_timeout_seconds=900.0,
        require_not_cancelled=lambda: None,
    )
    manager = FastTestManager()
    now = 1000.0
    clock = [now]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    observed_timeouts = []

    def timed_out(spec, **_kwargs):
        observed_timeouts.append(spec.timeout_seconds)
        selecting = selection_pass and len(observed_timeouts) == 1
        if selecting:
            (output / "test-runtime.selection").write_text(json.dumps([{
                "id": "maven-surefire-plugin:default-test", "kind": "surefire", "configurationPrivate": "<configuration/>"}]))
            clock[0] += 40
        elif selection_pass:
            assert "-Djolink.probe.testPlugins=surefire" in spec.argv
        return OperationResult(
            operation_name="maven_fast_test_bootstrap",
            return_code=0 if selecting else 1,
            cancelled=False,
            timed_out=not selecting,
            started_at=now,
            finished_at=now,
            output_capture=log,
            termination=TerminationReport(
                pid=123,
                terminated=True,
                forced=True,
            ),
        )

    monkeypatch.setattr(manager._supervisor, "run", timed_out)

    with pytest.raises(FastTestManagerError) as captured:
        manager._run_maven_probe_bootstrap(
            attempt=attempt,
            probe=SimpleNamespace(load_snapshot=lambda *_args, **_kwargs: {}),
            prepared_probe=PreparedMavenProbe(
                version="1", implementation_id="fixture", repository_id="local",
                settings_file=settings,
                output_directory=output,
                goal="io.jolink:probe:1:export",
            ),
            maven=SimpleNamespace(argv_prefix=("mvn",)),
            preferences=SimpleNamespace(active_profiles=()),
            workspace=SimpleNamespace(root_pom=pom, build_root=tmp_path),
            build_jdk=SimpleNamespace(
                java_executable=tmp_path / "java",
                source="PATH",
                home=tmp_path,
            ),
            local_repository=tmp_path / "repo",
            offline=False,
            effective_pom=tmp_path / "effective.xml",
            log=log,
        )

    assert observed_timeouts == ([900.0, 860.0] if selection_pass else [900.0])
    assert captured.value.error_code == "FAST_TEST_BOOTSTRAP_TIMEOUT"
    assert captured.value.context == {
        "stage": "maven_test_probe",
        "timed_out": True,
        "timeout_ms": 900000,
        "termination_forced": True,
        "remaining_process_count": 0,
        "bootstrap_log_tail": ["still downloading"],
    }
    assert settings.exists() is False
    manager.close()


def test_fast_test_maps_test_compile_memory_arguments_to_worker() -> None:
    project = ET.fromstring(
        """
<project>
  <build><plugins><plugin>
    <groupId>org.apache.maven.plugins</groupId>
    <artifactId>maven-compiler-plugin</artifactId>
    <executions><execution>
      <goals><goal>testCompile</goal></goals>
      <configuration><compilerArgs>
        <arg>-J-Xms512m</arg><arg>-J-Xmx3g</arg>
      </compilerArgs></configuration>
    </execution></executions>
  </plugin></plugins></build>
</project>
"""
    )
    manager = FastTestManager()
    try:
        remaining, minimum, maximum = (
            manager._compiler_argument_compatibility(
                compiler_scope(project),
                ["testCompile.compilerArgs"],
                test_project=compiler_scope(project, test=True, configuration=ET.tostring(
                    project.find(".//executions/execution/configuration"), encoding="unicode")),
            )
        )
        assert remaining == []
        assert minimum == 512
        assert maximum == 3072
    finally:
        manager.close()


def test_fast_test_reads_method_parameters_from_compiler_arguments() -> None:
    project = ET.fromstring(
        """
<project><build><plugins><plugin>
  <groupId>org.apache.maven.plugins</groupId>
  <artifactId>maven-compiler-plugin</artifactId>
  <configuration><compilerArgs><arg>-parameters</arg></compilerArgs></configuration>
  <executions><execution><goals><goal>testCompile</goal></goals>
    <configuration><compilerArgs><arg>-parameters</arg></compilerArgs></configuration>
  </execution></executions>
</plugin></plugins></build></project>
"""
    )
    manager = FastTestManager()
    try:
        assert compiler_parameters(compiler_scope(project)) is True
    finally:
        manager.close()


def test_fast_test_accepts_legacy_compiler_arg_children() -> None:
    project = ET.fromstring(
        """
<project><build><plugins><plugin>
  <groupId>org.apache.maven.plugins</groupId>
  <artifactId>maven-compiler-plugin</artifactId>
  <configuration><compilerArgs>
    <compilerArg>-proc:none</compilerArg>
    <compilerArg>-parameters</compilerArg>
  </compilerArgs></configuration>
  <executions><execution><goals><goal>testCompile</goal></goals>
    <configuration><compilerArgs>
      <compilerArg>-proc:none</compilerArg>
      <compilerArg>-parameters</compilerArg>
    </compilerArgs></configuration>
  </execution></executions>
</plugin></plugins></build></project>
"""
    )
    manager = FastTestManager()
    try:
        remaining, _minimum, _maximum = (
            manager._compiler_argument_compatibility(
                compiler_scope(project),
                ["testCompile.compilerArgs"],
                test_project=compiler_scope(project, test=True, configuration=ET.tostring(
                    project.find(".//executions/execution/configuration"), encoding="unicode")),
            )
        )
        assert remaining == []
        assert compiler_parameters(compiler_scope(project)) is True
    finally:
        manager.close()


def test_fast_test_treats_legacy_javac_optimize_as_redundant() -> None:
    project = ET.fromstring(
        """
<project>
  <properties><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
  <build><plugins><plugin>
    <groupId>org.apache.maven.plugins</groupId>
    <artifactId>maven-compiler-plugin</artifactId>
    <executions><execution>
      <goals><goal>testCompile</goal></goals>
      <configuration><optimize>true</optimize></configuration>
    </execution></executions>
  </plugin></plugins></build>
</project>
"""
    )
    manager = FastTestManager()
    try:
        remaining = manager._unshared_test_compiler_configuration(
            compiler_scope(project, test=True, configuration=ET.tostring(
                project.find(".//executions/execution/configuration"), encoding="unicode")),
            ["testCompile.optimize"],
            compiler_model={"source_level": 8, "target_level": 8},
        )
        assert remaining == []
    finally:
        manager.close()


def test_fast_test_maps_standard_compiler_process_and_diagnostic_options() -> None:
    project = ET.fromstring(
        """
<project>
  <properties><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
  <build><plugins><plugin>
    <groupId>org.apache.maven.plugins</groupId>
    <artifactId>maven-compiler-plugin</artifactId>
    <executions><execution><goals><goal>testCompile</goal></goals>
      <configuration><fork>false</fork><maxmem>3g</maxmem>
        <showWarnings>true</showWarnings></configuration>
    </execution></executions>
  </plugin></plugins></build>
</project>
"""
    )
    manager = FastTestManager()
    try:
        remaining = manager._unshared_test_compiler_configuration(
            compiler_scope(project, test=True, configuration=ET.tostring(
                project.find(".//executions/execution/configuration"), encoding="unicode")),
            [
                "testCompile.fork",
                "testCompile.maxmem",
                "testCompile.showWarnings",
            ],
            compiler_model={"source_level": 8, "target_level": 8},
        )
        assert remaining == []
        _remaining, minimum, maximum = (
            manager._compiler_argument_compatibility(
                compiler_scope(project), remaining,
                test_project=compiler_scope(project, test=True, configuration=ET.tostring(
                    project.find(".//executions/execution/configuration"), encoding="unicode")),
            )
        )
        assert minimum == 64
        assert maximum == 3072
    finally:
        manager.close()










@pytest.mark.parametrize("field,value", [
    ("debug", "true"), ("debug", "false"),
    ("showWarnings", "true"), ("showWarnings", "false"),
    ("showDeprecation", "true"), ("showDeprecation", "false"),
    ("debuglevel", "lines"), ("debuglevel", "source,lines,vars"),
])
def test_standard_test_debug_and_diagnostics_follow_development_policy(field, value):
    project = ET.fromstring('''<project><properties>
<project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId></plugin></plugins></build></project>''')
    scoped = compiler_scope(project, test=True, configuration=f'''<configuration>
<{field}>{value}</{field}><failOnWarning>true</failOnWarning>
<customCompilerSetting>true</customCompilerSetting></configuration>''')
    manager = FastTestManager()
    try:
        remaining = manager._unshared_test_compiler_configuration(
            scoped,
            [field, "testCompile." + field, "testCompile.failOnWarning", "testCompile.customCompilerSetting"],
            compiler_model={"source_level": 8, "target_level": 8},
        )
        assert remaining == ["testCompile.customCompilerSetting"]
    finally:
        manager.close()


def test_generated_source_directory_options_are_modeled_without_hiding_unknowns():
    project = ET.fromstring('''<project><build><plugins><plugin>
<artifactId>maven-compiler-plugin</artifactId><configuration>
<encoding>UTF-8</encoding>
<generatedSourcesDirectory>/project/generated-main</generatedSourcesDirectory>
<generatedTestSourcesDirectory>/project/generated-test</generatedTestSourcesDirectory>
<unknownSetting>true</unknownSetting></configuration></plugin></plugins></build></project>''')
    manager = FastTestManager()
    try:
        remaining = manager._unshared_test_compiler_configuration(
            project,
            ["testCompile.generatedSourcesDirectory", "testCompile.generatedTestSourcesDirectory",
             "testCompile.unknownSetting"],
            compiler_model={"source_level": 8, "target_level": 8},
        )
        assert remaining == ["testCompile.unknownSetting"]
    finally:
        manager.close()


def test_gradle_module_failure_preserves_error_code(tmp_path, monkeypatch) -> None:
    from jolink_runtime.launch.gradle_module_world import GradleModuleError

    manager = FastTestManager()
    def fail(_attempt):
        raise GradleModuleError("GRADLE_COMPILE_CONFIGURATION_UNMODELED", "unmodeled compiler arguments")
    monkeypatch.setattr(manager, "_ensure_project", fail)
    try:
        result = manager.start(project_path=tmp_path, source_files=(),
                               tests=("example.Test",), timeout_seconds=30)
        assert result["error_code"] == "GRADLE_COMPILE_CONFIGURATION_UNMODELED"
        assert "error" not in result
        assert manager.result(result["test_run_id"])["error"] == "unmodeled compiler arguments"
    finally:
        manager.close()




def test_fast_test_keeps_unknown_compiler_argument_as_compatibility_gap() -> None:
    project = ET.fromstring(
        """
<project>
  <build><plugins><plugin>
    <groupId>org.apache.maven.plugins</groupId>
    <artifactId>maven-compiler-plugin</artifactId>
    <executions><execution>
      <goals><goal>testCompile</goal></goals>
      <configuration><compilerArgs>
        <arg>-Xplugin:Custom</arg>
      </compilerArgs></configuration>
    </execution></executions>
  </plugin></plugins></build>
</project>
"""
    )
    manager = FastTestManager()
    try:
        with pytest.raises(FastTestManagerError) as captured:
            manager._compiler_argument_compatibility(
                compiler_scope(project),
                ["testCompile.compilerArgs"],
                test_project=compiler_scope(project, test=True, configuration=ET.tostring(
                    project.find(".//executions/execution/configuration"), encoding="unicode")),
            )
        assert (
            captured.value.error_code
            == "FAST_TEST_COMPILER_ARGUMENT_UNSUPPORTED"
        )
        assert captured.value.context == {
            "unresolved_argument_count": 1,
            "argument_categories": ["compiler_extension"],
        }
    finally:
        manager.close()


@pytest.mark.parametrize("failure_point", ["cancel", "tier1", "resource"])
def test_initializing_compiler_is_closed_until_project_ownership_transfers(
    tmp_path: Path,
    failure_point: str,
) -> None:
    class Compiler:
        closed = False

        @staticmethod
        def start():
            return SimpleNamespace(compile_ok=True, actual_build_kind="FULL",
                                   compiled_source_units=("src/Example.java",), elapsed_ms=10.0)

        def close(self):
            self.closed = True
            return True

    compiler = Compiler()
    attempt = FastTestAttempt(
        test_run_id="test_ownership",
        generation=1,
        owner=AttemptToken("test_ownership", 1),
        project_path=tmp_path,
        source_files=(),
        tests=("example.Test#works",),
        timeout_seconds=30,
    )
    manager = FastTestManager()

    def fail(_full):
        if failure_point == "cancel":
            attempt.cancel_requested = True
            return SimpleNamespace()
        raise RuntimeError(failure_point)

    expected = FastTestManagerError if failure_point == "cancel" else RuntimeError
    with pytest.raises(expected):
        manager._run_compiler_initialization_transaction(
            attempt=attempt,
            compiler=compiler,
            finish=fail,
        )

    assert compiler.closed is True
    assert manager._initializing_compiler is None
    manager.close()


def test_successful_compiler_initialization_transfers_ownership(
    tmp_path: Path,
) -> None:
    class Compiler:
        closed = False

        @staticmethod
        def start():
            return SimpleNamespace(compile_ok=True, actual_build_kind="FULL",
                                   compiled_source_units=("src/Example.java",), elapsed_ms=10.0)

        def close(self):
            self.closed = True
            return True

    compiler = Compiler()
    attempt = FastTestAttempt(
        test_run_id="test_publish",
        generation=1,
        owner=AttemptToken("test_publish", 1),
        project_path=tmp_path,
        source_files=(),
        tests=("example.Test#works",),
        timeout_seconds=30,
    )
    manager = FastTestManager()
    project = SimpleNamespace(compiler=compiler)

    result = manager._run_compiler_initialization_transaction(
        attempt=attempt,
        compiler=compiler,
        finish=lambda _full: project,
    )

    assert result is project
    assert compiler.closed is False
    assert manager._initializing_compiler is None
    compiler.close()
    manager.close()
