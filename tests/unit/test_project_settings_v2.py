"""Configuration is isolated from compilation caches, requests and other projects."""

from types import SimpleNamespace

from jolink_runtime.core.dispatcher import parse_project_launch_request, parse_runtime_action
from jolink_runtime.launch.project_restart import restart_request

import anyio
import pytest

from jolink_runtime.launch import project_config
from jolink_runtime.launch.project_config import ProjectSettings
from jolink_runtime.server.mcp_server import RuntimeMCPBoundary
from jolink_runtime.server.requests import Request


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(project_config, "jolink_cache_root", lambda: tmp_path / "cache")
    project = tmp_path / "app"
    project.mkdir()
    (project / "pom.xml").touch()
    return project


def config(root, settings, **fields):
    return Request("java_project_config", {"project_path": str(root), "detail": True, **fields}).prepare(
        settings, None
    )


def test_inputs_report_independent_failures_and_do_not_dispatch(root):
    (root / "build.gradle").touch()
    boundary = RuntimeMCPBoundary()

    async def scenario():
        result = await boundary.call_tool(
            "java_start_app",
            {
                "project_path": str(root),
                "ready_port": 70000,
                "launch_options": {"app_jdk_home": str(root / "bad")},
            },
        )
        assert {i["field"] for i in result.structuredContent["issues"]} == {
            "ready_port",
            "launch_options.app_jdk_home",
            "main_class",
            "build_system",
        }
        assert result.structuredContent["deferred"]
        assert boundary.dispatcher.sessions.session_keys == ()
        missing = await boundary.call_tool("java_run_tests", {})
        assert {i["field"] for i in missing.structuredContent["issues"]} == {"tests", "project_path"}

    anyio.run(scenario)


def test_invalid_patch_does_not_store_valid_siblings_or_arguments(root):
    settings = ProjectSettings()
    assert config(root, settings, ready_port=8080, main_class="example.Main")["ok"]
    before = project_config._file(root).read_bytes()
    rejected = config(
        root,
        settings,
        ready_port=-1,
        build_jdk_home=str(root),
        maven_settings=str(root),
        maven_home=str(root),
        test_jdk_home=str(root / "missing"),
    )
    assert {i["field"] for i in rejected["issues"]} == {
        "ready_port",
        "build_jdk_home",
        "maven_settings",
        "maven_home",
        "test_jdk_home",
    }
    assert not config(root, settings, reset=["all"], ready_port=8111)["ok"]
    assert not config(root, settings, reset=["ready_port", "all"])["ok"]
    assert config(root, settings, vm_args=["-Dpassword=never-store"])["status"] != "saved"
    assert project_config._file(root).read_bytes() == before
    assert config(root, settings, reset=["ready_port"])["config"] == {"main_class": "example.Main"}


def test_session_entry_override_and_disk_isolation(root):
    settings = ProjectSettings()
    other = ProjectSettings()
    assert config(root, settings, main_class="example.A", ready_port=8181)["ok"]
    assert config(root, settings, scope="session", launch_name="Temporary", ready_port=8282)["ok"]
    assert config(root, settings)["config"] == {"launch_name": "Temporary", "ready_port": 8282}
    saved = config(root, other)
    assert saved["config"] == {"main_class": "example.A", "ready_port": 8181}
    assert other.effective(root, {"launch_name": "Temporary"})[0] == {"launch_name": "Temporary"}
    assert config(root, settings, scope="session", reset=["all"])["config"] == saved["config"]
    assert settings.effective(root.parent)[0] == {}
    other.change(root, {"main_class": "example.B", "ready_port": 9191}, remember=True)
    assert config(root, settings)["config"] == saved["config"]
    assert config(root, settings, reset=["all"])["config"] == {}


def test_settings_are_partitioned_by_build_system(root):
    settings = ProjectSettings()
    (root / "settings.gradle.kts").touch()
    assert not config(root, settings, main_class="unknown.Main")["ok"]
    config(root, settings, build_system="maven", main_class="example.A", ready_port=8181)
    config(root, settings, build_system="gradle", main_class="example.B", gradle_test_task=":app:test")
    assert config(root, settings)["config"] == {
        "build_system": "gradle",
        "main_class": "example.B",
        "gradle_test_task": ":app:test",
    }
    assert config(root, settings, build_system="maven")["config"] == {
        "build_system": "maven",
        "main_class": "example.A",
        "ready_port": 8181,
    }


def test_restart_inherits_override_until_defaults_change(root):
    settings = ProjectSettings()
    config(root, settings, main_class="example.Main", ready_port=8123)
    request = Request(
        "java_start_app",
        {
            "project_path": str(root),
            "ready_port": 8181,
            "launch_options": {"vm_args": ["-Dsecret=not-saved"]},
        },
    )
    _, args = request.prepare(settings, None)
    runtime = SimpleNamespace(
        _last_project_request=parse_project_launch_request({**args, "action": "run"})
    )
    assert "not-saved" not in project_config._file(root).read_text()
    for change, port in (({}, 8181), ({"ready_port": 8282}, 8282), ({"reset": ["ready_port"]}, 0)):
        config(root, settings, **change)
        _, command = Request("java_restart_app", {}).prepare(settings, runtime)
        runtime._last_project_request = restart_request(
            runtime._last_project_request, parse_runtime_action(command)
        )
        assert runtime._last_project_request.ready_port == port
        assert runtime._last_project_request.vm_args == ("-Dsecret=not-saved",)


def test_stale_settings_have_a_source_but_do_not_block_an_explicit_override(root):
    settings = ProjectSettings()
    file = root / "settings.xml"
    file.touch()
    config(root, settings, maven_settings=str(file))
    file.unlink()
    req = Request("java_run_tests", {"project_path": str(root), "tests": ["example.Test"]})
    issue = req.prepare(settings, None)["issues"][0]
    assert (issue["tool"], issue["field"], issue["source"]) == (
        "java_project_config",
        "maven_settings",
        "saved_project",
    )
    config(root, settings, reset=["maven_settings"])
    assert config(root, settings)["config"] == {}


@pytest.mark.parametrize("remember", [True, False])
def test_pending_app_settings_bind_to_first_entry_and_are_resettable(root, remember):
    settings = ProjectSettings()
    settings.change(root, {"ready_port": 8080, "app_jdk_home": "/jdk8"})
    a = {"main_class": "example.A"}
    b = {"launch_name": "Other"}
    assert settings.effective(root, a)[0]["ready_port"] == 8080
    settings.change(root, a, remember=remember)
    assert settings.effective(root, b)[0] == b
    settings.change(root, b)
    assert settings.effective(root)[0] == b
    settings.change(root, a)
    assert settings.effective(root)[0] == {**a, "ready_port": 8080, "app_jdk_home": "/jdk8"}
    settings.change(root, {}, reset=["ready_port", "app_jdk_home"])
    assert ProjectSettings().effective(root)[0] == a


def test_reset_clears_unbound_and_selected_values_in_existing_file(root):
    settings = ProjectSettings()
    settings.change(root, {"ready_port": 8080})
    path = project_config._file(root)
    disk = project_config._load(path)
    disk["remembered"] = {"maven": {"entry": {"main_class": "example.A"}}}
    project_config._atomic_json(path, disk)
    assert settings.effective(root, {"main_class": "example.B"})[0] == {"main_class": "example.B"}
    assert config(root, settings, reset=["ready_port"])["config"] == {"main_class": "example.A"}


@pytest.mark.parametrize("switch_system", [False, True])
@pytest.mark.parametrize("reset", [False, True])
def test_project_write_targets_disk_even_with_a_session_override(root, switch_system, reset):
    settings = ProjectSettings()
    if switch_system:
        (root / "build.gradle").touch()
    config(root, settings, build_system="maven", main_class="example.App", ready_port=8080)
    session = dict(scope="session", launch_name="Temporary", ready_port=9090)
    if switch_system:
        session["build_system"] = "gradle"
    config(root, settings, **session)
    result = config(root, settings, **({"reset": ["ready_port"]} if reset else {"ready_port": 8181}))
    assert result["config"]["ready_port"] == 9090
    before = ProjectSettings().effective(root)[0]
    assert before.get("ready_port") == (None if reset else 8181)
    assert "ready_port" not in ProjectSettings().effective(root, {"launch_name": "Temporary"})[0]
    assert config(root, settings, scope="session", reset=["all"])["config"] == before


@pytest.mark.parametrize(
    "raw", ["{broken", "[]", "null", '{"project":[]}', '{"remembered":{"maven":{"apps":[]}}}']
)
def test_bad_configuration_is_recoverable_without_touching_session_or_other_roots(root, raw):
    async def scenario():
        boundary = RuntimeMCPBoundary()

        async def call(**args):
            result = await boundary.call_tool(
                "java_project_config", dict(project_path=str(root), **args)
            )
            return result.structuredContent

        await call(scope="session", main_class="example.Temporary")
        await call(build_system="maven")
        other = root.parent
        boundary._settings.change(other, {"main_class": "other.App"})
        path = project_config._file(root)
        path.write_text(raw, encoding="utf-8")
        for args in ({}, {"reset": ["ready_port"]}, {"ready_port": 8080}):
            failed = await call(**args)
            assert not failed["ok"] and failed["error_code"] == "PROJECT_CONFIG_UNAVAILABLE", failed
            assert "reset" in failed["suggested_next_step"] and "all" in failed["suggested_next_step"]
            assert path.read_text(encoding="utf-8") == raw
        cleared = await call(reset=["all"])
        assert cleared["ok"] and cleared["config"] == {"main_class": "example.Temporary"}
        assert ProjectSettings().effective(root)[0] == {}
        assert ProjectSettings().effective(other)[0]["main_class"] == "other.App"
        assert (await call(ready_port=8080))["ok"]
        await boundary.shutdown()

    anyio.run(scenario)


def test_project_update_does_not_follow_session_build_or_write_a_temporary_port(root):
    boundary = RuntimeMCPBoundary()
    settings = boundary._settings
    config(root, settings, main_class="demo.Default")
    config(root, settings, scope="session", launch_name="Temp")
    request = Request("java_start_app", {"project_path": str(root), "ready_port": 8888})
    request.prepare(settings, None)
    boundary._remember(request, {"ok": True, "startup_state": "ready"})
    assert ProjectSettings().effective(root)[0] == {"main_class": "demo.Default"}


def test_session_build_is_not_a_persistent_choice_for_ambiguous_roots(root):
    settings = ProjectSettings()
    (root / "settings.gradle").touch()
    config(root, settings, scope="session", build_system="gradle")
    request = Request(
        "java_run_tests",
        {"project_path": str(root), "tests": ["example.Test"], "gradle_test_task": ":app:test"},
    )
    request.prepare(settings, None)
    boundary = RuntimeMCPBoundary()
    boundary._settings = settings
    boundary._remember(request, {"ok": True, "passed": True})
    assert not config(root, settings, ready_port=8181)["ok"]
    assert ProjectSettings().effective(root)[0] == {}


def test_switching_build_system_uses_that_systems_saved_entry(root):
    (root / "build.gradle").touch()
    s = ProjectSettings()
    config(root, s, build_system="maven", main_class="one.Main", ready_port=8080)
    config(root, s, build_system="gradle", launch_name="two", ready_port=9090)
    back = config(root, s, build_system="maven", ready_port=8181)
    assert back["config"] == {"build_system": "maven", "main_class": "one.Main", "ready_port": 8181}
    assert config(root, s, build_system="gradle")["config"]["ready_port"] == 9090


def test_compile_uses_build_config_not_application_or_runner_settings(root):
    settings = ProjectSettings()
    settings.change(root, {"build_system": "maven", "main_class": "sample.Boot",
                           "app_jdk_home": "/stale-app", "test_jdk_home": "/stale-test",
                           "maven_settings": str(root / "pom.xml")})
    req = Request("java_compile", {"project_path": str(root), "tests": ["ignored"], "wait_seconds": 0})
    tool, command = req.prepare(settings, None)
    assert req.ignored == ["tests"]
    assert tool == "java_fast_test" and command["compile_scope"] == "main"
    assert command["maven_settings"] == str(root / "pom.xml")
    assert not command["tests"] and command["timeout"] == 0
    assert not {"java_home", "main_class", "launch_name"} & command.keys()
    bad = Request("java_compile", {"scope": "all"}).prepare(settings, None)
    assert {i["field"] for i in bad["issues"]} == {"project_path", "scope"}
    mixed = Request("java_status", {"compile_id": "c", "test_run_id": "t"}).prepare(settings, None)
    assert mixed["issues"][0]["reason"] == "conflict"
