"""Select runtime configurations independently of the persistent compiler world."""

import re
import os
import shlex
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path

from .fast_test import FastTestError
from .source_selection import ant_pattern
from .test_output import TestOutputLog
from .toolchain import java_executable_path
from .jpms_runtime import MergedTestModule, compiler_vm_arguments, module_runtime, module_vm_arguments

# Maven owns batch scheduling/reporting; explicit development runs use one disposable Runner.
_SCHEDULING = {
    "parallel",
    "threadCount",
    "threadCountClasses",
    "threadCountMethods",
    "threadCountSuites",
    "perCoreThreadCount",
    "useUnlimitedThreads",
    "parallelOptimized",
    "forkCount",
    "forkMode",
    "reuseForks",
    "rerunFailingTestsCount",
    "skipAfterFailureCount",
    "testFailureIgnore",
    "parallelTestsTimeoutInSeconds",
    "parallelTestsTimeoutForcedInSeconds",
    "forkedProcessTimeoutInSeconds",
    "forkedProcessExitTimeoutInSeconds",
    "runOrder",
    "runOrderRandomSeed",
    "shutdown",
    "enableProcessChecker",
}
_REPORTING = {
    "summaryFile",
    "disableXmlReport",
    "printSummary",
    "redirectTestOutputToFile",
    "reportFormat",
    "reportsDirectory",
    "trimStackTrace",
    "useFile",
    "reportNameSuffix",
    "encoding",
    "consoleOutputReporter",
    "statelessTestsetReporter",
    "statelessTestsetInfoReporter",
    "enableOutErrElements",
    "enablePropertiesElement",
}
_MODELED = {
    "includes",
    "excludes",
    "includesFile",
    "excludesFile",
    "skip",
    "skipTests",
    "skipITs",
    "test",
    "it.test",
    "failIfNoTests",
    "failIfNoSpecifiedTests",
    "workingDirectory",
    "jvm",
    "enableAssertions",
    "environmentVariables",
    "excludedEnvironmentVariables",
    "argLine",
    "systemProperties",
    "systemPropertyVariables",
    "systemPropertiesFile",
    "additionalClasspathElements",
    "groups",
    "excludedGroups",
    "includeJUnit5Engines",
    "excludeJUnit5Engines",
    "properties",
    "useSystemClassLoader",
    "useModulePath",
    "childDelegation",
}

_DEVELOPMENT_DEFAULTS = {
    "parallel": {"none", "false"},
    "threadCount": {"1"},
    "forkCount": {"1"},
    "forkMode": {"once"},
    "reuseForks": {"true"},
    "rerunFailingTestsCount": {"0"},
    "skipAfterFailureCount": {"0"},
    "testFailureIgnore": {"false"},
}


def _text(config, name, default=""):
    return (config.findtext(name) or default).strip()


def split_jvm_arguments(value):
    # Maven's quoted command line is not a shell program. In particular, do not
    # consume Windows path backslashes as POSIX escape characters.
    parser = shlex.shlex(value, posix=True)
    parser.whitespace_split = True
    parser.commenters = ""
    parser.escape = ""
    return tuple(parser)


_MOCKITO_PREMAIN = "org.mockito.internal.PremainAttach"
_BYTE_BUDDY_PREMAIN = "net.bytebuddy.agent.Installer"


def _agent_manifest(path: Path) -> dict[str, str]:
    try:
        with zipfile.ZipFile(path) as jar:
            text = jar.read("META-INF/MANIFEST.MF").decode("utf-8").replace("\r\n", "\n")
            main = text.partition("\n\n")[0].replace("\n ", "")
            headers = {}
            for line in main.splitlines():
                name, _, value = line.partition(":")
                headers[name.lower()] = value.strip()
            if premain := headers.get("premain-class"):
                jar.getinfo(premain.replace(".", "/") + ".class")
            return headers
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return {}


def _mockito_agent(classpath, arguments, environment, directory) -> Path | None:
    """Use the project's own inline mock maker without a dynamic attach per test JVM."""
    core = next((p for p in classpath if p.name.startswith("mockito-core-") and p.suffix == ".jar"), None)
    if not core:
        return None
    configured = list(arguments)
    for key in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"):
        value = environment.get(key, os.environ.get(key))
        if value and "-javaagent:" in value:
            configured.extend(split_jvm_arguments(value))
    for arg in configured:
        if arg.startswith("-javaagent:"):
            path = Path(directory) / arg.removeprefix("-javaagent:").partition("=")[0]
            if _agent_manifest(path).get("premain-class") in {_MOCKITO_PREMAIN, _BYTE_BUDDY_PREMAIN}:
                return None

    manifest = _agent_manifest(core)
    if manifest.get("premain-class") == _MOCKITO_PREMAIN:
        return core
    # Early Mockito 5 already defaults to inline mocking but has no premain.
    if manifest.get("bundle-version", "").startswith("5.") and "premain-class" not in manifest:
        return next((p for p in classpath if p.name.startswith("byte-buddy-agent-") and p.suffix == ".jar"
                     and _agent_manifest(p).get("premain-class") == _BYTE_BUDDY_PREMAIN), None)
    return None


def _system_properties(config, field):
    values = {}
    for node in config.findall(field + "/*"):
        if node.tag == "property" and node.find("name") is not None:
            values[node.findtext("name")] = node.findtext("value", "")
        else:
            values[node.tag] = node.text or ""
    return values


def _patterns(config, name):
    values = [(node.text or "").strip() for node in config.findall(f"{name}/*")]
    return [
        part.strip()
        for value in values
        for part in ([value] if value.startswith("%regex[") else value.split(","))
        if part.strip()
    ]


def _matches(pattern, selector):
    class_name, _, method = selector.partition("#")
    path = class_name.replace(".", "/") + ".class"
    if pattern.startswith("%regex[") and pattern.endswith("]"):
        try:
            return re.fullmatch(pattern[7:-1], path) is not None
        except re.error as error:
            raise FastTestError(
                "TEST_SELECTION_PATTERN_UNSUPPORTED",
                "The test execution regex cannot be evaluated by the runtime selector.",
            ) from error
    name, _, method_pattern = pattern.partition("#")
    name = name.removesuffix(".java").removesuffix(".class")
    if "/" not in name:
        name = name.replace(".", "/")
    name = name if name.startswith("**/") else "**/" + name
    return bool(ant_pattern(name + ".class").fullmatch(path)) and (
        not method_pattern
        or bool(
            method
            and any(ant_pattern(p).fullmatch(method) for p in method_pattern.split("+"))
        )
    )


def _handles(execution, config, selector):
    if "configurationPrivate" not in execution:
        return False
    includes = _patterns(config, "includes")
    excludes = _patterns(config, "excludes") + [
        p[1:] for p in includes if p.startswith("!")
    ]
    includes = [p for p in includes if not p.startswith("!")]
    return (not includes or any(_matches(p, selector) for p in includes)) and not any(
        _matches(p, selector) for p in excludes
    )


def execution_groups(executions, selectors):
    """Patterns choose the environment, not whether an explicitly requested test may run."""
    if not executions:
        return [(None, tuple(selectors))]
    parsed = [
        (
            execution,
            ET.fromstring(execution.get("configurationPrivate", "<configuration/>")),
        )
        for execution in executions
    ]
    groups = OrderedDict()
    for selector in selectors:
        selected = next(
            (
                execution
                for execution, config in parsed
                if _handles(execution, config, selector)
            ),
            executions[0],
        )
        groups.setdefault(selected["id"], (selected, []))[1].append(selector)
    return [(execution, tuple(tests)) for execution, tests in groups.values()]


def runtime_options(execution, project):
    if execution is None:
        return {}, []
    if execution.get("configurationError"):
        raise FastTestError(
            "TEST_EXECUTION_CONFIGURATION_INVALID",
            "Maven could not resolve the selected test execution.",
            context={
                "test_execution_id": execution["id"],
                "error_type": execution["configurationError"],
            },
        )
    config = ET.fromstring(execution["configurationPrivate"])
    configured = {node.tag for node in config if (node.text or "").strip() or len(node)}
    unsupported = configured - _MODELED - _SCHEDULING - _REPORTING
    if "excludedTestClasspath" in execution:
        unsupported.difference_update({"classpathDependencyExcludes", "classpathDependencyScopeExclude"})
    provider_entries = tuple(Path(p) for p in execution.get("providerRuntimeClasspath", ()))
    if execution.get("pluginDependencies") and "providerRuntimeClasspath" not in execution:
        unsupported.add("pluginDependencies")
    if _text(config, "childDelegation", "false").lower() == "true":
        unsupported.add("childDelegation")
    provider_properties = _system_properties(config, "properties")
    unsupported.update("properties." + str(key) for key in provider_properties
                       if key not in {"configurationParameters", "listener", "usedefaultlisteners"})
    if unsupported:
        raise FastTestError(
            "TEST_EXECUTION_CONFIGURATION_UNSUPPORTED",
            "The selected test execution has unmapped runtime settings.",
            context={
                "test_execution_id": execution["id"],
                "unsupported_configuration_names": sorted(unsupported),
            },
        )
    directory = execution.get("workingDirectory")
    if directory is None:
        raise FastTestError(
            "TEST_WORKING_DIRECTORY_UNAVAILABLE",
            "Maven could not resolve the selected test working directory.",
        )
    # Keep JVM token order: later -D / -ea/-da entries have their native override semantics.
    args = ["-ea" if execution.get("enableAssertions", True) else "-da"]
    args.extend(split_jvm_arguments(_text(config, "argLine")))
    system = _system_properties(config, "systemProperties")
    system.update(execution.get("fileSystemPropertiesPrivate", {}))
    system.update(_system_properties(config, "systemPropertyVariables"))
    args.extend("-D" + key + "=" + value for key, value in system.items())
    framework = {}
    for source, target in (
        ("groups", "groups"),
        ("excludedGroups", "excluded_groups"),
        ("includeJUnit5Engines", "include_engines"),
        ("excludeJUnit5Engines", "exclude_engines"),
    ):
        node = config.find(source)
        if node is not None:
            framework[target] = (
                ",".join(child.text or "" for child in node)
                if len(node)
                else node.text or ""
            )
    value = provider_properties.get("configurationParameters")
    if value:
        framework["configuration_parameters"] = value
    if provider_properties.get("listener"):
        # Surefire and Failsafe use the same key for JUnit 4 and TestNG.
        # Only the Runner has the selected classes and their actual framework.
        framework["listeners"] = provider_properties["listener"]
    if "usedefaultlisteners" in provider_properties:
        framework["use_default_listeners"] = provider_properties["usedefaultlisteners"].strip()
    order = _text(config, "runOrder")
    adjustments = sorted(
        name
        for name in configured & _SCHEDULING
        if _text(config, name)
        and _text(config, name).lower() not in _DEVELOPMENT_DEFAULTS.get(name, set())
        and not (
            name == "runOrder" and order in {"alphabetical", "reversealphabetical"}
        )
    )
    elements = config.find("additionalClasspathElements")
    paths = ([node.text or "" for node in elements] if elements is not None and len(elements)
             else (elements.text or "").split(",") if elements is not None else [])
    additional = tuple((project.module_root / value.strip()).resolve() for value in paths if value.strip())
    java = _text(config, "jvm")
    return {
        "java_executable": (project.module_root / java).resolve()
        if java
        else project.test_java_executable,
        "working_directory": Path(directory),
        "environment": {
            **project.runner_environment,
            **execution.get("environmentOverridesPrivate", {}),
        },
        "jvm_arguments": tuple(args),
        "run_order": order if order in {"alphabetical", "reversealphabetical"} else "",
        **({"framework": execution["providerFramework"]} if execution.get("providerFramework") else {}),
        "framework_options": framework,
        "additional_classpath": (*additional, *provider_entries),
    }, adjustments


def run_test_executions(runner, project, attempt, directory):
    groups = execution_groups(getattr(project, "test_executions", ()), attempt.tests)
    deadline = time.monotonic() + attempt.timeout_seconds
    results, notices, ids = [], set(), []
    for index, (execution, selectors) in enumerate(groups):
        attempt.require_not_cancelled()
        options, changes = runtime_options(execution, project)
        # Per-run choice, not compiler state: applies equally to Maven and Gradle
        # without replacing the cached project's native test JVM configuration.
        if getattr(attempt, "java_home", ""):
            options["java_executable"] = java_executable_path(attempt.java_home)
        notices.update(changes)
        if execution:
            ids.append(execution["id"])
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FastTestError(
                "TEST_TIMEOUT",
                "The test execution groups exceeded their shared execution timeout.",
            )
        extra = options.pop("additional_classpath", ())
        group_directory = directory if len(groups) == 1 else directory / str(index)
        output_log = TestOutputLog(group_directory / "test.log", (execution or {}).get("id", ""))
        attempt.output_logs += (output_log,)
        dependencies = project.runtime_classpath
        if excluded := (execution or {}).get("excludedTestClasspath"):
            # Resolve reactor outputs to this compiler's private classes and resources.
            paths = tuple(map(Path, excluded))
            mapped = getattr(project.compiler, "runtime_classpath", None)
            removed = set(mapped(paths) if mapped else paths)
            dependencies = tuple(p for p in dependencies if p not in removed)
        classpath = (project.compiler.test_output_directory, project.compiler.output_directory, *dependencies)
        upstream = getattr(project, "prepared_test_outputs", ())
        post_outputs = {Path(item[key + "Source"]): Path(item[key])
                        for item in upstream for key in ("testClasses", "testJar") if key in item}
        post_outputs.update(getattr(getattr(project, "test_post", None), "test_outputs", {}))
        arguments = options.get("jvm_arguments", project.runner_jvm_arguments)
        arguments = compiler_vm_arguments(arguments, getattr(project.compiler, "modules", ()), tests=True,
                                          target=project.module_root)
        agent = _mockito_agent((*classpath, *extra), arguments, options.get("environment", project.runner_environment),
                               options.get("working_directory", project.test_working_directory))
        automatic = (execution or {}).get("useModulePath", getattr(project, "test_use_module_path", False))
        explicit = any(arg.partition("=")[0] in {"--module-path", "-p", "--patch-module"} for arg in arguments)
        modular = module_runtime(project.compiler, classpath, tests=True,
                                 enabled=automatic or explicit, test_access=automatic)
        if modular.name or explicit:
            arguments, module_path = module_vm_arguments(arguments, modular, project.compiler,
                directory=options.get("working_directory", project.test_working_directory), outputs=post_outputs)
            if modular.merge_test_output:
                if project.merged_test_module is None:
                    project.merged_test_module = MergedTestModule(project.session_root, project.compiler,
                        post_outputs.get(project.compiler.test_output_directory))
                module_path = project.merged_test_module.materialize(module_path)
            if module_path:
                arguments = (*arguments, "--module-path", os.pathsep.join(map(str, module_path)))
            options["module_path"] = module_path
        # Provider and additional classpath entries belong to the runner.
        classpath = tuple(post_outputs.get(path, path) for path in (*modular.classpath, *extra)
                          if path not in options.get("module_path", ()))
        if upstream and explicit:
            # A filtered test JAR must not be bypassed by also exposing the
            # complete reactor test output on the unnamed module.
            patches = {p for i, arg in enumerate(arguments[:-1]) if arg == "--patch-module"
                       for p in arguments[i + 1].partition("=")[2].split(os.pathsep)}
            patched = {Path(item["testClasses"]) for item in upstream
                       if item["testClasses"] in patches or item.get("testJar") in patches}
            classpath = tuple(p for p in classpath if p not in patched)
        options["jvm_arguments"] = (*arguments, f"-javaagent:{agent}") if agent else arguments
        result = runner.run(
            **{
                "java_executable": project.test_java_executable,
                "framework": project.test_framework,
                "run_order": project.test_run_order,
                "working_directory": project.test_working_directory,
                "environment": project.runner_environment,
                "jvm_arguments": project.runner_jvm_arguments,
                "framework_options": getattr(project, "framework_options", {}),
                **options,
            },
            classpath=classpath,
            selectors=selectors,
            attempt_directory=group_directory,
            output_log=output_log,
            timeout_seconds=remaining,
            owner=attempt.owner,
        )
        results.append(result)
    first = results[0]
    if len(results) == 1:
        return first, ids, sorted(notices)
    failures = [failure for result in results for failure in result.failures]
    merged = replace(
        first,
        framework=first.framework
        if all(r.framework == first.framework for r in results)
        else "mixed",
        **{
            key: sum(getattr(r, key) for r in results)
            for key in (
                "tests",
                "passed_count",
                "failed_count",
                "failed_test_count",
                "failed_container_count",
                "skipped_count",
                "duration_ms",
            )
        },
        passed=all(r.passed for r in results),
        failures=tuple(failures[:8]),
        failures_truncated=len(failures) > 8
        or any(r.failures_truncated for r in results),
    )
    return merged, ids, sorted(notices)
