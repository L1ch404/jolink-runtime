import json

import pytest

from jolink_runtime.launch.gradle_backend import remember_choice, verify_gradle_backend
from jolink_runtime.launch.jdt_compile_session import JdtCompileError
from jolink_runtime.launch.probe_configuration import recorded_probe_inputs


def model():
    return {
        "projectDirectory": "/app", "exportScope": "test",
        "configurationStamps": {"build.gradle": "config"},
        "modules": [{
            "projectDirectory": "/app",
            "main": {"javaSourceDirectories": ["/app/src"]},
            "compileJava": {"compilerArgsIdentity": "args", "classpath": ["a.jar"]},
        }],
    }


@pytest.mark.parametrize("backend", ["jdt", "gradle_native"])
@pytest.mark.parametrize("field", ["world", "jdt_plan"])
def test_only_compiler_changes_reopen_the_choice(tmp_path, backend, field):
    first = remember_choice(model(), "jdk", None)
    choice = {"key": first["gradleSelection"], "backend": backend}
    path = tmp_path / "build-world.json"
    path.write_text(json.dumps({"schema": "current", field: {"modules": [{"gradle_selection": choice}]}}))
    assert recorded_probe_inputs(path, "inputs", "old")[1] is None
    previous = recorded_probe_inputs(path, "inputs", "current")[1]
    refreshed = model()
    refreshed["requestId"] = "new"
    refreshed["modules"][0]["compileJava"]["sourceFiles"] = ["/app/src/New.java"]
    assert remember_choice(refreshed, "jdk", previous)["verifiedBackend"] == backend
    assert "verifiedBackend" not in remember_choice(refreshed, "jdk2", previous)
    for override in ({"exportScope": "runtime"}, {"requestedTestTask": "other"},
                     {"configurationStamps": {"build.gradle": "changed"}}, {"probeSha256": "new"}):
        assert "verifiedBackend" not in remember_choice(dict(refreshed, **override), "jdk", previous)
    refreshed["modules"][0]["compileJava"]["compilerArgsIdentity"] = "other"
    assert "verifiedBackend" not in remember_choice(refreshed, "jdk", previous)


@pytest.mark.parametrize("code", [
    "JDT_WORKER_TIMEOUT", "TEST_CANCELLED", "LOMBOK_JDT_INCOMPATIBLE",
    "JDT_TEST_COMPILE_FAILED", "JDT_COMPILE_FAILED", "GRADLE_NATIVE_COMPILE_FAILED",
])
def test_no_retry_for_unrelated_errors(code):
    calls = []

    def start(facts):
        calls.append(facts)
        raise JdtCompileError(code, "failure")

    with pytest.raises(JdtCompileError, match="failure"):
        verify_gradle_backend(model(), start, lambda: None)
    assert len(calls) == 1


def test_no_second_attempt_on_cancellation_or_verified_jdt():
    calls = []

    def start(facts):
        calls.append(facts)
        raise JdtCompileError("JDT_STARTUP_COMPILE_FAILED", "diagnostics")

    def cancelled():
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        verify_gradle_backend(model(), start, cancelled)
    assert len(calls) == 1
    with pytest.raises(JdtCompileError, match="diagnostics"):
        verify_gradle_backend(dict(model(), verifiedBackend="jdt"), start, cancelled)
    assert len(calls) == 2
