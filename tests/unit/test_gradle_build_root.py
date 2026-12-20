import os

import pytest

from jolink_runtime.launch.gradle_probe import (
    GradleProbeError,
    ProductGradleProbe,
    gradle_arguments,
    gradle_task_command,
    gradle_build_root,
    gradle_wrapper,
    wrapper_version,
    gradle_configuration_inputs,
)


def test_repository_scripts_are_ordered_and_relative_to_build_not_borrowed_wrapper(tmp_path, monkeypatch):
    wrapper(tmp_path)
    root = tmp_path / "nested"
    child = root / "module"
    child.mkdir(parents=True)
    (root / "settings.gradle").touch()
    scripts = [root / name for name in ("镜像 1.gradle", "b.gradle.kts", "c.gradle", "d.gradle")]
    for file in scripts:
        file.touch()
    monkeypatch.setenv("GRADLE_ARGS", '-I "镜像 1.gradle" --init-script=b.gradle.kts -Ic.gradle --init-script d.gradle -o')
    args = gradle_arguments(root)
    assert args.offline and list(args.init_scripts) == scripts
    assert set(scripts) <= set(gradle_configuration_inputs(child))


@pytest.mark.parametrize("value", ["--init-script", "--init-script=", "-I --offline", "clean", '-I "bad'])
def test_gradle_arguments_cannot_add_tasks_or_empty_scripts(tmp_path, value):
    with pytest.raises(GradleProbeError) as error:
        gradle_arguments(tmp_path, value)
    assert error.value.error_code == "GRADLE_ARGUMENTS_UNSUPPORTED"


def test_gradle_user_scripts_can_be_added_after_a_cached_probe(tmp_path, monkeypatch):
    from jolink_runtime.launch.configuration_inputs import build_configuration_stamps
    home = tmp_path / "user"
    monkeypatch.setenv("GRADLE_USER_HOME", str(home))
    inputs = gradle_configuration_inputs(tmp_path)
    def snapshot():
        return build_configuration_stamps(tmp_path, "gradle", inputs)
    directory = home / "init.d"
    directory.mkdir(parents=True)
    initial = snapshot()
    (directory / "notes.txt").touch()
    assert snapshot() == initial
    script = directory / "repos.gradle.kts"
    script.touch()
    assert snapshot() != initial
    script.unlink()
    assert snapshot() == initial


def wrapper(root, version="9.5.1"):
    root.mkdir(parents=True, exist_ok=True)
    script = root / ("gradlew.bat" if os.name == "nt" else "gradlew")
    script.touch()
    props = root / "gradle/wrapper/gradle-wrapper.properties"
    props.parent.mkdir(parents=True, exist_ok=True)
    props.write_text(
        f"distributionUrl=https://services.gradle.org/distributions/gradle-{version}-bin.zip\n"
    )
    return script


@pytest.mark.parametrize("settings", ["settings.gradle", "settings.gradle.kts"])
def test_subproject_and_independent_build_share_wrapper_not_settings(
    tmp_path, settings
):
    script = wrapper(tmp_path)
    (tmp_path / settings).touch()
    child = tmp_path / "tools/child"
    child.mkdir(parents=True)
    (child / "build.gradle").touch()
    assert gradle_build_root(child) == tmp_path
    inputs = gradle_configuration_inputs(child)
    assert tmp_path / settings in inputs
    assert (
        child / settings in inputs
    )  # A new independent build invalidates the old model.
    (child / settings).touch()
    assert gradle_build_root(child) == child
    assert gradle_wrapper(child) == script
    assert wrapper_version(child) == "9.5.1"
    inputs = gradle_configuration_inputs(child)
    assert script in inputs
    assert tmp_path / "gradle/wrapper/gradle-wrapper.properties" in inputs
    assert tmp_path / "gradle/wrapper/gradle-wrapper.jar" in inputs
    assert tmp_path / settings not in inputs
    own = wrapper(child, "8.14")
    assert own in inputs  # Creation of a local wrapper invalidates the prior snapshot.
    assert gradle_build_root(child) == child
    assert gradle_wrapper(child) == own
    assert wrapper_version(child) == "8.14"


def test_wrapper_does_not_override_settings_owner(tmp_path):
    wrapper(tmp_path)
    (tmp_path / "settings.gradle").touch()
    child = tmp_path / "module"
    wrapper(child)
    assert gradle_build_root(child) == tmp_path


@pytest.mark.parametrize("version", ["4.10.2", "6.4.1", "6.5", "6.5.1", "6.6", "6.7.1", "8.14", "9.4.1"])
def test_gradle_options_follow_the_invoked_wrapper_in_every_scope(tmp_path, monkeypatch, version):
    script = wrapper(tmp_path, version)
    project = tmp_path / "project"
    project.mkdir()
    (project / "settings.gradle").touch()
    init = project / "build setup.gradle"
    init.touch()
    monkeypatch.setenv("GRADLE_ARGS", '-I "build setup.gradle" -o')
    probe = ProductGradleProbe.load()
    expected = "OFF" if version in {"6.5", "6.5.1"} else "false"
    for scope in ("test", "runtime"):
        prepared = probe.prepare(tmp_path / scope, scope=scope)
        export = probe.command(wrapper=script, prepared=prepared, arguments=gradle_arguments(project))
        _, native = gradle_task_command(tmp_path / scope, project, scope, (":classes",), ())
        for command in (export, native):
            assert [p for p in command if p.startswith("-Dorg.gradle.unsafe.configuration-cache=")] == [
                "-Dorg.gradle.unsafe.configuration-cache=" + expected]
            assert "-Dorg.gradle.configuration-cache=false" in command
            assert "-Dorg.gradle.unsafe.isolated-projects=false" in command
            assert command.count("--offline") == 1 and str(init.resolve()) in command
            assert "-Djolink.gradle.scope=" + scope in command
        assert export[-1] == prepared.task_name and native[-1] == ":classes"
        assert "-Djolink.gradle.nativeCompile=true" in native and prepared.task_name not in native


def test_standalone_build_and_missing_wrapper(tmp_path):
    child = tmp_path / "child"
    child.mkdir()
    (child / "build.gradle.kts").touch()
    assert gradle_build_root(child) is None
    script = wrapper(tmp_path)
    assert gradle_build_root(child) == child
    assert gradle_wrapper(child) == script
