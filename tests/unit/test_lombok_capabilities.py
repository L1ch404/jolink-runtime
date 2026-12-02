from zipfile import ZipFile

import pytest

from jolink_runtime.launch.lombok_capabilities import native_lombok_reason


@pytest.mark.parametrize("prefix,suffix", [("", ".class"), ("", ".SCL.lombok"), ("SCL.lombok/", ".SCL.lombok")])
def test_configuration_api_not_dependency_version_selects_native(tmp_path, prefix, suffix):
    jar = tmp_path / "unchanged-business-dependency.jar"
    with ZipFile(jar, "w") as archive:
        archive.writestr(prefix + "lombok/core/LombokConfiguration" + suffix, b"class")
    assert native_lombok_reason((jar,))
    with ZipFile(jar, "a") as archive:
        for name in ("ConfigurationFile", "ConfigurationFileToSource"):
            archive.writestr(prefix + "lombok/core/configuration/" + name + suffix, b"class")
    assert native_lombok_reason((jar,)) is None


def test_no_lombok_does_not_select_native():
    assert native_lombok_reason(()) is None
