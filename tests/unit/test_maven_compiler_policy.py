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
    ("<compilerVersion>1.8</compilerVersion>", [], True),
])
def test_compiler_policy_preserves_native_semantics(configuration, args, native):
    assert native_compiler_required([ET.fromstring('<configuration>'+configuration+'</configuration>')],
                                    classify_compiler_arguments(args)) is native
