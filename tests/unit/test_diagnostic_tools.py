"""Only chosen machine facts cross into archives and public reports."""
import json
from pathlib import Path

import pytest

from jolink_runtime.diagnostics import issue, report, tools


def test_issue_uses_public_facts_not_free_text_or_private_logs(tmp_path, capsys):
    path = tmp_path / "summary.json"
    record = {
        "operation": "fast_test", "error_code": "JDT_TEST_FULL_COMPILE_FAILED",
        "outcome": "failed", "os": "Windows", "arch": "AMD64", "jolink_version": "0.1.0a13",
        "compile_details": {
            "backend": "maven_native", "environment": {
                "build_jdk": {"major": 17, "home": "C:/private/jdk", "source": "idea_project_jdk"},
                "main": {"source": 8, "target": 8, "compiler_home": "C:/private/company"},
                "modules": [{"module": "secret-product"}],
            },
            "jdt_failure": {"error_count": 2, "diagnostics": [{"message": "private class"}]},
            "timing_ms": {"worker_start": 12, "private-path": 6},
        },
        "diagnostic": {
            "summary": "secret text", "stage": "native_fallback", "category": "unknown",
            "first_error": "private code", "source": "https://private.company.org",
            "native_failure": {"return_code": 1, "first_errors": ["secret"], "tail": ["secret"]},
        },
        "logs": ["private-test.log"], "frames": ["private stack frame"],
        "operation_id": "private-session", "expression": "secret()",
    }
    path.write_text(json.dumps(record))
    issue.main([str(path)])
    draft = capsys.readouterr().out
    assert "secret" not in draft and "private" not in draft.replace("private project details", "")
    assert '"major": 17' in draft and '"return_code": 1' in draft and '"error_count": 2' in draft
    destination = tmp_path / "issue.md"
    issue.main([str(path), "--output", str(destination)])
    assert destination.read_text() == draft
    with pytest.raises(SystemExit):
        issue.main([str(path), "--output", str(destination)])
    assert destination.read_text() == draft


@pytest.mark.parametrize("nested", [False, True])
def test_public_facts_accept_machine_fields_from_builds_and_live_events(nested):
    values = {
        "cause_type": "TimeoutError", "error_type": "RuntimeError", "jdwp_error_code": 101,
        "failure_type": "process_exited_before_jdwp", "apply_method": "restart",
        "gradle_stage": "dependency_resolution", "gradle_reason": "offline_cache_miss",
        "post_apply_error_type": "OSError", "debug_state": "unknown",
        "valid_while_suspended": False, "execution_completed": None,
    }
    record = {"diagnostic": {}}
    (record["diagnostic"] if nested else record).update(values)
    facts = issue.public_facts(record)
    assert facts.pop("jdwp_error_name") == "ABSENT_INFORMATION"
    assert "debug information" in facts.pop("jdwp_error_reason")
    assert facts == values


def test_issue_only_exports_internal_machine_frames_and_typed_fields():
    frames = ["jolink_runtime.server.mcp_server:<lambda>:667", "jolink_runtime.core.dispatcher:dispatch:341"]
    private = [
        "private stack frame", "C:\\private\\app.py:14", "other_package.private:run:9",
        "jolink_runtime.core.dispatcher:dispatch:341\nprivate",
        "jolink_runtime.core.dispatcher:dispatch(private):12",
        "jolink_runtime.core.dispatcher:<private>:5", {"message": "private"},
    ]
    record = {"frames": [*private, *frames], "cause_type": "TimeoutError",
              "diagnostic": {"jdwp_error_code": "private", "valid_while_suspended": 1,
                             "failure_type": "/private/home", "cause_type": "PermissionError"}}
    assert issue.public_facts(record) == {"frames": frames, "cause_type": "PermissionError"}


def test_debugger_never_archives_observed_values_or_expressions():
    raw = {"error_code": "EVALUATION_OUTCOME_UNKNOWN", "execution_completed": None,
           "expression": "sensitive()", "exception": {"message": "sensitive data"},
           "variables": ["sensitive value"], "error": "sensitive error"}
    result = tools.debugger_failure("evaluate", raw)
    diagnostic = result["diagnostic"]
    assert "diagnostic" not in raw and result["execution_completed"] is None
    assert not result["retryable"] and diagnostic["outcome"] == "unknown"
    contents = Path(diagnostic["diagnostic_file"]).read_text()
    assert "sensitive" not in contents
    assert '"execution_completed": null' in issue.render(json.loads(contents))


def test_dispatch_failure_handles_unwritable_archive(monkeypatch):
    def fail(*args):
        raise PermissionError("sensitive error")
    monkeypatch.setattr(report.store, "save", fail)
    error = tools.dispatch_failure(RuntimeError("sensitive error"), "java_application")
    assert error["error_code"] == "MCP_DISPATCH_FAILED" and not error["retryable"]
    assert "sensitive" not in str(error)
    assert error["diagnostic"]["stage"] == "mcp_dispatch"
    assert "diagnostic_file" not in error["diagnostic"]


@pytest.mark.parametrize("code", ["EVALUATION_EXCEPTION", "EVALUATION_COMPILE_FAILED",
                                  "NO_ACTIVE_SUSPENSION", "NO_EXECUTABLE_LOCATION_AT_LINE"])
def test_correctable_debug_errors_only_get_inline_evidence(code):
    result = tools.debugger_failure("evaluate", {"error_code": code})
    assert "diagnostic_file" not in result["diagnostic"]
    assert result["error_code"] == code
