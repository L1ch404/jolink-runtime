from zipfile import ZipFile

import pytest

from jolink_runtime.launch.lombok_capabilities import native_lombok_reason, lombok_artifacts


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


@pytest.mark.parametrize("manifest", ["Lombok-Version: 1.18.12\r\n", "Lombok-Version: 1.18.\r\n 12\r\n"])
def test_version_comes_from_jar_not_filename(tmp_path, manifest):
    jar = tmp_path / "lombok-1.18.48.jar"
    with ZipFile(jar, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\r\n" + manifest + "\r\nName: unrelated\r\nLombok-Version: 9.9\r\n")
    assert lombok_artifacts([str(jar) + "=ECJ"]) == [{"path": str(jar), "version": "1.18.12", "version_source": "manifest:Lombok-Version"}]


def test_missing_version_is_unknown_and_replacement_is_reread(tmp_path):
    jar = tmp_path / "lombok-1.18.12.jar"
    with ZipFile(jar, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n\n")
    assert lombok_artifacts([jar])[0]["version"] is None
    with ZipFile(jar, "w") as archive:
        archive.writestr("META-INF/maven/org.projectlombok/lombok/pom.properties", "version=1.18.48\n")
    assert lombok_artifacts([jar])[0]["version"] == "1.18.48"


@pytest.mark.parametrize("message,code", [
    ("java.lang.ClassNotFoundException: lombok.core.LombokConfiguration", "LOMBOK_JDT_INCOMPATIBLE"),
    ("IOException: cannot read lombok.config", "LOMBOK_CONFIGURATION_FAILED"),
])
def test_configuration_failure_preserves_cause_and_version(tmp_path, message, code):
    from jolink_runtime.launch.lombok_configuration import LombokConfigurationInputs
    from jolink_runtime.launch.jdt_compile_session import JdtCompileError
    jar = tmp_path / "renamed.jar"
    with ZipFile(jar, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Lombok-Version: 1.18.12\n\n")
    tracker = LombokConfigurationInputs(tmp_path, enabled=True, java_agents=[str(jar) + "=ECJ"])
    with pytest.raises(JdtCompileError) as captured:
        tracker._groups({"ok": False, "message": message})
    assert captured.value.error_code == code
    assert message in str(captured.value)
    assert captured.value.context["lombok_artifacts"][0]["version"] == "1.18.12"


def test_success_does_not_read_metadata(tmp_path, monkeypatch):
    from jolink_runtime.launch.lombok_configuration import LombokConfigurationInputs
    import jolink_runtime.launch.lombok_capabilities as capabilities
    monkeypatch.setattr(capabilities, "lombok_artifacts", lambda _: pytest.fail("no metadata I/O on success"))
    assert LombokConfigurationInputs(tmp_path, enabled=True)._groups({"ok": True, "groups": []}) == {}
