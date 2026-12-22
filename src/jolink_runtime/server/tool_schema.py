"""Compact MCP v0.1 tool definitions.

These schemas are intentionally separate from the frozen Runtime 2.4.0
lineage schemas in ``adapters.java.tool_schema``.
"""

from __future__ import annotations

from copy import deepcopy

import mcp.types as types

PUBLIC_RUNTIME_ACTIONS = (
    "run",
    "stop",
    "restart",
    "attach",
    "detach",
    "status",
    "logs",
    "breakpoint",
    "exception",
    "wait_event",
    "threads",
    "stack",
    "variables",
    "evaluate",
    "resume",
    "cleanup_debug_state",
    "update",
)

JAVA_RUNTIME_DESCRIPTION = (
    "Run, observe, and debug a local Java application. "
    "Launch directly or from a supported IntelliJ IDEA Maven/Gradle project, "
    "restart the "
    "target, inspect status and logs, and verify code "
    "changes against actual runtime behavior before making further assumptions. "
    "When repeated edits fail or a fix needs verification, obtain runtime "
    "evidence before applying another patch. "
    "For deeper investigation, attach to an existing JVM, set "
    "breakpoints or exception watches, inspect stack frames and variables, evaluate Java expressions, "
    "and resume suspended threads. "
    "For an HTTP application launched by run/restart, provide ready_port; "
    "if startup_state is starting, call status until TCP readiness is observed "
    "before arming an HTTP trigger. "
    "After editing existing Java method bodies in a project_path launch, "
    "update accepts a background reload Attempt and returns reload_started with "
    "a reload_id; call status until last_reload is terminal, then verify with a "
    "fresh request. "
    "Treat runtime outputs as bounded observations; separate observed facts from "
    "interpretations and unverified conclusions. "
    "wait_event blocking can arm JDWP event requests, start an optional local "
    "HTTP request only after arming, and await an event in one call; use arm "
    "then await when an external action must occur between them. "
    "Always resume a suspended JVM or call cleanup_debug_state after inspection."
)

JAVA_RUNTIME_INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "action": {
            "type": "string",
            "enum": list(PUBLIC_RUNTIME_ACTIONS),
            "description": "Runtime operation to perform.",
        },
        "classpath": {
            "type": "string",
            "description": (
                "Classpath for direct launch/restart with main_class; omit with "
                "project_path."
            ),
        },
        "main_class": {
            "type": "string",
            "description": (
                "Fully qualified application entry class. With project_path, launch "
                "without requiring IDEA configuration; otherwise uses classpath."
            ),
        },
        "java_home": {
            "type": "string",
            "description": (
                "Application JDK home directory for project, classpath or JAR launch. "
                "Restart inherits the previous selection; supplying a different JDK replaces the JVM instead of HotSwap."
            ),
        },
        "jar_path": {
            "type": "string",
            "description": (
                "Executable JAR for direct launch/restart; omit with project_path."
            ),
        },
        "project_path": {
            "type": "string",
            "description": (
                "Local Maven or Gradle Wrapper project directory for launch or Fast Test. "
                "Supply main_class to launch without IDEA, or select an IDEA launch_name. "
                "Changed sources are compiled before launch. Do not combine with "
                "classpath or jar_path. Restart uses the current project; omit project_path. "
                "Fast Test does not require a running application."
            ),
        },
        "launch_name": {
            "type": "string",
            "description": (
                "Optional exact case-sensitive IDEA launch configuration name; requires project_path. "
                "With main_class and no launch_name, no IDEA launch configuration is required. "
                "Explicit main_class, java_home, app_args and vm_args override imported values."
            ),
        },
        "app_args": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Application arguments for launch/restart. Replaces imported or current arguments; [] clears them.",
        },
        "jdwp_port": {
            "type": "integer",
            "minimum": 1024,
            "maximum": 65535,
            "default": 5005,
            "description": "Local Java debug port for launch or attach.",
        },
        "vm_args": {
            "type": "array",
            "items": {"type": "string"},
            "description": "JVM arguments for launch/restart. Replaces imported or current arguments; [] clears them.",
        },
        "pid": {
            "type": "integer",
            "minimum": 1,
            "description": "Local Java PID required by attach.",
        },
        "host": {
            "type": "string",
            "enum": ["127.0.0.1", "localhost"],
            "default": "127.0.0.1",
            "description": "Debug connection host; localhost only.",
        },
        "ready_port": {
            "type": "integer",
            "minimum": 1,
            "maximum": 65535,
            "description": (
                "Local application TCP port for launch/restart readiness; "
                "must differ from jdwp_port."
            ),
        },
        "tail": {
            "type": "integer",
            "minimum": 1,
            "maximum": 500,
            "default": 50,
            "description": (
                "Lines from a bounded snapshot tail of the Runtime-captured "
                "launch log. The result reports truncation and scan metadata; "
                "attach output is unavailable."
            ),
        },
        "bp_action": {
            "type": "string",
            "enum": ["set", "remove", "list"],
            "default": "set",
            "description": "Breakpoint operation.",
        },
        "exception_action": {
            "type": "string",
            "enum": ["set", "remove", "list"],
            "default": "set",
            "description": "Exception-watch operation.",
        },
        "breakpoint_id": {
            "type": "string",
            "description": "Breakpoint identifier returned by set/list.",
        },
        "request_id": {
            "type": "integer",
            "minimum": 1,
            "description": "Exception-watch identifier returned by set/list.",
        },
        "class_pattern": {
            "type": "string",
            "description": "Class name/pattern for breakpoint set or removal.",
        },
        "include_proxy": {
            "type": "boolean",
            "default": False,
            "description": "Allow proxy classes in breakpoint matching.",
        },
        "include_generated": {
            "type": "boolean",
            "default": False,
            "description": "Allow generated classes in breakpoint matching.",
        },
        "exception_class": {
            "type": "string",
            "description": "Exception class in Java name, JVM path, or signature form.",
        },
        "caught": {
            "type": "boolean",
            "default": True,
            "description": "Watch caught exceptions.",
        },
        "uncaught": {
            "type": "boolean",
            "default": True,
            "description": "Watch uncaught exceptions.",
        },
        "allow_broad_caught": {
            "type": "boolean",
            "default": False,
            "description": "Allow noisy broad caught-exception watches.",
        },
        "line": {
            "type": "integer",
            "minimum": 1,
            "description": "Source line for breakpoint set/removal.",
        },
        "thread_name": {
            "type": "string",
            "description": (
                "Optional fallback selector for stack/variables/evaluate. Omit it to use "
                "the active suspension's event-hit thread. Exact names are "
                "preferred; otherwise a unique prefix or substring must identify "
                "one JVM thread. The selected thread must be suspended for "
                "stack/variables/evaluate to succeed."
            ),
        },
        "frame_index": {
            "type": "integer",
            "minimum": 0,
            "default": 0,
            "description": "Frame index for variables or evaluate.",
        },
        "expression": {
            "type": "string",
            "minLength": 1,
            "pattern": r"\S",
            "description": (
                "Java expression required for evaluate, using the selected suspended "
                "frame's locals and this. Method calls execute in the application and "
                "may have side effects."
            ),
        },
        "max_frames": {
            "type": "integer",
            "minimum": 1,
            "maximum": 100,
            "default": 20,
            "description": "Maximum stack frames.",
        },
        "include_this": {
            "type": "boolean",
            "default": False,
            "description": "Include this in variables.",
        },
        "max_value_depth": {
            "type": "integer",
            "minimum": 0,
            "maximum": 5,
            "default": 1,
            "description": "Object expansion depth.",
        },
        "semantic_collections": {
            "type": "boolean",
            "default": True,
            "description": "Render supported Java collections logically.",
        },
        "item_limit": {
            "type": "integer",
            "minimum": 0,
            "maximum": 64,
            "default": 16,
            "description": "Maximum list/set/array items.",
        },
        "map_entry_limit": {
            "type": "integer",
            "minimum": 0,
            "maximum": 64,
            "default": 16,
            "description": "Maximum map entries.",
        },
        "timeout": {
            "type": "number",
            "minimum": 0.1,
            "maximum": 300,
            "default": 30,
            "description": (
                "Seconds to wait for an event or expression evaluation. "
                "An evaluation timeout does not undo side effects or guarantee "
                "that the invoked method stopped; do not automatically retry it."
            ),
        },
        "wait_mode": {
            "type": "string",
            "enum": ["blocking", "arm", "await"],
            "default": "blocking",
            "description": (
                "blocking waits directly; with http_trigger it performs "
                "arm, trigger, and await in one call. Use arm then await with "
                "its wait_handle when an external action is needed after event waiting "
                "is armed. Resume every suspension."
            ),
        },
        "http_trigger": {
            "type": "object",
            "additionalProperties": False,
            "description": (
                "Optional loopback request started only after event waiting is armed. "
                "Use with blocking for one-call arm/trigger/await, or with arm "
                "when work must occur before a later await. "
                "It is rejected while configured application readiness is "
                "starting; unverified readiness is allowed with a warning. "
                "Never send the same request again."
            ),
            "properties": {
                "method": {
                    "type": "string",
                    "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"],
                },
                "url": {
                    "type": "string",
                    "maxLength": 2048,
                    "description": "http://127.0.0.1 URL only.",
                },
                "headers": {
                    "type": "object",
                    "maxProperties": 32,
                    "additionalProperties": {"type": "string"},
                },
                "json_body": {},
                "timeout_seconds": {
                    "type": "number",
                    "minimum": 0.1,
                    "maximum": 120,
                    "default": 30,
                },
            },
            "required": ["method", "url"],
        },
        "wait_handle": {
            "type": "string",
            "description": (
                "Active observation handle returned by arm or a nonterminal "
                "blocking result."
            ),
        },
        "suspension_id": {
            "type": "string",
            "description": (
                "Active suspension id returned by wait_event/status. Pass it to "
                "stack, variables, evaluate, and resume so stale observations are rejected; "
                "stack/variables/evaluate use its event-hit thread when thread_name is omitted."
            ),
        },
        "source_files": {
            "type": "array",
            "minItems": 1,
            "maxItems": 16,
            "uniqueItems": True,
            "items": {
                "type": "string",
                "minLength": 1,
            },
            "description": (
                "Optional changed Java source paths for restart or Fast Test. Normally "
                "omit: changes are detected automatically. For Fast Test, paths are "
                "relative to project_path and may include added, edited, or deleted main/test files."
            ),
        },
        "hotswap": {
            "type": "boolean",
            "default": True,
            "description": (
                "Reload applies compatible classes only when true. False is "
                "retained for request compatibility and returns "
                "RELOAD_REQUIRES_RELAUNCH; reload never restarts the JVM."
            ),
        },
        "tests": {
            "type": "array",
            "minItems": 1,
            "maxItems": 64,
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1},
            "description": (
                "Explicit Fast Test selectors as fully qualified Class or "
                "Class#method. Fast Test v1 supports JUnit 4/5 and TestNG."
            ),
        },
        "build_system": {
            "type": "string",
            "enum": ["maven", "gradle"],
            "description": (
                "Optional authoritative build system for project launch or Fast Test. Set this "
                "when a project contains both Maven and Gradle builds; omit it "
                "when exactly one supported build is present."
            ),
        },
        "test_run_id": {
            "type": "string",
            "description": "Active Fast Test id required by cancel_test.",
        },
    },
    "required": ["action"],
    "allOf": [{
        "if": {"properties": {"action": {"const": "evaluate"}}, "required": ["action"]},
        "then": {"required": ["expression"]},
    }],
}

JAVA_PROCESSES_DESCRIPTION = (
    "List local Java processes so a JVM can be selected for java_runtime attach."
)

JAVA_PROCESSES_INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "filter": {
            "type": "string",
            "description": "Optional case-insensitive process filter.",
        },
        "full": {
            "type": "boolean",
            "default": False,
            "description": "Include JVM arguments; slower and more verbose.",
        },
    },
}

_LAUNCH = ("classpath", "main_class", "jar_path", "project_path", "java_home",
           "app_args", "jdwp_port", "vm_args", "ready_port", "timeout")
_BUILD = ("build_system", "build_java_home", "maven_home", "maven_settings")
_FRAME = ("suspension_id", "thread_name", "frame_index", "max_value_depth",
          "semantic_collections", "item_limit", "map_entry_limit")
_BREAKPOINT = {
    "set": ("class_pattern", "line", "include_proxy", "include_generated"),
    # A mistaken exception request_id must not turn into an unqualified remove-all.
    "remove": ("breakpoint_id", "class_pattern", "line", "request_id"),
    "list": (),
}
_EXCEPTION = {
    "set": ("exception_class", "caught", "uncaught", "allow_broad_caught"),
    "remove": ("request_id", "exception_class"),
    "list": (),
}

# The same action definitions drive tools/list and filtering before type validation.
_ACTION_ARGUMENTS = {
    "java_application": {
        "launch": (*_LAUNCH, "launch_name", *_BUILD),
        "attach": ("pid", "host", "jdwp_port", "main_class"),
        "restart": (*_LAUNCH, "hotswap"),
        "stop": (),
        "detach": (),
    },
    "java_fast_test": {
        "run": ("project_path", "tests", "source_files", "java_home", "timeout", "test_task", *_BUILD),
        "cancel": ("test_run_id",),
        "result": ("test_run_id",),
    },
    "java_status": {
        "processes": ("filter", "full"),
        "status": ("details",),
        "logs": ("tail", "source"),
    },
    "java_debugger": {
        "breakpoint": ("bp_action", *_BREAKPOINT["set"], *_BREAKPOINT["remove"]),
        "exception": ("exception_action", *_EXCEPTION["set"], *_EXCEPTION["remove"]),
        "wait_event": ("wait_mode", "wait_handle", "http_trigger", "timeout"),
        "threads": ("suspension_id",),
        "stack": ("suspension_id", "thread_name", "max_frames"),
        "variables": (*_FRAME, "include_this"),
        "evaluate": (*_FRAME, "expression", "timeout"),
        "resume": ("suspension_id",),
        "cleanup_debug_state": (),
    },
}
PUBLIC_APPLICATION_ACTIONS = tuple(_ACTION_ARGUMENTS["java_application"])
PUBLIC_FAST_TEST_ACTIONS = tuple(_ACTION_ARGUMENTS["java_fast_test"])
PUBLIC_STATUS_ACTIONS = tuple(_ACTION_ARGUMENTS["java_status"])
PUBLIC_DEBUGGER_ACTIONS = tuple(_ACTION_ARGUMENTS["java_debugger"])


def ignored_arguments(name, arguments, schema):
    """Only prune top-level fields. Leave invalid actions and legacy tools to their schemas."""
    properties = schema["properties"]
    action = arguments.get("action", properties.get("action", {}).get("default"))
    fields = _ACTION_ARGUMENTS.get(name, {}).get(action) if isinstance(action, str) else None
    if fields is None:
        return sorted(arguments.keys() - properties.keys())
    if action in ("breakpoint", "exception"):
        selector, modes = ("bp_action", _BREAKPOINT) if action == "breakpoint" else ("exception_action", _EXCEPTION)
        mode = arguments.get(selector, "set")
        if isinstance(mode, str) and mode in modes:
            fields = (selector, *modes[mode])
    return sorted(arguments.keys() - ("action", *fields))


def _schema_for_actions(tool: str) -> dict:
    actions = _ACTION_ARGUMENTS[tool]
    properties = {"action"}.union(*actions.values())
    selected = {
        name: deepcopy(field)
        for name, field in JAVA_RUNTIME_INPUT_SCHEMA["properties"].items()
        if name in properties
    }
    selected["action"]["enum"] = list(actions)
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": selected,
        "required": ["action"],
    }


_MAVEN_ENVIRONMENT_PROPERTIES = {
    "maven_home": {"type": "string", "description": "Optional Maven installation directory, used instead of the project Wrapper or automatically selected Maven."},
    "maven_settings": {"type": "string", "description": "Optional Maven user settings.xml path, including repository mirrors and credentials. The file is not modified."},
}

JAVA_APPLICATION_INPUT_SCHEMA = _schema_for_actions("java_application")
JAVA_APPLICATION_INPUT_SCHEMA["properties"].update(deepcopy(_MAVEN_ENVIRONMENT_PROPERTIES))
JAVA_APPLICATION_INPUT_SCHEMA["properties"]["build_java_home"] = {
    "type": "string",
    "description": "JDK home used to prepare a Maven or Gradle project during project_path launch. Separate from the application's java_home. Omit to use project/environment settings. Restart inherits the launch choices.",
}
JAVA_APPLICATION_INPUT_SCHEMA["properties"]["project_path"]["description"] = (
    "Maven or Gradle project directory. Supply main_class for an IDEA-independent launch, "
    "or import an IDEA launch configuration (launch_name selects one). "
    "Restart reuses the current project; omit project_path or repeat the same directory. "
    "Do not combine with direct jar_path or classpath."
)
JAVA_APPLICATION_INPUT_SCHEMA["properties"]["hotswap"]["description"] = (
    "For restart, default true: incrementally compile edits and prefer HotSwap; "
    "unloaded classes stay in the compiled output for normal first loading when possible. "
    "Changes requiring a new JVM restart it with those compiled outputs. "
    "False forces a JVM restart after compilation. Use false to reinitialize application "
    "state or reload framework/startup configuration. No pending code changes also "
    "restart the JVM without recompiling."
)
JAVA_APPLICATION_INPUT_SCHEMA["properties"]["build_system"]["description"] = (
    "Optional authoritative build system for project launch; specify maven or gradle when both exist."
)
JAVA_APPLICATION_INPUT_SCHEMA["properties"]["timeout"] = {
    "type": "number",
    "minimum": 0,
    "default": 30,
    "description": (
        "Seconds to wait for the launch/restart result in this call. "
        "Defaults to 30; values above 30 wait only 30 seconds without error. "
        "Zero returns immediately after submission. On expiry the same task "
        "continues in the background."
    ),
}
JAVA_FAST_TEST_INPUT_SCHEMA = _schema_for_actions("java_fast_test")
JAVA_FAST_TEST_INPUT_SCHEMA["properties"].update({
    "test_task": {"type": "string", "minLength": 1, "description": "Optional Gradle Test task name or path, such as :app:integrationTest. Omit for automatic selection; specify a returned candidate if multiple tasks match."},
    "java_home": {"type": "string", "description": "JDK home for running tests; overrides the project's test JVM. Omit to follow project settings. Also used for project preparation when build_java_home is omitted."},
    "build_java_home": {"type": "string", "minLength": 1, "description": "JDK home for Maven or Gradle project preparation. Omit to use java_home or project/environment settings."},
    **deepcopy(_MAVEN_ENVIRONMENT_PROPERTIES),
})
JAVA_FAST_TEST_INPUT_SCHEMA["required"] = []
JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["action"]["default"] = "run"
JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["action"]["description"] = (
    "Omit or use run to execute tests; use result with test_run_id to read diagnostics "
    "and failure details plus captured test output without rerunning; use cancel to stop that test run."
)
JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["project_path"]["description"] = (
    "Maven project or Gradle Wrapper project directory containing the selected tests. "
    "No IDEA launch configuration or running application is required."
)
JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["source_files"]["description"] = (
    "Optional changed Java source paths relative to project_path, including module prefixes. "
    "May include added, edited, or deleted main/test files. Normally omit: changes are detected automatically."
)
JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["build_system"]["description"] = (
    "Optional authoritative build system for tests; specify maven or gradle when both exist."
)
JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["timeout"] = deepcopy(
    JAVA_APPLICATION_INPUT_SCHEMA["properties"]["timeout"]
)
JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["timeout"]["description"] = (
    "Seconds to wait for this test result: default 30, values above 30 wait only 30, "
    "zero submits immediately. Expiry leaves the same task running. "
    "This controls how long the call waits, not the test execution time limit."
)
JAVA_FAST_TEST_INPUT_SCHEMA["properties"]["test_run_id"]["description"] = (
    "Test run ID returned by java_fast_test; required for action='cancel' or 'result'. "
    "Results are retained for the active and most recently finished run in this MCP session."
)
JAVA_FAST_TEST_INPUT_SCHEMA["allOf"] = [{
    "if": {"properties": {"action": {"enum": ["cancel", "result"]}}, "required": ["action"]},
    "then": {"required": ["test_run_id"]},
    "else": {"required": ["project_path", "tests"]},
}]
JAVA_STATUS_INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "action": {
            "type": "string",
            "enum": list(PUBLIC_STATUS_ACTIONS),
            "description": "status returns a compact overview; use details=true for launch/restart details; logs reads a bounded log tail.",
        },
        "filter": deepcopy(JAVA_PROCESSES_INPUT_SCHEMA["properties"]["filter"]),
        "full": deepcopy(JAVA_PROCESSES_INPUT_SCHEMA["properties"]["full"]),
        "details": {
            "type": "boolean", "default": False,
            "description": "For status: include current launch/restart diagnostics, configuration and detailed results. Does not rerun work; use logs for log text.",
        },
        "tail": deepcopy(JAVA_RUNTIME_INPUT_SCHEMA["properties"]["tail"]),
        "source": {
            "type": "string", "enum": ["application", "build"], "default": "application",
            "description": "For logs: application output (default), or the current project launch's build log.",
        },
    },
    "required": ["action"],
}
JAVA_STATUS_INPUT_SCHEMA["properties"]["tail"]["description"] = (
    "Lines from the selected application/build log tail. Returns truncation and scan metadata."
)
JAVA_DEBUGGER_INPUT_SCHEMA = _schema_for_actions("java_debugger")
JAVA_DEBUGGER_INPUT_SCHEMA["allOf"] = deepcopy(JAVA_RUNTIME_INPUT_SCHEMA["allOf"])

JAVA_APPLICATION_DESCRIPTION = (
    "Launch, attach, restart, stop, or detach Java applications. "
    "For Maven/Gradle, use project_path plus main_class without IDEA, or select an IDEA launch. "
    "Use java_fast_test to run tests without launching an application. "
    "Launch and restart wait up to timeout (at most 30 seconds), returning the "
    "result if finished or the original background task if still running. "
    "A command that exits with code 0 without configured readiness returns completed "
    "with its exit code, output tail and log_file, not a running or ready service. "
    "After editing a managed Maven/Gradle project, use restart: it detects changed "
    "sources, incrementally compiles them, and prefers "
    "HotSwap (hotswap=true by default). Incompatible changes use the same compiled "
    "outputs to restart the JVM. Set hotswap=false for a real process restart and "
    "application reinitialization. apply_method reports hotswap, class_output "
    "(only unloaded classes updated on disk), or restart; HotSwap "
    "does not refresh framework state or count as a JVM startup. "
    "previous_startup_ms reports the prior successful "
    "startup duration saved locally for this launch, or null if unavailable. "
    "It survives MCP restarts and excludes compilation. "
    "A pending restart returns reload_id; observe "
    "active_operation and last_reload using java_status. Direct JAR/classpath "
    "launches restart their existing artifact without source compilation."
)
JAVA_FAST_TEST_DESCRIPTION = (
    "Run selected Java tests in Maven or Gradle projects, incrementally compiling "
    "changed sources. Supports JUnit 4/5 and TestNG. No application "
    "launch is required, and an existing application is left running. "
    "Provide project_path and tests (Class or Class#method); action defaults to run. "
    "First-time preparation and compilation can take minutes; "
    "subsequent calls reuse unchanged results. "
    "Waits up to timeout (maximum 30 seconds); unfinished work returns its "
    "test_run_id and continues in the background. Observe it with java_status "
    "or cancel it here using action='cancel' and the same test_run_id. "
    "If compilation fails before run returns, it includes compiler diagnostics directly. "
    "java_status stays compact; use action='result' with test_run_id for background "
    "error diagnostics, failed-test details, and captured test stdout/stderr without rerunning tests. "
    "Result includes the last 50 lines of combined test output (up to 16 KiB), output_truncated, "
    "and local log_files paths. Read those files directly when more output is needed. "
    "This is not the complete Maven/Gradle verification or packaging lifecycle."
)
JAVA_STATUS_DESCRIPTION = (
    "Discover local Java processes, inspect a compact application/build overview "
    "with status, or request current launch/restart details with status and details=true. "
    "Use logs with source=application (default) or source=build for log text. "
    "status omits build-log text and detailed launch/restart results. "
    "It includes only a Fast Test summary; "
    "read test details with java_fast_test(action='result', test_run_id=...)."
)
JAVA_DEBUGGER_DESCRIPTION = (
    "Observe executed paths and runtime state with breakpoints, exception "
    "events, stacks, and variables. Use evaluate for Java expressions in a "
    "suspended frame; method calls may change application state. "
    "Always resume or clean up every suspension."
)


def get_mcp_tools() -> list[types.Tool]:
    """Build fresh MCP tool models from the compact v0.1 schemas."""
    return [
        types.Tool(
            name="java_application",
            description=JAVA_APPLICATION_DESCRIPTION,
            inputSchema=deepcopy(JAVA_APPLICATION_INPUT_SCHEMA),
        ),
        types.Tool(
            name="java_fast_test",
            description=JAVA_FAST_TEST_DESCRIPTION,
            inputSchema=deepcopy(JAVA_FAST_TEST_INPUT_SCHEMA),
        ),
        types.Tool(
            name="java_status",
            description=JAVA_STATUS_DESCRIPTION,
            inputSchema=deepcopy(JAVA_STATUS_INPUT_SCHEMA),
        ),
        types.Tool(
            name="java_debugger",
            description=JAVA_DEBUGGER_DESCRIPTION,
            inputSchema=deepcopy(JAVA_DEBUGGER_INPUT_SCHEMA),
        ),
    ]


__all__ = [
    "JAVA_APPLICATION_DESCRIPTION",
    "JAVA_APPLICATION_INPUT_SCHEMA",
    "JAVA_DEBUGGER_DESCRIPTION",
    "JAVA_DEBUGGER_INPUT_SCHEMA",
    "JAVA_FAST_TEST_DESCRIPTION",
    "JAVA_FAST_TEST_INPUT_SCHEMA",
    "JAVA_PROCESSES_DESCRIPTION",
    "JAVA_PROCESSES_INPUT_SCHEMA",
    "JAVA_RUNTIME_DESCRIPTION",
    "JAVA_RUNTIME_INPUT_SCHEMA",
    "JAVA_STATUS_DESCRIPTION",
    "JAVA_STATUS_INPUT_SCHEMA",
    "PUBLIC_APPLICATION_ACTIONS",
    "PUBLIC_FAST_TEST_ACTIONS",
    "PUBLIC_DEBUGGER_ACTIONS",
    "PUBLIC_RUNTIME_ACTIONS",
    "PUBLIC_STATUS_ACTIONS",
    "get_mcp_tools",
]
