"""Gradle bootstrap observations must reflect one invocation, never a previous log."""
import logging
from types import SimpleNamespace

import pytest

from jolink_runtime.launch.contracts import BuildOperationSpec
from jolink_runtime.launch.gradle_diagnostics import gradle_cause, run_gradle_probe
from jolink_runtime.launch.gradle_probe import GradleProbeError


@pytest.mark.parametrize("line,reason", [
    ("Timeout of 120000 reached waiting for exclusive access to file: wrapper.zip", "wrapper_lock_timeout"),
    ("No cached version of a:b:1 available for offline mode.", "offline_cache_miss"),
    ("Caused by: java.net.SocketTimeoutException: Read timed out", "network_timeout"),
    ("Caused by: javax.net.ssl.SSLHandshakeException: certificate", "tls_failure"),
    ("Remote host terminated the handshake", "tls_failure"),
    ("Could not GET https://host/foo status code 403", "repository_access_denied"),
    ("Username must not be null!", "repository_credentials_missing"),
    ("Password must not be null!", "repository_credentials_missing"),
    ("Could not resolve example:tool:1.0.", "dependency_resolution"),
    ("Plugin [id: 'example.demo', version: '1.2'] was not found in any of the following sources:", "plugin_resolution"),
    ("Unsupported class file major version 65", "java_version_or_toolchain"),
    ("GRADLE_TARGET_PROJECT_UNRESOLVED: Select a class", "target_unresolved"),
])
def test_known_causes(line, reason):
    assert gradle_cause([line], "wrapper_startup")["gradle_reason"] == reason


@pytest.mark.parametrize("scope", ["test", "runtime"])
@pytest.mark.parametrize("info", [False, True])
def test_only_invocation_metadata_survives_long_stack_and_split_reads(tmp_path, caplog, scope, info):
    caplog.set_level(logging.INFO if info else logging.WARNING)
    path = tmp_path / "build.log"
    path.write_text("Could not find old:secret:4.2.\n")
    out = tmp_path / "model"
    prepared = SimpleNamespace(request_id="run-id", output_file=out, scope=scope)
    cleaned = []
    probe = SimpleNamespace(cleanup=cleaned.append)
    spec = BuildOperationSpec(("gradle",), tmp_path, output_capture=path)

    def run(operation):
        with path.open("ab") as stream:
            stream.write(b"jolink.phase other 1123 settings\njolink.phase run-id 1234 config")
            stream.flush()
            if operation.progress:
                operation.progress()
            stream.write(b"uration\njolink.phase run-id 1524 dependency_resolution\n")
            stream.write(b"> Task :core:classes FAILED\nCould not download lib.jar (example:lib:1.6.3)\n")
            stream.write(b"Could not GET https://alice:mysecret@host/file\nRemote host terminated the handshake\n")
            stream.write(b" at a.b.c(stack.java:1)\n" * 4000)
        return SimpleNamespace(succeeded=False, timed_out=False, output_limit_exceeded=False, return_code=1)

    with pytest.raises(GradleProbeError) as caught:
        run_gradle_probe(probe, prepared, spec, run)
    assert cleaned == [prepared]
    assert caught.value.error_code == "GRADLE_TLS_FAILED"
    details = caught.value.context
    assert details["gradle_stage"] == "dependency_resolution"
    assert details["gradle_timing_ms"]["configuration"] == 290
    assert "settings" not in details["gradle_timing_ms"]
    assert details["gradle_dependency"] == "example:lib:1.6.3"
    assert details["gradle_task"] == ":core:classes"
    assert "mysecret" not in str(details) + caplog.text
    assert ("gradle.phase" in caplog.text) == info


@pytest.mark.parametrize("scope,code", [("test", "FAST_TEST_BOOTSTRAP_TIMEOUT"), ("runtime", "BUILD_TIMEOUT")])
def test_timeout_before_model_does_not_lose_wrapper_wait(tmp_path, scope, code):
    path = tmp_path / "build.log"
    spec = BuildOperationSpec(("gradle",), tmp_path, output_capture=path, timeout_seconds=120)
    prepared = SimpleNamespace(request_id="run", output_file=tmp_path / "model", scope=scope)
    def execute(op):
        path.write_text("Downloading https://example.com/dist/gradle-9-bin.zip\n")
        return SimpleNamespace(succeeded=False, timed_out=True, termination=None, return_code=-9)
    with pytest.raises(GradleProbeError) as caught:
        run_gradle_probe(SimpleNamespace(cleanup=lambda p: None), prepared, spec, execute)
    assert caught.value.error_code == code
    assert caught.value.context["stage"] == "wrapper_download"
    assert caught.value.context["timeout_ms"] == 120000


def test_nested_gradle_build_ignores_kotlin_sessions_not_sources(tmp_path):
    from jolink_runtime.launch.configuration_inputs import configuration_file_stamps

    directory = tmp_path / "gradle"
    project = directory / "conventions"
    src = project / "src/main/kotlin/Convention.kt"
    src.parent.mkdir(parents=True)
    (project / "build.gradle.kts").touch()
    src.write_text("class Convention")
    session = project / ".kotlin/sessions/task.salive"
    session.parent.mkdir(parents=True)
    stamps = configuration_file_stamps([directory], gradle=True)
    session.touch()
    assert configuration_file_stamps([directory], gradle=True) == stamps
    src.write_text("class Changed")
    assert configuration_file_stamps([directory], gradle=True) != stamps
    assert str(session) in configuration_file_stamps([session], gradle=True)
