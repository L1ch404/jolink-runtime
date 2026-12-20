from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest

from jolink_runtime.launch.fast_test import FastTestError, FastTestResult
from jolink_runtime.launch.test_execution import (
    _mockito_agent,
    execution_groups,
    run_test_executions,
    runtime_options,
    split_jvm_arguments,
)


def test_jvm_tokens_keep_windows_paths_and_quoted_values():
    assert split_jvm_arguments(
        r'-Xss256k -Dpath=C:\work\fixture -Dlabel="中文 value" -Dempty=""'
    ) == ("-Xss256k", r"-Dpath=C:\work\fixture", "-Dlabel=中文 value", "-Dempty=")


def _agent_jar(path, premain=None, version="5.8.0"):
    headers = ["Manifest-Version: 1.0", "Bundle-Version: " + version]
    with zipfile.ZipFile(path, "w") as jar:
        if premain:
            headers.append("Premain-Class: " + premain)
            jar.writestr(premain.replace(".", "/") + ".class", b"")
        jar.writestr("META-INF/MANIFEST.MF", "\r\n".join(headers) + "\r\n\r\n")
    return path


def test_mockito_preload_uses_only_supported_project_agents(tmp_path):
    def agent(*paths):
        return _mockito_agent(paths, (), {}, tmp_path)

    buddy = _agent_jar(tmp_path / "byte-buddy-agent-1.jar", "net.bytebuddy.agent.Installer")
    early = _agent_jar(tmp_path / "mockito-core-5.8.jar")
    current = _agent_jar(tmp_path / "mockito-core-5.17.jar", "org.mockito.internal.PremainAttach", "5.17.0")
    assert agent(buddy, current) == current
    assert agent(early, buddy) == buddy
    assert agent(early) is None
    assert agent(buddy) is None
    assert agent(_agent_jar(tmp_path / "mockito-core-4.jar", version="4.11.0"), buddy) is None
    assert agent(_agent_jar(tmp_path / "mockito-core-other.jar", "other.Agent"), buddy) is None
    assert agent(early, _agent_jar(tmp_path / "byte-buddy-agent-other.jar", "other.Agent")) is None
    current.write_bytes(b"not a jar")
    assert agent(current, buddy) is None


@pytest.mark.parametrize("key", [None, "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"])
@pytest.mark.parametrize("premain", ["org.mockito.internal.PremainAttach", "net.bytebuddy.agent.Installer"])
def test_explicit_test_agent_takes_precedence_even_when_renamed(tmp_path, key, premain):
    core = _agent_jar(tmp_path / "mockito-core-5.17.jar", "org.mockito.internal.PremainAttach", "5.17.0")
    selected = _agent_jar(tmp_path / "custom agent.jar", premain)
    flag = f"-javaagent:{selected.name}=options"
    args, env = ((), {key: f'"{flag}"'}) if key else ((flag,), {})
    assert _mockito_agent([core], args, env, tmp_path) is None
    other = _agent_jar(tmp_path / "other.jar", "other.Coverage")
    assert _mockito_agent([core], [f"-javaagent:{other}"], {}, tmp_path) == core


def test_file_properties_override_legacy_properties(project):
    e = execution(
        extra="<systemProperties><property><name>value</name><value>legacy</value></property></systemProperties>",
        fileSystemPropertiesPrivate={"value": "file"},
    )
    assert "-Dvalue=file" in runtime_options(e, project)[0]["jvm_arguments"]


@pytest.mark.parametrize("name", ["unit", "it"])
def test_explicit_jvm_precedes_toolchain_and_extra_runtime_facts_stay_local(project, name):
    extra = """<jdkToolchain><version>11</version></jdkToolchain>
    <additionalClasspathDependencies><dependency><artifactId>library</artifactId></dependency></additionalClasspathDependencies>
    <promoteUserPropertiesToSystemProperties>true</promoteUserPropertiesToSystemProperties>
    <systemPropertyVariables><value>pom</value></systemPropertyVariables>
    <useManifestOnlyJar>false</useManifestOnlyJar><reportTestTimestamp>true</reportTestTimestamp>
    <stackTraceFilterPrefixes><prefix>a</prefix></stackTraceFilterPrefixes>"""
    facts = dict(testJavaExecutable="tool/bin/java", additionalTestClasspath=["library.jar"],
                 userPropertiesPrivate={"value": "cli"})
    opts, notes = runtime_options(execution(name, extra=extra, **facts), project)
    assert not notes and not opts["use_manifest_only_jar"]
    assert opts["java_executable"] == Path("tool/bin/java")
    assert opts["additional_classpath"] == (Path("library.jar"),)
    assert opts["jvm_arguments"] == ("-ea", "-Dvalue=cli")
    with_jvm = execution(name, extra=extra+"<jvm>direct/java</jvm>", **facts)
    assert runtime_options(with_jvm, project)[0]["java_executable"] == project.module_root / "direct/java"
    with pytest.raises(FastTestError) as error:
        runtime_options(execution(name, extra=extra), project)
    assert error.value.context["unsupported_configuration_names"] == [
        "additionalClasspathDependencies", "promoteUserPropertiesToSystemProperties"]


def test_new_scheduling_and_reporting_options_do_not_reject_explicit_selection(project):
    opts, notices = runtime_options(execution(extra="""
       <runLastFailed>true</runLastFailed><failOnFlakeCount>2</failOnFlakeCount>
       <debugForkedProcess>false</debugForkedProcess><stackTraceMaxFrames>10</stackTraceMaxFrames>
       <useManifestOnlyJar>true</useManifestOnlyJar><skipExec>true</skipExec>"""), project)
    assert opts["use_manifest_only_jar"]
    assert notices == ["failOnFlakeCount", "runLastFailed"]


def test_system_loader_transport_flag_does_not_reject_standalone_runner(project):
    disabled, _ = runtime_options(execution(extra="<useSystemClassLoader>false</useSystemClassLoader>"), project)
    enabled, _ = runtime_options(execution(extra="<useSystemClassLoader>true</useSystemClassLoader>"), project)
    assert disabled == enabled


def test_modern_property_container_accepts_named_property_entries(project):
    e = execution(
        extra="<systemPropertyVariables>\n<property><name>path</name><value>folder</value></property>\n</systemPropertyVariables>"
    )
    assert runtime_options(e, project)[0]["jvm_arguments"] == ("-ea", "-Dpath=folder")


@pytest.mark.parametrize("kind", ["unit", "it"])
def test_listener_names_belong_to_the_selected_execution_not_a_compiler(project, kind):
    properties = """<properties>
        <property><name>listener</name><value>demo.Z, demo.A</value></property>
        <property><name>usedefaultlisteners</name><value>false</value></property>
    </properties>"""
    options, changes = runtime_options(execution(kind, extra=properties), project)
    assert options["framework_options"] == {"listeners": "demo.Z, demo.A", "use_default_listeners": "false"}
    assert "framework" not in options and not changes
    assert not runtime_options(execution(kind), project)[0]["framework_options"]


def test_development_policy_reports_fork_isolation_changes(project):
    e = execution(
        extra="<forkCount>0</forkCount><reuseForks>false</reuseForks><parallel>none</parallel>"
    )
    assert runtime_options(e, project)[1] == ["forkCount", "reuseForks"]


def test_method_patterns_and_negative_includes_choose_execution():
    unit = execution(patterns="**/UnitTest.java")
    it = execution("it", "**/FooIT#one+two,!**/FooIT#blocked")
    assert execution_groups((unit, it), ("a.FooIT#two",))[0][0] is it
    assert execution_groups((unit, it), ("a.FooIT#blocked",))[0][0] is unit


def test_execution_groups_stop_on_cancellation(project):
    project.test_executions = (execution(), execution("it", "**/*IT.java"))
    calls = []

    def check():
        if calls:
            raise FastTestError("TEST_CANCELLED", "cancelled between groups")

    def run(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace()

    attempt = SimpleNamespace(
        tests=("x.FooTest", "x.FooIT"),
        output_logs=(),
        timeout_seconds=30,
        owner=object(),
        require_not_cancelled=check,
    )
    with pytest.raises(FastTestError) as error:
        run_test_executions(
            SimpleNamespace(run=run), project, attempt, project.module_root / "run"
        )
    assert error.value.error_code == "TEST_CANCELLED" and len(calls) == 1


def execution(name="unit", patterns="**/*Test.java", extra="", **values):
    return {
        "id": name,
        "kind": "surefire" if name == "unit" else "failsafe",
        "configurationPrivate": f"<configuration><includes><include>{patterns}</include></includes>{extra}</configuration>",
        "workingDirectory": "/tmp",
        "enableAssertions": True,
        **values,
    }


@pytest.fixture
def project(tmp_path):
    return SimpleNamespace(
        module_root=tmp_path,
        test_java_executable=tmp_path / "java",
        runner_environment={"INHERIT": "yes", "REMOVE": "old"},
        runner_jvm_arguments=(),
        test_framework=None,
        test_run_order="",
        test_working_directory=tmp_path,
        compiler=SimpleNamespace(
            test_output_directory=tmp_path / "tests",
            output_directory=tmp_path / "classes",
        ),
        runtime_classpath=(),
        test_executions=(),
    )


@pytest.mark.parametrize(
    "selectors", [("x.FooTest#one",), ("x.FooTest",), ("x.FooTest", "x.BarTest")]
)
def test_development_scheduling_does_not_depend_on_selector_count(project, selectors):
    e = execution(
        extra="<parallel>methods</parallel><threadCount>8</threadCount><forkCount>4</forkCount>"
    )
    assert execution_groups((e,), selectors) == [(e, selectors)]
    _, notes = runtime_options(e, project)
    assert notes == ["forkCount", "parallel", "threadCount"]


@pytest.mark.parametrize(
    "pattern,selector",
    [
        ("**/*IT.java", "a.b.SampleIT"),
        ("**/FooTest.class", "a.FooTest#one"),
        ("a.b.FooTest", "a.b.FooTest"),
        ("**/FooTest#one", "a.FooTest#one"),
        ("%regex[.*/.*IT.class]", "a.b.SampleIT"),
    ],
)
def test_resolved_discovery_rules_route_environment(pattern, selector):
    unit, integration = execution(patterns="**/Unit.java"), execution("it", pattern)
    assert execution_groups((unit, integration), (selector,)) == [
        (integration, (selector,))
    ]


def test_explicit_tests_not_silently_filtered_and_environment_not_merged(project):
    unit = execution(extra="<excludes><exclude>**/FooTest.java</exclude></excludes>")
    it = execution("it", "**/*IT.java", configurationError="IOException")
    assert execution_groups((unit, it), ("a.FooTest",)) == [(unit, ("a.FooTest",))]
    runtime_options(
        unit, project
    )  # Irrelevant broken Failsafe does not veto unit tests.
    with pytest.raises(FastTestError, match="resolve"):
        runtime_options(it, project)


def test_runtime_values_are_preserved_and_report_settings_do_not_block(project):
    e = execution(
        extra="""<argLine>-Xss256k -Dfixture="two words" -da</argLine>
<systemPropertyVariables><label> 中文 = text </label></systemPropertyVariables>
<additionalClasspathElements><additionalClasspathElement>fixtures</additionalClasspathElement></additionalClasspathElements>
<groups>fast | unit</groups><excludedGroups>slow</excludedGroups>
<includeJUnit5Engines><engine>junit-jupiter</engine></includeJUnit5Engines>
<properties><configurationParameters>custom.key = value</configurationParameters></properties>
<printSummary>false</printSummary><reportsDirectory>reports</reportsDirectory>""",
        environmentOverridesPrivate={"REMOVE": None, "EMPTY": "", "LABEL": "中文"},
    )
    opts, notes = runtime_options(e, project)
    assert opts["jvm_arguments"] == (
        "-ea",
        "-Xss256k",
        "-Dfixture=two words",
        "-da",
        "-Dlabel= 中文 = text ",
    )
    assert opts["environment"] == {
        "INHERIT": "yes",
        "REMOVE": None,
        "EMPTY": "",
        "LABEL": "中文",
    }
    assert opts["additional_classpath"] == (project.module_root / "fixtures",)
    assert opts["framework_options"] == {
        "groups": "fast | unit",
        "excluded_groups": "slow",
        "include_engines": "junit-jupiter",
        "configuration_parameters": "custom.key = value",
    }
    assert not notes


def test_unimplemented_runtime_setting_only_rejects_its_selected_execution(project):
    bad = execution(
        "it", "**/*IT.java", "<suiteXmlFiles><file>suite.xml</file></suiteXmlFiles>"
    )
    good = execution()
    assert execution_groups((good, bad), ("x.UnitTest",))[0][0] is good
    with pytest.raises(FastTestError) as error:
        runtime_options(bad, project)
    assert error.value.context["unsupported_configuration_names"] == ["suiteXmlFiles"]


def test_groups_share_timeout_and_aggregate_failures(project, monkeypatch):
    project.test_executions = (execution(), execution("it", "**/*IT.java"))
    calls = []

    def run(**kwargs):
        calls.append(kwargs)
        passed = len(calls) == 1
        return FastTestResult(
            "id",
            "junit5",
            1,
            int(passed),
            int(not passed),
            int(not passed),
            0,
            0,
            passed,
            5,
            () if passed else ({"name": "failed"},),
            False,
            Path("log"),
        )

    ticks = iter([100, 101, 110])
    monkeypatch.setattr(
        "jolink_runtime.launch.test_execution.time.monotonic", lambda: next(ticks)
    )
    attempt = SimpleNamespace(
        tests=("x.FirstTest", "x.SecondIT"),
        output_logs=(),
        timeout_seconds=30,
        owner=object(),
        require_not_cancelled=lambda: None,
    )
    result, ids, _ = run_test_executions(
        SimpleNamespace(run=run), project, attempt, project.module_root / "run"
    )
    assert [c["timeout_seconds"] for c in calls] == [29, 20]
    assert (
        result.tests == 2
        and result.passed_count == 1
        and result.failed_count == 1
        and not result.passed
    )
    assert ids == ["unit", "it"]
