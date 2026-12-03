from pathlib import Path

from jolink_runtime.launch.idea_environment import IdeaEnvironmentImporter
from jolink_runtime.launch.jdt_compile_session import select_target_system_home
from jolink_runtime.launch.fast_test_manager import FastTestManager, FastTestManagerError
from jolink_runtime.launch.idea_environment import IdeaBuildPreferences
from types import SimpleNamespace
import pytest


def platform(home, version=24):
    (home / "lib").mkdir(parents=True)
    (home / "lib/jrt-fs.jar").write_bytes(b"jrt")
    (home / "release").write_text(f'JAVA_VERSION="{version}"\n')
    return home


def test_target_discovers_registered_idea_home_without_changing_preference(tmp_path, monkeypatch):
    target = platform(tmp_path / "outside-standard-locations")
    table = tmp_path / "idea/options/jdk.table.xml"
    table.parent.mkdir(parents=True)
    table.write_text(f'<application><component><jdk><name value="target"/>'
                     f'<type value="JavaSDK"/><homePath value="{target}"/>'
                     '</jdk></component></application>')
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(IdeaEnvironmentImporter, "_default_idea_config_roots", staticmethod(lambda: (table,)))
    monkeypatch.delenv("JAVA_HOME", raising=False)
    assert select_target_system_home((), 24) == target
    preferred = platform(tmp_path / "preferred")
    assert select_target_system_home((preferred,), 24) == preferred
    existing = platform(tmp_path / ".jdks/existing")
    assert select_target_system_home((), 24) == existing


def test_registered_wrong_level_is_not_used_as_target(tmp_path, monkeypatch):
    registered = platform(tmp_path / "registered", 17)
    target = platform(tmp_path / "path-jdk", 24)
    (target / "bin").mkdir()
    (target / "bin/java").touch()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(IdeaEnvironmentImporter, "registered_jdk_homes", lambda _: (registered,))
    monkeypatch.setattr("jolink_runtime.launch.toolchain.shutil.which", lambda _: str(target / "bin/java"))
    monkeypatch.delenv("JAVA_HOME", raising=False)
    assert select_target_system_home((), 24) == target


def test_fast_test_and_launch_share_home_installations_and_preferences(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("JAVA_HOME", raising=False)
    installed = platform(tmp_path / ".jdks/target", 24)
    build = SimpleNamespace(home=platform(tmp_path / "build", 25))
    preferences = IdeaBuildPreferences()
    assert FastTestManager._select_target_java(preferences, build, target_level=24) == installed
    assert select_target_system_home((build.home,), 24) == installed
    registered = platform(tmp_path / "registered", 24)
    preferences.jdk_homes_by_name["target"] = (registered,)
    assert FastTestManager._select_target_java(preferences, build, target_level=24) == registered


def test_fast_test_preserves_missing_platform_error(monkeypatch, tmp_path):
    from jolink_runtime.launch import fast_test_manager as module
    from jolink_runtime.launch.jdt_compile_session import JdtCompileError
    def missing(*args, **kwargs):
        raise JdtCompileError("JDT_TARGET_PLATFORM_UNAVAILABLE", "missing target")
    monkeypatch.setattr(module, "select_target_system_home", missing, raising=False)
    with pytest.raises(FastTestManagerError) as raised:
        FastTestManager._select_target_java(IdeaBuildPreferences(), SimpleNamespace(home=tmp_path), target_level=24)
    assert raised.value.error_code == "FAST_TEST_TARGET_JDK_UNAVAILABLE"
