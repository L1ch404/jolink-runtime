import xml.etree.ElementTree as ET
import pytest
from jolink_runtime.launch.compiler_profile import classify_compiler_arguments
from jolink_runtime.launch.maven_compiler_policy import native_compiler_required


@pytest.mark.parametrize("configuration,args,native", [
    ("<verbose>true</verbose>", ["-verbose", "-Xdiags:verbose", "-Xlint:deprecation"], False),
    ("<proc>none</proc>", ["-proc:none"], False),
    ("<proc>full</proc>", ["-proc:full"], False),
    ("<failOnWarning>false</failOnWarning>", [], False),
    ("<failOnWarning>true</failOnWarning>", [], False),
    ("", ["-Werror", "-Xlint:unchecked"], False),
    ("<failOnWarning>true</failOnWarning>", ["-Werror", "-Xplugin:Unknown"], True),
    ("<proc>only</proc>", [], True),
    ("<enablePreview>true</enablePreview>", [], True),
    ("<implicit>none</implicit>", [], True),
    ("<createMissingPackageInfoClass>false</createMissingPackageInfoClass>", [], True),
    ("<compilerId>eclipse</compilerId>", [], True),
    ("<compilerVersion>1.8</compilerVersion>", [], False),
    ("<fork>false</fork><compilerVersion/><executable/>", [], False),
    ("<fork>false</fork><executable>/unused/javac</executable>", [], False),
    ("<jdkToolchain><version>17</version></jdkToolchain>", [], False),
    ("<compilerVersion/><executable/>", ["-Xplugin:Unknown"], True),
])
def test_compiler_policy_preserves_native_semantics(configuration, args, native):
    assert native_compiler_required([ET.fromstring('<configuration>'+configuration+'</configuration>')],
                                    classify_compiler_arguments(args)) is native


def test_probe_executable_selects_compiler_independently_per_scope(tmp_path):
    from jolink_runtime.launch.maven import MavenBuildSystemAdapter
    from jolink_runtime.launch.maven_module_world import compiler_environment
    from jolink_runtime.launch.toolchain import JavaToolchainCandidate

    def installed(version):
        jdk = JavaToolchainCandidate.from_home(tmp_path / f"JDK {version}", "fixture")
        jdk.java_executable.parent.mkdir(parents=True)
        jdk.java_executable.touch()
        jdk.javac_executable.touch()
        (jdk.home / "release").write_text(f'JAVA_VERSION="{version}.0.1"')
        return jdk

    build, other = installed(11), installed(17)
    scope = ET.fromstring("<project><properties><maven.compiler.release>11</maven.compiler.release></properties></project>")
    adapter = MavenBuildSystemAdapter()
    snapshot = {"compilerExecutable": build.javac_executable.name, "testCompilerExecutable": str(other.javac_executable)}
    _, selected, native = compiler_environment(adapter, scope, snapshot, build)
    assert selected is build and not native
    model, selected, native = compiler_environment(adapter, scope, snapshot, build, test=True)
    assert (selected.home, model["target_level"], native) == (other.home, 11, False)
    snapshot["compilerExecutable"] = str(tmp_path / "wrapper" / "bin" / build.javac_executable.name)
    _, _, native = compiler_environment(adapter, scope, snapshot, build)
    assert native
