"""Failure capture stays local, bounded, and independent of query count and cache lifetime."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jolink_runtime.diagnostics import logs, report, store
from jolink_runtime.launch import compile_observation
from jolink_runtime.launch.compiler_backend import verify_backend
from jolink_runtime.launch.runtime_observation import status_summary


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "private_diagnostic_log_path", lambda: tmp_path / "logs/mcp.log")
    return tmp_path / "diagnostics"


def build_failure(path, token, offset=0):
    error = {"error_code": "BUILD_FAILED", "error": "Probe failed"}
    result = SimpleNamespace(succeeded=False, return_code=1, output_capture=path)
    with report.operation("test", token) as evidence:
        report.process_output(result, offset)
        evidence.attach(error)
    return error["diagnostic"]


def test_first_error_survives_long_stack_and_only_current_output_is_captured(tmp_path, archive):
    log = tmp_path / "job.log"
    previous = b"[ERROR] earlier unrelated operation\n"
    log.write_bytes(previous + (
        "\x1b[31m[ERROR] COMPILATION ERROR :\x1b[0m\n"
        "[ERROR] Foo.java:[1,5] 找不到符号\n  符号: 类 MyType\n"
        "--password never-share\nAuthorization: Bearer never-share\n"
        "https://user:never-share@host.example\n"
        '{"api_key":"never-share"}\n' + " stack frame\n" * 100000 +
        "[ERROR] Help 1\n").encode())
    diagnostic = build_failure(log, "test_123", len(previous))
    assert "Foo.java" in diagnostic["first_error"]
    assert "MyType" in str(diagnostic["log"]["first_errors"])
    assert diagnostic["log"]["tail"][-1] == "[ERROR] Help 1"
    assert diagnostic["log"]["truncated"]
    index = Path(diagnostic["diagnostic_file"])
    log.unlink()
    output = (index.parent / "build.log").read_text()
    assert len(output.encode()) <= logs._LIMIT and "Foo.java" in output
    assert "earlier unrelated" not in output
    assert "never-share" not in output + index.read_text() + str(diagnostic)
    assert "\x1b" not in output


def test_failure_to_save_or_read_log_keeps_actual_error(archive, tmp_path):
    archive.write_text("not a directory")
    payload = {"error_code": "MAVEN_NATIVE_COMPILE_FAILED", "return_code": 2,
               "compile_log": str(tmp_path / "gone"), "error": "javac exited"}
    with report.operation("restart", "reload_1") as evidence:
        evidence.attach(payload)
    assert payload["error_code"] == "MAVEN_NATIVE_COMPILE_FAILED"
    diagnostic = payload["diagnostic"]
    assert "diagnostic_file" not in diagnostic
    assert diagnostic["native_failure"]["unavailable"]
    assert diagnostic["native_failure"]["return_code"] == 2


def test_concurrent_failures_keep_separate_archives_even_with_same_id(archive, tmp_path):
    def fail(i):
        path = tmp_path / f"job{i}.log"
        path.write_text(f"[ERROR] job {i}\n")
        return build_failure(path, "test_same")

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(fail, range(8)))
    paths = [Path(d["diagnostic_file"]) for d in results]
    assert len(set(paths)) == 8
    for i, path in enumerate(paths):
        assert path.parent.parent == archive
        assert (path.parent / "build.log").read_text().strip() == f"[ERROR] job {i}"
        assert json.loads(path.read_text())["diagnostic"]["first_error"] == f"[ERROR] job {i}"


def test_only_owned_archives_age_out_by_count_and_size(archive, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_MAX_REPORTS", 2)
    unrelated = archive / "notes"
    unrelated.mkdir(parents=True)
    (unrelated / "summary.json").write_text("keep me")
    path = tmp_path / "log"
    path.write_text("[ERROR] hello")
    old, middle, new = [Path(build_failure(path, f"test_{i}")["diagnostic_file"]) for i in range(3)]
    assert not old.exists() and middle.exists() and new.exists()
    size = sum(p.stat().st_size for p in new.parent.iterdir())
    monkeypatch.setattr(store, "_MAX_BYTES", size + size // 2)
    kept = Path(build_failure(path, "test_4")["diagnostic_file"])
    assert kept.exists() and not middle.exists() and not new.exists()
    assert (unrelated / "summary.json").read_text() == "keep me"


@pytest.mark.parametrize("code", ["JDT_TEST_COMPILE_FAILED", "JDT_COMPILE_FAILED", "JDT_FULL_COMPILE_FAILED",
                                   "COMPILE_STATE_INVALID", "TEST_CANCELLED",
                                   "INVALID_ARGUMENT", "TEST_SELECTION_EMPTY", "GRADLE_TEST_TASK_AMBIGUOUS"])
def test_expected_outcomes_do_not_create_an_archive(code, archive):
    data = {"error_code": code}
    report.Evidence("test", "test_42").attach(data)
    assert "diagnostic" not in data and not archive.exists()


def test_replay_of_backend_choice_does_not_report_a_new_failure(archive):
    details = {"backend": "maven_native", "jdt_failure": {"error_code": "JDT_TEST_FULL_COMPILE_FAILED"}}
    model = {"modules": [{}], "backendSystem": "maven", "verifiedBackend": "maven_native", **details}
    with report.operation("test", "test_cached"), compile_observation.observe(details):
        assert verify_backend(model, lambda _: True, lambda: None)
    assert not archive.exists() and "fallback_file" not in details


def test_summary_does_not_consume_or_expand_failure(tmp_path, archive):
    path = tmp_path / "log"
    path.write_text("[ERROR] The jar was missing\nlong stack goes here")
    diagnostic = build_failure(path, "launch_123")
    path.unlink()
    payload = {"attempt_id": "launch_123", "launch_error": {"error_code": "BUILD_FAILED",
               "diagnostic": diagnostic, "compile_details": {"private": True}}}
    first = status_summary(payload)
    assert first == status_summary(payload) and "log" not in first["launch_error"]["diagnostic"]
    assert "log" in diagnostic and "compile_details" not in first["launch_error"]
    assert len(list(archive.iterdir())) == 1
