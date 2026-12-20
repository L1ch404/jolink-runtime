import json

import pytest

from jolink_runtime.launch.gradle_backend import remember_choice
from jolink_runtime.launch.compiler_backend import backend_selection, JDT_FAILED, verify_backend
from jolink_runtime.launch.maven_native_session import maven_backend, maven_modules
from jolink_runtime.launch.jdt_compile_session import JdtCompileError
from jolink_runtime.launch.probe_configuration import recorded_probe_inputs


def model():
    return {
        "projectDirectory": "/app", "backendSystem": "gradle", "exportScope": "test",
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
    choice = {"key": first["selectionKey"], "backend": backend}
    path = tmp_path / "build-world.json"
    path.write_text(json.dumps({"schema": "current", field: {"backend_selection": choice}}))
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
        verify_backend(model(), start, lambda: None)
    assert len(calls) == 1


def test_maven_native_choice_requires_a_matching_probe_and_scope(tmp_path, monkeypatch):
    module = dict(module_root=str(tmp_path), source_roots=["src"], output_directory="classes",
                  test_output_directory="tests", test_compiler={"classpath": ["test.jar"]})
    options = dict(target=tmp_path, build_root=tmp_path, maven_argv=["mvn"], tests=True,
                   settings=None, local_repository=tmp_path, offline=True, profiles=[])

    def probe(previous=None, version="v1", **changes):
        return maven_backend([module], {"configurationStamps": {"pom.xml": "stamp"}},
                             tmp_path, version, previous, **{**options, **changes})

    first = probe()
    assert backend_selection(first, maven_modules(first)[0])["backend"] == "jdt"
    native = dict(first, verifiedBackend="maven_native")
    result = maven_modules(native)[0]
    assert result["native_compiler_reasons"] == [JDT_FAILED]
    assert "native_compile" not in module and "skipped_compiler_checks" not in module["test_compiler"]
    saved = backend_selection(native, result)
    assert probe(saved)["verifiedBackend"] == "maven_native"
    with monkeypatch.context() as overrides:
        overrides.setenv("JOLINK_WORKER_JAVA_HOME", str(tmp_path / "new-worker"))
        assert "verifiedBackend" not in probe(saved)
    for change in (dict(tests=False), dict(version="v2"), dict(profiles=["x"]), dict(target=tmp_path/"other")):
        assert "verifiedBackend" not in probe(saved, **change)
    module["test_compiler"]["classpath"] = ["changed.jar"]
    assert "verifiedBackend" not in probe(saved)
    module["native_main_compile"] = True
    forced = probe()
    assert backend_selection(forced, maven_modules(forced)[0]) is None


def test_no_second_attempt_on_cancellation_or_verified_jdt():
    calls = []

    def start(facts):
        calls.append(facts)
        raise JdtCompileError("JDT_STARTUP_COMPILE_FAILED", "diagnostics")

    def cancelled():
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        verify_backend(model(), start, cancelled)
    assert len(calls) == 1
    with pytest.raises(JdtCompileError, match="diagnostics"):
        verify_backend(dict(model(), verifiedBackend="jdt"), start, cancelled)
    assert len(calls) == 2
