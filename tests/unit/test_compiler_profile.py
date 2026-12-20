import pytest

from jolink_runtime.launch.compiler_profile import (
    classify_compiler_arguments,
    parse_maven_memory_megabytes,
)


@pytest.mark.parametrize("flag", ["-XDcompilePolicy=simple", "-XDcompilePolicy=byfile",
                                  "-XDcompilePolicy=bytodo", "-XDignore.symbol.file"])
def test_javac_preferences_allow_an_initial_jdt_build_without_losing_native_arguments(flag):
    profile = classify_compiler_arguments([flag, "-parameters"])
    assert profile.native_reason() is None and profile.method_parameters
    assert profile.arguments_without_checks == (flag, "-parameters")
    assert not profile.skipped_checks


@pytest.mark.parametrize("flag", ["-XDcompilePolicy=custom", "-XDignore.symbol.file.typo",
                                  "-XDstringConcat=inline", "-XDunknown", "-Xplugin:Custom"])
def test_unsupported_compiler_extensions_still_need_the_native_build(flag):
    assert classify_compiler_arguments([flag]).native_reason() == "UNMAPPED_COMPILER_ARGUMENT"


def test_only_known_diagnostic_plugins_leave_jdt_preferences_available():
    profile = classify_compiler_arguments(["-XDignore.symbol.file", "-Xplugin:ErrorProne"])
    assert profile.skipped_checks == ("Error Prone",)
    assert profile.native_reason() is None
    assert classify_compiler_arguments(["-XDignore.symbol.file", "-Xplugin:Weave"]).native_reason()


def test_compiler_process_memory_is_mapped_without_hiding_unknowns() -> None:
    profile = classify_compiler_arguments(["-J-Xms512m", "-J-Xmx3g", "-Xplugin:Custom"])

    assert profile.worker_min_heap_mb == 512
    assert profile.worker_max_heap_mb == 3072
    assert profile.unresolved_arguments == ("-Xplugin:Custom",)
    assert [item.disposition for item in profile.decisions] == [
        "MAPPED_TO_WORKER_JVM",
        "MAPPED_TO_WORKER_JVM",
        "UNRESOLVED",
    ]


def test_bare_jvm_memory_value_is_interpreted_as_bytes() -> None:
    profile = classify_compiler_arguments(["-J-Xmx2147483648"])
    assert profile.worker_max_heap_mb == 2048


def test_method_parameters_is_mapped_to_jdt() -> None:
    profile = classify_compiler_arguments(["-proc:none", "-parameters", "-parameters"])
    assert profile.method_parameters is True
    assert profile.unresolved_arguments == ()
    assert {item.disposition for item in profile.decisions} == {"MAPPED_TO_JDT"}


def test_nonexistent_sourcepath_sentinel_is_redundant_for_jdt() -> None:
    profile = classify_compiler_arguments(
        ["-sourcepath", "doesnotexist", "-parameters"]
    )

    assert profile.unresolved_arguments == ()
    assert profile.method_parameters is True
    assert [item.disposition for item in profile.decisions] == [
        "REDUNDANT_FOR_JDT",
        "REDUNDANT_FOR_JDT",
        "MAPPED_TO_JDT",
    ]


def test_real_sourcepath_remains_a_compatibility_boundary() -> None:
    profile = classify_compiler_arguments(["-sourcepath", "generated/java"])

    assert profile.unresolved_arguments == (
        "-sourcepath",
        "generated/java",
    )


def test_maven_structured_memory_values_are_megabytes_by_default() -> None:
    assert parse_maven_memory_megabytes("1024") == 1024
    assert parse_maven_memory_megabytes("2g") == 2048
    assert parse_maven_memory_megabytes("2048k") == 2
    assert parse_maven_memory_megabytes("invalid") is None


def test_optional_javac_diagnostics_follow_worker_errors_only_policy():
    profile = classify_compiler_arguments(
        ["-Xlint:all,-options,-path", "-nowarn", "-Xplugin:Unknown"]
    )
    assert profile.unresolved_arguments == ("-Xplugin:Unknown",)
    assert profile.decisions[0].category == "optional_diagnostics_disabled"


def test_diagnostic_limits_consume_only_their_numeric_value():
    profile = classify_compiler_arguments([
        "-parameters", "-Xmaxwarns", "5", "-Aname=two words", "-Xmaxerrs", "0", "-Werror",
    ])
    assert profile.method_parameters and profile.processor_options == {"name": "two words"}
    assert profile.unresolved_arguments == ()
    assert profile.native_reason() is None
    assert profile.skipped_checks == ("-Werror",)
    assert "-Werror" not in profile.arguments_without_checks
    for value in ("-Xplugin:Other", "invalid", "2147483648"):
        assert classify_compiler_arguments(["-Xmaxwarns", value]).unresolved_arguments == ("-Xmaxwarns", value)
    assert classify_compiler_arguments(["-Xmaxerrs"]).unresolved_arguments == ("-Xmaxerrs",)


@pytest.mark.parametrize("group", ["-Xdoclint", "-Xdoclint:all,-html/package", "-Xdoclint:-missing",
                                   "-Xdoclint/package:com.example.*,-com.example.internal"])
def test_doclint_is_visible_without_swallowing_other_checks(group):
    profile = classify_compiler_arguments([group, "-Xplugin:ErrorProne", "-parameters", "-Xdoclint:typo"])
    assert set(profile.skipped_checks) == {"DocLint", "Error Prone"}
    assert profile.method_parameters and profile.unresolved_arguments == ("-Xdoclint:typo",)
    assert profile.arguments_without_checks == ("-parameters", "-Xdoclint:typo")
    assert not classify_compiler_arguments(["-Xdoclint:none"]).skipped_checks
    checks = classify_compiler_arguments([group, "-Werror", "-Werror", "-Xplugin:ErrorProne"], fail_on_warning=True)
    assert checks.native_reason() is None
    assert checks.skipped_checks == ("Error Prone", "DocLint", "-Werror", "failOnWarning")
    assert not checks.arguments_without_checks


def test_system_module_roots_are_additive_and_target_specific(tmp_path):
    profile = classify_compiler_arguments(["--add-modules=java.sql,jdk.incubator.vector", "--add-modules",
                                          "java.sql,java.compiler", "-parameters"])
    assert profile.method_parameters
    assert profile.add_modules == ("java.sql", "jdk.incubator.vector", "java.compiler")
    assert profile.native_reason(17, tmp_path)
    (tmp_path / "release").write_text('MODULES="java.base java.sql jdk.incubator.vector java.compiler"\n')
    assert profile.native_reason(17, tmp_path) is None
    assert profile.native_reason(8, tmp_path)
    assert profile.native_reason(17, tmp_path, {"moduleName": "example"})
    for arg in ("ALL-MODULE-PATH", "ALL-SYSTEM", "missing", "", "java.sql,"):
        assert classify_compiler_arguments(["--add-modules", arg]).native_reason(17, tmp_path)
    assert classify_compiler_arguments(["--add-modules"]).unresolved_arguments


def test_preview_uses_the_pinned_ecj_level_only():
    profile = classify_compiler_arguments(["--enable-preview"])
    assert profile.enable_preview
    assert profile.native_reason(26) is None
    assert profile.native_reason(25) == "JAVAC_PREVIEW_LEVEL"
    assert classify_compiler_arguments(["--enable-preview=false"]).unresolved_arguments


def test_application_and_test_jvm_options_keep_scope_and_user_arguments():
    from jolink_runtime.launch.jpms_runtime import compiler_vm_arguments

    modules = [{"add_modules": ["java.sql", "jdk.incubator.vector"],
                "test_compiler": {"add_modules": ["jdk.httpserver"], "enable_preview": True}}]
    user = ("-ea", "--add-modules", "java.sql")
    app = compiler_vm_arguments(user, modules)
    assert app == (*user, "--add-modules=jdk.incubator.vector")
    tests = compiler_vm_arguments(app, modules, tests=True)
    assert tests == (*app, "--enable-preview", "--add-modules=jdk.httpserver")
    assert compiler_vm_arguments(tests, modules, tests=True) == tests


def test_vm_roots_are_scoped_to_the_entry_module(tmp_path):
    from jolink_runtime.launch.jpms_runtime import compiler_vm_arguments

    selected = tmp_path / "app"
    modules = [
        {"module_root": str(tmp_path / "lib"), "add_modules": ["compile.only"], "enable_preview": True},
        {"module_root": str(selected), "source_set": "extra", "add_modules": ["extra.only"]},
        {"module_root": str(selected), "add_modules": ["java.sql"],
         "test_compiler": {"add_modules": ["java.net.http"]}},
    ]
    user = ("--add-modules=explicit",)
    assert compiler_vm_arguments(user, modules, target=selected) == (
        *user, "--enable-preview", "--add-modules=java.sql")
    assert compiler_vm_arguments(user, modules, target=selected, tests=True) == (
        *user, "--enable-preview", "--add-modules=java.sql,java.net.http")


def test_debug_arguments_follow_development_policy_without_changing_parameters():
    arguments = ["-g", "-g:none", "-g:lines,vars,source", "-deprecation", "-nowarn"]
    profile = classify_compiler_arguments([*arguments, "-Xplugin:Unknown"])
    assert profile.unresolved_arguments == ("-Xplugin:Unknown",)
    assert profile.method_parameters is False
    assert [item.category for item in profile.decisions[:3]] == [
        "debug_information_always_generated"
    ] * 3
    assert all(item.disposition == "REDUNDANT_FOR_JDT" for item in profile.decisions[:-1])
    assert classify_compiler_arguments(["-g:none", "-parameters"]).method_parameters is True


def test_processor_names_and_options_are_mapped_without_losing_values():
    profile = classify_compiler_arguments(
        [
            "-processor",
            "example.Second,example.First",
            "-Avalue=first",
            "-Avalue=last",
            "-Aflag",
            "-Aempty=",
            "-Alabel= 中文 = value with spaces ",
            "-Xplugin:Unknown",
        ]
    )
    assert profile.processor_names == ("example.Second", "example.First")
    assert profile.processor_options == {
        "value": "last",
        "flag": None,
        "empty": "",
        "label": " 中文 = value with spaces ",
    }
    assert profile.unresolved_arguments == ("-Xplugin:Unknown",)


def test_package_info_always_is_native_jdt_behavior_not_all_javac_options():
    profile = classify_compiler_arguments(
        ["-Xpkginfo:always", "-Xpkginfo:nonempty", "-Xplugin:ErrorProne"]
    )
    assert profile.decisions[0].category == "package_info_always_generated"
    assert profile.unresolved_arguments == ("-Xpkginfo:nonempty",)
    assert profile.skipped_checks == ("Error Prone",)


@pytest.mark.parametrize(
    "plugin",
    [
        "-Xplugin:ErrorProne",
        "-Xplugin:ErrorProne -XepDisableAllChecks -Xep:DeadException:ERROR",
        "-Xplugin:ErrorProne\n-XepDisableWarningsInGeneratedCode -XepCompilingTestOnlyCode",
        r"-Xplugin:ErrorProne -XepExcludedPaths:C:\work\generated\.* -XepOpt:Checker:Value=data",
    ],
)
def test_skip_javac_checks_keeps_parameters_processor_selection_and_values(plugin):
    args = [
        "-XDcompilePolicy=simple",
        "--should-stop=ifError=FLOW",
        plugin,
        "-J--add-exports=jdk.compiler/com.sun.tools.javac.api=ALL-UNNAMED",
        "-parameters",
        "-processor",
        "example.Factory",
        "-Amessage= spaces 中文 = preserved ",
    ]
    profile = classify_compiler_arguments(args)
    assert profile.unresolved_arguments == ()
    assert profile.skipped_checks == ("Error Prone",)
    assert profile.method_parameters
    assert profile.processor_names == ("example.Factory",)
    assert profile.processor_options == {"message": " spaces 中文 = preserved "}
    assert profile.arguments_without_checks[:3] == (
        "-parameters",
        "-processor",
        "example.Factory",
    )


@pytest.mark.parametrize(
    "invocation",
    [
        "-Xplugin:ErrorProne -XepPatchChecks:DeadException -XepPatchLocation:IN_PLACE",
        "-Xplugin:ErrorProne @checks.cfg",
        "-Xplugin:ErrorProne -XepFutureUnknownMode",
        "-Xplugin:OtherCompilerExtension",
        "-Xplugin:ErrorProneCustom",
    ],
)
def test_unknown_extensions_and_rewriting_are_not_treated_as_skipped_checks(invocation):
    profile = classify_compiler_arguments([invocation, "-XDcompilePolicy=simple"])
    assert profile.skipped_checks == ()
    assert profile.unresolved_arguments == (invocation, "-XDcompilePolicy=simple")


def test_separate_error_prone_options_and_unrelated_jvm_exports():
    unrelated = "-J--add-opens=java.base/java.lang=ALL-UNNAMED"
    profile = classify_compiler_arguments(
        ["-Xplugin:ErrorProne", "-XepCompilingTestOnlyCode", unrelated]
    )
    assert profile.skipped_checks == ("Error Prone",)
    assert profile.unresolved_arguments == (unrelated,)
    assert classify_compiler_arguments(["-Xep:DeadException:OFF"]).unresolved_arguments
    patched = classify_compiler_arguments(
        ["-Xplugin:ErrorProne", "-XepPatchLocation:IN_PLACE"]
    )
    assert patched.skipped_checks == ()
    assert len(patched.unresolved_arguments) == 2


def test_check_metadata_does_not_change_main_or_test_compilation_identity():
    from jolink_runtime.launch.jdt_modules import compilation_modules

    before = ({"source_level": 8, "test_compiler": {"source_level": 11}},)
    after = (
        {
            **before[0],
            "skipped_compiler_checks": ["Error Prone"],
            "skipped_build_steps": ["example:plugin:check@quality"],
            "test_compiler": {
                "source_level": 11,
                "skipped_compiler_checks": ["Error Prone"],
            },
        },
    )
    assert compilation_modules(before) == compilation_modules(after)
    after[0]["test_compiler"]["source_level"] = 17
    assert compilation_modules(before) != compilation_modules(after)
