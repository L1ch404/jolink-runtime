"""Build-system-neutral compiler argument decisions used by JDT products."""

from __future__ import annotations

import re
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

_MEMORY_ARGUMENT = re.compile(r"-J-Xm(?P<kind>[sx])(?P<size>\d+)(?P<unit>[kKmMgG]?)")
_MAVEN_MEMORY = re.compile(r"(?P<size>\d+)(?P<unit>[kKmMgG]?)")
_DOCLINT_GROUP = r"-?(?:all|accessibility|html|missing|reference|syntax)(?:/(?:public|protected|package|private))?"
_DOCLINT = re.compile(rf"-Xdoclint(?::(?:none|{_DOCLINT_GROUP}(?:,{_DOCLINT_GROUP})*)|/package:-?[\w.$*]+(?:,-?[\w.$*]+)*)?")

# These configure diagnostics, not Java generation. Keep unknown extensions
# and source-rewriting modes out of this group; do not discard all -Xplugin.
_ERROR_PRONE_CHECK_FLAGS = frozenset(
    {
        "-XepAllErrorsAsWarnings",
        "-XepAllSuggestionsAsWarnings",
        "-XepAllDisabledChecksAsWarnings",
        "-XepDisableAllChecks",
        "-XepDisableAllWarnings",
        "-XepDisableWarningsInGeneratedCode",
        "-XepIgnoreUnknownCheckNames",
        "-XepIgnoreSuppressionAnnotations",
        "-XepCompilingTestOnlyCode",
        "-XepCompilingPubliclyVisibleCode",
        "-XepPrintTimings",
        "-XepRecordTimings",
    }
)
_ERROR_PRONE_CHECK_PREFIXES = (
    "-Xep:",
    "-XepOpt:",
    "-XepExcludedPaths:",
    "-XepIgnoreLargeCodeGenerators:",
)
_JAVAC_CHECK_POLICIES = frozenset(
    {
        "-XDcompilePolicy=simple",
        "--should-stop=ifError=FLOW",
        "-XDshould-stop.ifError=FLOW",
        "-XDaddTypeAnnotationsToSymbol=true",
    }
)
_JAVAC_CHECK_ACCESS = re.compile(
    r"-J--add-(?:exports|opens)=jdk\.compiler/com\.sun\.tools\.javac(?:\.[A-Za-z0-9_]+)*=ALL-UNNAMED"
)


def _skipped_check_arguments(arguments: Sequence[str]) -> set[int]:
    invocations = {
        index: str(raw).split()[1:]
        for index, raw in enumerate(arguments)
        if str(raw).split()[:1] == ["-Xplugin:ErrorProne"]
    }
    if not invocations:
        return set()
    own_flags = [flag for flags in invocations.values() for flag in flags]
    own_flags.extend(
        str(raw).strip() for raw in arguments if str(raw).strip().startswith("-Xep")
    )
    if not all(
        flag in _ERROR_PRONE_CHECK_FLAGS or flag.startswith(_ERROR_PRONE_CHECK_PREFIXES)
        for flag in own_flags
    ):
        return set()
    return {
        index
        for index, raw in enumerate(arguments)
        if index in invocations
        or str(raw).strip() in _JAVAC_CHECK_POLICIES
        or _JAVAC_CHECK_ACCESS.fullmatch(str(raw).strip())
        or str(raw).strip() in _ERROR_PRONE_CHECK_FLAGS
        or str(raw).strip().startswith(_ERROR_PRONE_CHECK_PREFIXES)
    }


def skipped_compiler_checks(modules, *, include_tests: bool = False) -> tuple[str, ...]:
    names = []
    for module in modules:
        names.extend(module.get("skipped_compiler_checks", ()))
        if include_tests:
            names.extend(
                module.get("test_compiler", {}).get("skipped_compiler_checks", ())
            )
    return tuple(sorted(set(names)))


def compiler_check_warnings(checks: Sequence[str]) -> tuple[str, ...]:
    if not checks:
        return ()
    warning_policy = " Warnings were not treated as errors." if {"-Werror", "failOnWarning"}.intersection(checks) else ""
    return (
        "JDT did not run compiler checks: "
        + ", ".join(checks)
        + "." + warning_policy + " Run the project's native build/CI for these checks.",
    )


@dataclass(frozen=True)
class CompilerArgumentDecision:
    argument: str
    disposition: str
    category: str


@dataclass(frozen=True)
class CompilerArgumentProfile:
    worker_min_heap_mb: int
    worker_max_heap_mb: int
    decisions: tuple[CompilerArgumentDecision, ...]
    method_parameters: bool = False
    processor_names: tuple[str, ...] = ()
    processor_options: dict[str, str | None] = field(default_factory=dict)
    module_path: tuple[str, ...] | None = None
    patch_modules: tuple[str, ...] = ()
    add_reads: tuple[str, ...] = ()
    add_exports: tuple[str, ...] = ()
    add_modules: tuple[str, ...] = ()
    enable_preview: bool = False

    @property
    def skipped_checks(self) -> tuple[str, ...]:
        categories = {item.category for item in self.decisions}
        checks = (("javac_check", "Error Prone"), ("doclint", "DocLint"),
                  ("warnings_as_errors", "-Werror"), ("fail_on_warning", "failOnWarning"))
        return tuple(label for category, label in checks if category in categories)

    def native_reason(self, level=None, java_home=None, jpms=None, *, release_level=None) -> str | None:
        if self.unresolved_arguments:
            return "UNMAPPED_COMPILER_ARGUMENT"
        if self.enable_preview:
            from .jdt_compile_session import SUPPORTED_JAVA_LEVELS
            if level != max(SUPPORTED_JAVA_LEVELS):
                return "JAVAC_PREVIEW_LEVEL"
        if self.add_modules:
            jpms = jpms or {}
            effective = release_level if release_level is not None else level
            if (not effective or effective < 9 or not java_home or self.patch_modules
                    or jpms.get("moduleName") or jpms.get("patchModule")):
                return "JAVAC_MODULE_RESOLUTION"
            # A JDT limit-modules entry silently discards nonexistent names.
            # Only translate known system roots, never aggregators or module-path artifacts.
            if release_level is not None:
                from .jdt_compile_session import ct_sym_modules
                modules = ct_sym_modules(Path(java_home), int(release_level))
                if modules is not None:
                    if not set(self.add_modules).issubset(modules):
                        return "JAVAC_MODULE_RESOLUTION"
                    return None
            try:
                release = (Path(java_home) / "release").read_text(encoding="utf-8")
            except OSError:
                return "JAVAC_MODULE_RESOLUTION"
            modules = re.search(r'^MODULES="([^"]+)"', release, re.MULTILINE)
            if not modules or not set(self.add_modules).issubset(modules[1].split()):
                return "JAVAC_MODULE_RESOLUTION"
        return None

    @property
    def arguments_without_checks(self) -> tuple[str, ...]:
        return tuple(
            item.argument
            for item in self.decisions
            if item.disposition != "SKIPPED_FOR_JDT"
        )

    @property
    def unresolved_arguments(self) -> tuple[str, ...]:
        return tuple(
            item.argument for item in self.decisions if item.disposition == "UNRESOLVED"
        )


def _memory_mb(size: int, unit: str) -> int:
    normalized = unit.casefold()
    if normalized == "k":
        return max(1, (size + 1023) // 1024)
    if normalized == "m":
        return max(1, size)
    if normalized == "g":
        return max(1, size * 1024)
    return max(1, (size + 1024 * 1024 - 1) // (1024 * 1024))


def parse_maven_memory_megabytes(value: str) -> int | None:
    match = _MAVEN_MEMORY.fullmatch(str(value).strip())
    if match is None:
        return None
    size = int(match.group("size"))
    unit = match.group("unit").casefold()
    if not unit or unit == "m":
        return max(1, size)
    if unit == "k":
        return max(1, (size + 1023) // 1024)
    return max(1, size * 1024)


def classify_compiler_arguments(
    arguments: Sequence[str],
    *,
    default_min_heap_mb: int = 64,
    default_max_heap_mb: int = 2048,
    fail_on_warning: bool = False,
) -> CompilerArgumentProfile:
    min_heap = int(default_min_heap_mb)
    max_heap = int(default_max_heap_mb)
    decisions: list[CompilerArgumentDecision] = []
    if fail_on_warning:
        decisions.append(CompilerArgumentDecision("failOnWarning", "SKIPPED_FOR_JDT", "fail_on_warning"))
    method_parameters = False
    processor_names: tuple[str, ...] = ()
    processor_options: dict[str, str | None] = {}
    module_path = None
    patches, reads, exports = [], [], []
    modules = []
    preview = False
    skipped = _skipped_check_arguments(arguments)
    has_plugin = any(i not in skipped and str(item).strip().startswith("-Xplugin:")
                     for i, item in enumerate(arguments))
    index = 0
    while index < len(arguments):
        raw = arguments[index]
        argument = str(raw).strip()
        flag, equals, inline = argument.partition("=")
        if flag in {"--module-path", "-p", "--patch-module", "--add-reads", "--add-exports", "--add-modules"}:
            consumed = 1 if equals else 2
            if equals or index + 1 < len(arguments):
                value = inline if equals else str(arguments[index + 1])
                if flag in {"--module-path", "-p"}:
                    module_path = tuple(p for p in value.split(os.pathsep) if p)
                elif flag == "--patch-module": patches.append(value)
                elif flag == "--add-reads": reads.append(value)
                elif flag == "--add-exports": exports.append(value)
                elif flag == "--add-modules": modules.extend(value.split(","))
                decisions.extend(CompilerArgumentDecision(str(a), "MAPPED_TO_JDT", "java_module_configuration")
                                 for a in arguments[index:index+consumed])
                index += consumed
                continue
        if argument == "--enable-preview":
            preview = True
            decisions.append(CompilerArgumentDecision(argument, "MAPPED_TO_JDT", "preview"))
            index += 1
            continue
        if argument == "-Werror":
            decisions.append(CompilerArgumentDecision(argument, "SKIPPED_FOR_JDT", "warnings_as_errors"))
            index += 1
            continue
        if _DOCLINT.fullmatch(argument):
            disabled = argument == "-Xdoclint:none"
            decisions.append(CompilerArgumentDecision(
                argument, "REDUNDANT_FOR_JDT" if disabled else "SKIPPED_FOR_JDT",
                "optional_diagnostics_disabled" if disabled else "doclint",
            ))
            index += 1
            continue
        if index in skipped:
            decisions.append(
                CompilerArgumentDecision(argument, "SKIPPED_FOR_JDT", "javac_check")
            )
            index += 1
            continue
        # These options change javac's scheduling / use of ct.sym. A normal
        # JavaBuilder compile can try its configured platform directly; keep
        # the original arguments for a cold native retry. Do not generalize
        # this to arbitrary -XD options or extensions that depend on ordering.
        if not has_plugin and argument in {
            "-XDcompilePolicy=simple", "-XDcompilePolicy=byfile", "-XDcompilePolicy=bytodo",
            "-XDignore.symbol.file",
        }:
            category = "platform_symbols" if argument == "-XDignore.symbol.file" else "compile_order"
            decisions.append(CompilerArgumentDecision(argument, "JDT_FIRST", category))
            index += 1
            continue
        if argument.startswith("-A") and len(argument) > 2:
            key, equals, value = str(raw).lstrip()[2:].partition("=")
            processor_options[key] = value if equals else None
            decisions.append(
                CompilerArgumentDecision(argument, "MAPPED_TO_JDT", "processor_option")
            )
            index += 1
            continue
        if argument == "-processor" and index + 1 < len(arguments):
            processor_names = tuple(str(arguments[index + 1]).split(","))
            decisions.extend(
                CompilerArgumentDecision(
                    str(value), "MAPPED_TO_JDT", "processor_selection"
                )
                for value in arguments[index : index + 2]
            )
            index += 2
            continue
        if (argument in {"-Xmaxwarns", "-Xmaxerrs"} and index + 1 < len(arguments)
                and re.fullmatch(r"[0-9]{1,10}", str(arguments[index + 1]))
                and int(arguments[index + 1]) <= 2**31 - 1):
            # These limit javac's presentation, not whether compilation succeeds.
            decisions.extend(CompilerArgumentDecision(str(value), "REDUNDANT_FOR_JDT", "diagnostic_limit")
                             for value in arguments[index:index + 2])
            index += 2
            continue
        if argument in {"-Xlint", "-nowarn", "-deprecation", "-verbose", "-Xdiags:compact", "-Xdiags:verbose"} or argument.startswith(
            "-Xlint:"
        ):
            decisions.append(
                CompilerArgumentDecision(
                    argument=argument,
                    disposition="REDUNDANT_FOR_JDT",
                    category="optional_diagnostics_disabled",
                )
            )
            index += 1
            continue
        if argument == "-g" or argument.startswith("-g:"):
            decisions.append(CompilerArgumentDecision(
                argument, "REDUNDANT_FOR_JDT", "debug_information_always_generated",
            ))
            index += 1
            continue
        if argument in {"-proc:none", "-proc:full"}:
            decisions.append(
                CompilerArgumentDecision(
                    argument=argument,
                    disposition="MAPPED_TO_JDT",
                    category="annotation_processing_disabled",
                )
            )
            index += 1
            continue
        if argument == "-Xpkginfo:always":
            decisions.append(
                CompilerArgumentDecision(
                    argument, "REDUNDANT_FOR_JDT", "package_info_always_generated"
                )
            )
            index += 1
            continue
        if (
            argument == "-sourcepath"
            and index + 1 < len(arguments)
            and str(arguments[index + 1]).strip().casefold()
            in {"doesnotexist", "does-not-exist"}
        ):
            value = str(arguments[index + 1]).strip()
            decisions.extend(
                (
                    CompilerArgumentDecision(
                        argument=argument,
                        disposition="REDUNDANT_FOR_JDT",
                        category="implicit_source_discovery_disabled",
                    ),
                    CompilerArgumentDecision(
                        argument=value,
                        disposition="REDUNDANT_FOR_JDT",
                        category="implicit_source_discovery_disabled",
                    ),
                )
            )
            index += 2
            continue
        if argument == "-parameters":
            method_parameters = True
            decisions.append(
                CompilerArgumentDecision(
                    argument=argument,
                    disposition="MAPPED_TO_JDT",
                    category="method_parameters",
                )
            )
            index += 1
            continue
        memory = _MEMORY_ARGUMENT.fullmatch(argument)
        if memory is None:
            decisions.append(
                CompilerArgumentDecision(
                    argument=argument,
                    disposition="UNRESOLVED",
                    category="compiler_extension",
                )
            )
            index += 1
            continue
        size_mb = _memory_mb(
            int(memory.group("size")),
            memory.group("unit"),
        )
        if memory.group("kind") == "s":
            min_heap = max(min_heap, min(8192, size_mb))
        else:
            max_heap = max(max_heap, min(8192, size_mb))
        decisions.append(
            CompilerArgumentDecision(
                argument=argument,
                disposition="MAPPED_TO_WORKER_JVM",
                category="compiler_process_memory",
            )
        )
        index += 1
    if len(patches) > 1:
        decisions = [CompilerArgumentDecision(item.argument, "UNRESOLVED", "unmapped_module_patch")
                     if item.argument == "--patch-module" or item.argument.startswith("--patch-module=") or item.argument in patches
                     else item for item in decisions]
    return CompilerArgumentProfile(
        worker_min_heap_mb=min_heap,
        worker_max_heap_mb=max_heap,
        decisions=tuple(decisions),
        method_parameters=method_parameters,
        processor_names=processor_names,
        processor_options=processor_options,
        module_path=module_path, patch_modules=tuple(patches),
        add_reads=tuple(reads), add_exports=tuple(exports),
        add_modules=tuple(dict.fromkeys(modules)), enable_preview=preview,
    )


__all__ = [
    "CompilerArgumentDecision",
    "CompilerArgumentProfile",
    "classify_compiler_arguments",
    "parse_maven_memory_megabytes",
]
