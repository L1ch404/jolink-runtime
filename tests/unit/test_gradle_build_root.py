import os

import pytest

from jolink_runtime.launch.gradle_probe import (
    gradle_build_root,
    gradle_wrapper,
    wrapper_version,
    gradle_configuration_inputs,
)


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


def test_standalone_build_and_missing_wrapper(tmp_path):
    child = tmp_path / "child"
    child.mkdir()
    (child / "build.gradle.kts").touch()
    assert gradle_build_root(child) is None
    script = wrapper(tmp_path)
    assert gradle_build_root(child) == child
    assert gradle_wrapper(child) == script
