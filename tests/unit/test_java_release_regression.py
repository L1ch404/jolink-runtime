"""Offline guardrails for the release harness, not for upstream project behavior."""
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.java_regression import __main__ as cli
from scripts.java_regression.cases import Case, apply_edit, cases, checkout, git, has_marker, java_home
from scripts.java_regression.measure import Memory, fast_test, native_command, native_windows, xml_results
from scripts.java_regression.report import classify, summarize


def example(**kwargs):
    base = dict(suite="local", repo="org/lib", commit="a"*40, build="maven", jdk=17,
                test="pkg.AddTest", edit="src/Add.java:2")
    return Case(**{**base, **kwargs})


def test_release_suites_keep_original_cohorts_and_support_additions():
    all_cases = cases()
    sizes = {"jre-40": 40, "jre-60": 60, "jre-25": 25, "blind-9": 9}
    for name, size in sizes.items():
        cohort = [c for c in all_cases if c.suite == name]
        assert len({c.repo for c in cohort}) == size
        assert len({c.commit for c in cohort}) == size
    assert len({c.repo.lower() for c in cases(suites=sizes)}) == sum(sizes.values())
    assert all(not c.reference_only for c in cases(suites=["blind-9"]))
    assert cases(projects=["spring-guides/gs-rest-service"], suites=["jre-40"])[0].root == "complete"


@pytest.mark.parametrize("change", [{"commit": "main"}, {"commit": "abc123"}, {"root":"../other"},
                                     {"edit":"/tmp/X.java:1"}, {"edit":"A.java:0"}, {"edit": ""}])
def test_bad_pins_and_escaping_edits_fail_before_execution(change):
    with pytest.raises(ValueError):
        example(**change)


def test_gradle_managed_macos_jdk_is_discoverable(tmp_path, monkeypatch):
    home = tmp_path / ".gradle/jdks/vendor/jdk-bundle/Contents/Home"
    (home / "bin").mkdir(parents=True)
    (home / "bin" / ("javac.exe" if sys.platform == "win32" else "javac")).touch()
    (home / "release").write_text('JAVA_VERSION="47.0.1"')
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("JAVA47_HOME", raising=False)
    assert java_home(47) == home.resolve()


@pytest.mark.parametrize("step, newline", [(b"  ", b"\n"), (b"    ", b"\n"), (b"\t", b"\r\n")])
def test_marker_follows_java_block_layout_without_accumulating(tmp_path, step, newline):
    path = tmp_path / "Add.java"
    case = example(edit="Add.java:2")
    original = [b"class Add {", step + b"int add() {", b"", step * 2 + b"return 1;", step + b"}", b"}", b""]
    path.write_bytes(newline.join(original))
    first = apply_edit(case, tmp_path, 1)
    second = apply_edit(case, tmp_path, 2)
    assert first.encode() not in path.read_bytes()
    assert path.read_bytes().split(newline) == [
        *original[:2], step * 2 + b'if (java.lang.Boolean.getBoolean("' + second.encode() + b'")) {',
        step * 3 + b"throw new java.lang.AssertionError();", step * 2 + b"}", *original[2:]
    ]


def test_pinned_git_objects_and_identical_non_accumulating_edits(tmp_path):
    mirror = tmp_path / "sources/org/lib"
    mirror.mkdir(parents=True)
    git(mirror, "init", "-q")
    path = mirror / "src/Add.java"
    path.parent.mkdir()
    path.write_bytes(b"class Add {\n  int add() {\n    return 1;\n  }\n}\n")
    git(mirror, "add", ".")
    git(mirror, "-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "pin")
    case = example(commit=git(mirror, "rev-parse", "HEAD"))
    path.write_text("local edits")
    edits = []
    for run in ("native", "mcp"):
        tree = tmp_path / run
        checkout(case, tree, tmp_path / "sources")
        first = apply_edit(case, tree, 1)
        second = apply_edit(case, tree, 2)
        text = (tree / "src/Add.java").read_text()
        assert text.count(second) == 1 and first not in text
        edits.append(text)
        assert not has_marker(tree, case, second)
        (tree / "Add$Inner.class").write_bytes(second.encode())
        assert has_marker(tree, case, second) and not has_marker(tree, case, first)
    assert edits[0] == edits[1] and path.read_text() == "local edits"


def test_repository_scripts_reach_both_gradle_lanes(tmp_path, monkeypatch):
    script = tmp_path / "Gradle config.gradle"
    script.touch()
    monkeypatch.setenv("GRADLE_ARGS", f'-I "{script.as_posix()}"')
    case = example(build="gradle")
    assert str(script.resolve()) in native_command(case, tmp_path, True)
    env = cli.environment(case, tmp_path, True)
    assert env["GRADLE_ARGS"] == f'-I "{script.as_posix()}" --offline'


def test_native_commands_target_selected_scope(tmp_path):
    multi = example(module="group/lib", phase="package")
    command = native_command(multi, tmp_path, False)
    assert "-Dtest=pkg.AddTest" in command and command[-1] == "package"
    assert command[command.index("-pl")+1] == "group/lib" and "-am" in command
    gradle = example(build="gradle", module="group/lib")
    gradle_command = native_command(gradle, tmp_path, True)
    assert gradle_command[-3:] == [":group:lib:test", "--tests", gradle.test]
    assert "--no-scan" in gradle_command
    assert native_command(example(build="gradle", task="testJava25"), tmp_path, False)[-3] == "testJava25"


def test_reactor_extra_tests_only_satisfy_the_native_upstream(tmp_path):
    case = example(module="app", native_extra_tests=["lib.SupportTest"])
    command = native_command(case, tmp_path, False)
    assert [arg for arg in command if arg.startswith("-Dtest=")] == ["-Dtest=lib.SupportTest,pkg.AddTest"]
    assert "-am" in command
    assert "SupportTest" not in cli.environment(case, tmp_path, False)["MAVEN_ARGS"]
    report = tmp_path / "TEST-results.xml"
    report.write_text('<testsuite><testcase classname="lib.SupportTest"/>'
                      '<testcase classname="pkg.AddTest"/></testsuite>')
    assert xml_results([report], case.test)["tests"] == 1


def test_fast_test_keeps_runner_error_without_requesting_upstream_tests(tmp_path):
    case = example(module="app", native_extra_tests=["lib.SupportTest"])
    log = tmp_path / "mcp.log"
    log.touch()

    class FailedRunner:
        async def call_tool(self, tool, args):
            if tool == "java_run_tests":
                assert args["tests"] == [case.test]
                return SimpleNamespace(structuredContent={"test_run_id": "test_1", "status":"running"})
            assert tool == "java_status" and args == {"detail":True, "test_run_id":"test_1"}
            return SimpleNamespace(structuredContent={
                "status": "failed", "error_code": "TEST_RUNNER_FAILED",
                "error_type": "java.lang.ClassNotFoundException", "message": "pkg.Missing",
            })

    row = asyncio.run(fast_test(FailedRunner(), case, tmp_path, tmp_path,
                                SimpleNamespace(pid=os.getpid()), log, SimpleNamespace(timeout=5)))
    assert not row["passed"]
    assert (row["error_type"], row["message"]) == ("java.lang.ClassNotFoundException", "pkg.Missing")


def test_outer_timeout_preserves_current_gradle_stage_without_overriding_test_java(tmp_path):
    log = tmp_path / "mcp.log"
    log.write_text("gradle.phase operation=old stage=settings\n")
    class Slow:
        async def call_tool(self, tool, args):
            assert args["gradle_test_task"] == "testJava25" and "java_home" not in args
            assert tool == "java_run_tests" and "build_jdk_home" not in args
            with log.open("a") as f:
                f.write("gradle.phase operation=gradle_fast_test_bootstrap stage=dependency_resolution\n")
            await asyncio.Event().wait()

    result = asyncio.run(fast_test(Slow(), example(build="gradle", task="testJava25"),
                                   tmp_path, tmp_path, SimpleNamespace(pid=os.getpid()),
                                   log, SimpleNamespace(timeout=0.1)))
    assert not result["passed"] and result["error_code"] == "REGRESSION_CALL_TIMEOUT"
    assert result["gradle_stage"] == "dependency_resolution"


def test_no_false_green_from_empty_skipped_or_failed_reports(tmp_path):
    report = tmp_path / "TEST-pkg.AddTest.xml"
    report.write_text('<testsuite><testcase classname="other.A"/><testcase classname="pkg.AddTest">'
                      '<skipped/></testcase><testcase classname="pkg.AddTest"><error/></testcase></testsuite>')
    assert xml_results([report], "pkg.AddTest") == dict(tests=2, passed_count=0, failed_count=1, skipped_count=1)
    assert xml_results([], "pkg.AddTest")["tests"] == 0


def test_testng_mirror_counts_once_without_collapsing_parameterized_tests(tmp_path):
    report = tmp_path / "TEST-pkg.AddTest.xml"
    mirror = tmp_path / "junitreports" / report.name
    mirror.parent.mkdir()
    xml = '<testsuite>' + '<testcase classname="pkg.AddTest" name="add"/>' * 2 + '</testsuite>'
    report.write_text(xml)
    mirror.write_text(xml)
    assert xml_results([report, mirror], "pkg.AddTest")["passed_count"] == 2
    # Only fresh files are supplied. Don't hide results behind a stale parent.
    assert xml_results([mirror], "pkg.AddTest")["passed_count"] == 2


def test_jdt_rss_excludes_test_jvm_and_unobserved_builds():
    start = datetime(2026, 12, 10).timestamp()
    memory = Memory(1)
    memory.samples = [(start + .01, {7: 99}), (start + .24, {7: 8, 8: 16}), (start + .6, {7: 999})]
    trace = ("2026-12-10 00:00:00,100 INFO jdt.build.started build_id=abc worker_pid=7\n"
             "2026-12-10 00:00:00,300 INFO jdt.build.finished build_id=abc actual=INCREMENTAL errors=0\n")
    assert memory.metrics(trace)["jdt_peak_rss_bytes"] == 8
    assert memory.metrics(trace)["compile_peak_rss_bytes"] == 24
    assert memory.metrics(trace)["compile_samples"] == 1
    assert memory.metrics(trace)["tree_peak_rss_bytes"] == 999
    assert memory.metrics(trace.replace("errors=0", "errors=1"))["jdt_peak_rss_bytes"] is None
    memory.samples = []
    assert memory.metrics(trace)["jdt_peak_rss_bytes"] is None
    assert memory.metrics(trace)["compile_peak_rss_bytes"] is None


def test_maven_peak_uses_compile_goals_not_surefire_or_noop(tmp_path):
    log = tmp_path / "maven.log"
    log.write_text(
        "1970-01-01_08:00:01.000+0800 [INFO] --- maven-compiler-plugin:3.8.1:compile (default) @ lib ---\n"
        "1970-01-01_08:00:02.000+0800 [INFO] --- resources:3.3.1:testResources (default) @ lib ---\n"
        "1970-01-01_08:00:03.000+0800 [INFO] --- compiler:3.11.0:testCompile (default) @ lib ---\n"
        "1970-01-01_08:00:03.100+0800 [INFO] Nothing to compile - all classes are up to date\n"
        "1970-01-01_08:00:04.000+0800 [INFO] --- surefire:3.1:test (default) @ lib ---\n"
    )
    memory = Memory(os.getpid())
    memory.samples = [(1.5, {10: 5, 20: 12}), (2.2, {10: 70}), (3.2, {10: 88}), (4.3, {10: 30, 99: 500})]
    metrics = memory.metrics(native_log=log, system="maven")
    assert metrics["compile_scope"] == "maven_goal" and metrics["compile_samples"] == 1
    assert metrics["compile_peak_rss_bytes"] == 17 and metrics["tree_peak_rss_bytes"] == 530
    assert not list(native_windows(["[INFO] --- compiler:3.11.0:testCompile"], "maven"))


def test_gradle_parallel_tasks_are_not_added_twice(tmp_path):
    log = tmp_path / "gradle.log"
    log.write_text("jolink.regression.compile 1200 1600 :test:compileTestJava\n"
                   "jolink.regression.compile 1000 1500 :lib:compileJava\n> Task :test\n")
    memory = Memory(os.getpid())
    memory.samples = [(1.1, {1: 22}), (1.3, {1: 33, 2: 18}), (1.7, {1: 1000})]
    result = memory.metrics(native_log=log, system="gradle")
    assert result["compile_samples"] == 2 and result["compile_peak_rss_bytes"] == 51
    log.write_text("> Task :compileJava UP-TO-DATE\n")
    assert memory.metrics(native_log=log, system="gradle")["compile_peak_rss_bytes"] is None


@pytest.mark.parametrize("backend", ["gradle_native", "maven_native"])
def test_jolink_native_compile_excludes_probe_runner_and_warm_reuse(backend):
    memory = Memory(os.getpid())
    memory.native_compile_pids.add(2)
    memory.samples = [(0, {1: 10, 3: 900}), (1, {1: 8, 2: 45}), (2, {1: 12, 4: 160})]
    assert memory.metrics(backend=backend)["compile_peak_rss_bytes"] == 53
    memory.samples = [(3, {1: 30, 4: 80})]
    assert memory.metrics(backend=backend)["compile_peak_rss_bytes"] is None


def test_gradle_native_custom_wrapper_uses_joint_compile_not_probe_or_failed_jdt():
    start = datetime(2026, 12, 10).timestamp()
    memory = Memory(os.getpid())
    memory.samples = [(start + .01, {7: 99}), (start + .24, {7: 8, 8: 16}), (start + .6, {7: 999})]
    trace = (
        "2026-12-10 00:00:00,000 INFO gradle.phase operation=gradle_fast_test_bootstrap stage=wrapper_startup\n"
        "2026-12-10 00:00:00,100 INFO gradle.phase operation=gradle_fast_test_bootstrap stage=finished\n"
        "2026-12-10 00:00:00,200 INFO gradle.phase operation=gradle_joint_compile stage=wrapper_startup\n"
        "2026-12-10 00:00:00,300 INFO gradle.phase operation=gradle_joint_compile stage=finished\n"
    )
    assert memory.metrics(trace, backend="gradle_native")["compile_peak_rss_bytes"] == 24


def test_report_compares_cold_and_edited_peaks_without_substituting_whole_run(tmp_path):
    from dataclasses import asdict
    from scripts.java_regression.report import report, save
    from csv import DictReader

    case = example()
    directory = tmp_path / case.key
    directory.mkdir(parents=True)
    save(tmp_path / "run.json", {"config": {"cases": [asdict(case)], "rounds": 3}})
    big = {"tree_peak_rss_bytes": 999 << 20}
    small = {"compile_peak_rss_bytes": 60 << 20, "compile_scope": "jdt_build"}
    save(directory / "result.json", dict(
        case=asdict(case), status="pass", problems=[],
        native={"cold": big, "edit-1": {"compile_peak_rss_bytes": 200 << 20}},
        jolink={"cold": small, "warm": big, "edit-1": small, "edit-2": big,
                "edit-3": {"compile_peak_rss_bytes": 80 << 20}},
    ))
    report(tmp_path)
    with (tmp_path / "summary.csv").open(encoding="utf-8-sig") as stream:
        row, = DictReader(stream)
    assert row["native_cold_compile_mib"] == "" and row["native_cold_tree_mib"] == "999.0"
    assert row["jolink_cold_compile_mib"] == "60.0" and row["jolink_edit_compile_mib"] == "80.0"
    assert row["jolink_edit_compile_measured"] == "2"
    assert "— | 60.0 | 200.0 (1/3) | 80.0 (2/3)" in (tmp_path / "index.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("delta", [{"marker_verified": False}, {"passed":False},
                                    {"tests": 5}, {"builds":[{"actual":"FULL"}]}])
def test_only_comparable_pairs_have_ratios(delta):
    from dataclasses import asdict
    ok = dict(passed=True, tests=1, passed_count=1, marker_verified=True, wall_ms=50)
    result = dict(case=asdict(example()), native={"cold":ok, "edit-1":ok},
                  jolink={"cold":ok, "warm":dict(ok, compiled_source_count=0),
                          "edit-1":dict(ok, wall_ms=25)})
    assert not classify(result, 1)
    assert summarize(dict(result, status="pass", problems=[]))["edit_speedup"] == 2
    result["jolink"]["edit-1"].update(delta)
    assert classify(result, 1)
    assert summarize(dict(result, status="failed", problems=classify(result, 1)))["edit_speedup"] is None


@pytest.mark.parametrize("args", [
    [], ["--run"], ["--suite", "jre-40"], ["--project", "zalando/problem"],
    ["--resume", "--retry-failed"], ["--list", "--run-release"],
])
def test_project_runs_require_explicit_release_opt_in(args, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "cases", lambda **kw: pytest.fail("must stop before loading projects"))
    with pytest.raises(SystemExit) as exc:
        cli.main([*args, "--out", str(tmp_path / "results")])
    assert exc.value.code == 2
    assert not (tmp_path / "results").exists()


def test_listing_never_starts_a_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "execute", lambda *args: pytest.fail("must not build anything"))
    assert cli.main(["--list", "--project", "zalando/problem", "--out", str(tmp_path / "results")]) == 0
    assert "zalando/problem" in capsys.readouterr().out
    assert not (tmp_path / "results").exists()


def test_reference_pins_are_visible_but_not_executable(tmp_path, monkeypatch, capsys):
    only = example(edit="", reference_only="requires isolated review")
    monkeypatch.setattr(cli, "cases", lambda **kw: [only])
    monkeypatch.setattr(cli, "execute", lambda *args: pytest.fail("must not run reference cases"))
    assert cli.main(["--list"]) == 0
    assert "reference only: requires isolated review" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        cli.main(["--run-release", "--out", str(tmp_path / "results")])
    assert exc.value.code == 2
    assert not (tmp_path / "results").exists()


def test_resume_retries_only_failures_and_reports_each_project_once(tmp_path, monkeypatch):
    runs = []
    cases = [example(repo="first/repo"), example(edit="", reference_only="not executable"),
             example(repo="second/repo")]
    monkeypatch.setattr(cli, "cases", lambda **kw: cases)
    monkeypatch.setattr(cli, "git", lambda *args: "revision")

    def run(case, out, opts):
        from dataclasses import asdict
        (out / case.key).mkdir(parents=True)
        runs.append(case.repo)
        status = "blocked" if len(runs) == 1 else "pass"
        return dict(case=asdict(case), native={}, jolink={}, errors={}, status=status, problems=[])

    monkeypatch.setattr(cli, "execute", run)
    cmd = ["--run-release", "--out", str(tmp_path)]
    assert cli.main(cmd) == 1
    assert cli.main(cmd + ["--resume"]) == 1
    assert cli.main(cmd + ["--resume", "--retry-failed"]) == 0
    assert runs == ["first/repo", "second/repo", "first/repo"]
    assert "2/2" in (tmp_path / "index.md").read_text()
    assert len((tmp_path / "summary.csv").read_text().splitlines()) == 3
    assert json.loads(next((tmp_path / "previous").rglob("result.json")).read_text())["status"] == "blocked"
    with pytest.raises(SystemExit):
        cli.main(cmd + ["--resume", "--rounds", "1"])


def test_release_metrics_keep_historical_columns_from_compact_evidence(tmp_path):
    log = tmp_path / "mcp.log"
    log.touch()
    class Session:
        async def call_tool(self, tool, args):
            assert tool == "java_run_tests" and args["detail"]
            return SimpleNamespace(structuredContent={
                "status":"completed","passed":True,"passed_count":3,"tests":4,"failed":0,
                "skipped":1,"elapsed_ms":40,"compiled":0,"environment":{"backend":"jdt"},
                "timing_ms":{"bootstrap":12,"test":7,"runner":17},
            })
    row = asyncio.run(fast_test(Session(), example(), tmp_path, tmp_path,
                             SimpleNamespace(pid=os.getpid()), log, SimpleNamespace(timeout=5)))
    assert row["passed"] and row["compile_backend"]=="jdt" and row["compiled_source_count"]==0
    assert (row["skipped_count"], row["failed_count"]) == (1,0)
    assert (row["total_ms"],row["bootstrap_ms"],row["runner_ms"],row["test_ms"]) == (40,12,17,7)
    assert "compile_ms" not in row
