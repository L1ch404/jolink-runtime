"""Compiler choices shared by application and test Build Worlds.

JDT owns source deltas and development diagnostics. Where a setting selects
javac behaviour, Maven owns compilation instead; we do not discard the setting.
"""

# Scheduling/output preferences do not affect JDT's Java compilation.
JDT_PREFERENCES = frozenset({
    "verbose", "showWarnings", "showDeprecation", "showCompilationChanges",
    "debug", "debuglevel", "optimize", "useIncrementalCompilation", "staleMillis",
    "fileExtensions", "outputFileName", "debugFileName", "compilerReuseStrategy",
    # The Probe resolves the actual compiler separately for each execution.
    "compilerVersion", "executable", "jdkToolchain",
})


def jdt_preference(name, values) -> bool:
    name = name.removeprefix("testCompile.")
    if name in JDT_PREFERENCES:
        return True
    if name == "failOnWarning":
        return bool(values) and all(v.lower() in {"true", "false"} for v in values)
    defaults = {"enablePreview": "false",
                "forceJavacCompilerUse": "false", "forceLegacyJavacApi": "false",
                "createMissingPackageInfoClass": "true", "compilerId": "javac",
                "failOnError": "true"}
    return bool(values) and name in defaults and all(v.lower() == defaults[name] for v in values)


def native_compiler_required(configurations, profile, *, level=None, java_home=None, jpms=None, release_level=None) -> bool:
    if profile.native_reason(level, java_home, jpms, release_level=release_level):
        return True
    for config in configurations:
        for node in config:
            name = node.tag.rsplit("}", 1)[-1]
            value = (node.text or "").strip()
            if name == "compilerId" and value != "javac":
                return True
            if name in {"forceJavacCompilerUse", "forceLegacyJavacApi"} and value.lower() == "true":
                return True
            if name == "enablePreview" and value.lower() == "true" and not profile.enable_preview:
                return True
            if name == "createMissingPackageInfoClass" and value.lower() == "false":
                return True
            if name == "proc" and value == "only":
                return True
            if name == "implicit" and value:
                return True
            if name == "failOnError" and value.lower() == "false":
                return True
    return False
