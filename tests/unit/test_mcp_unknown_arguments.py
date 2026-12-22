"""MCP argument tolerance is per action, shallow, and local to one response."""

import json
from copy import deepcopy

import anyio
import pytest

from jolink_runtime.server.mcp_server import RuntimeMCPBoundary, _call_tool_result
from jolink_runtime.server.tool_schema import get_mcp_tools, JAVA_FAST_TEST_INPUT_SCHEMA


class Dispatcher:
    def __init__(self, result=None):
        self.calls = []
        self.result = result if result is not None else {"ok": True, "status": "done"}

    def dispatch(self, name, arguments, **kwargs):
        self.calls.append((name, arguments, kwargs))
        return self.result


def call(boundary, name, arguments):
    async def invoke():
        result = await boundary.call_tool(name, arguments, request_id="request-42")
        assert json.loads(result.content[0].text) == result.structuredContent
        return result

    return anyio.run(invoke)


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("java_application", {"action": "stop"}),
        ("java_fast_test", {"action": "result", "test_run_id": "test-id"}),
        ("java_status", {"action": "status"}),
        ("java_debugger", {"action": "threads"}),
        ("java_runtime", {"action": "status"}),
        ("java_processes", {}),
    ],
)
def test_unknown_fields_are_removed_for_each_tool_without_mutating_input(
    tool, arguments
):
    dispatcher = Dispatcher()
    boundary = RuntimeMCPBoundary(dispatcher)
    request = {
        **arguments,
        "extra": {"private": ["not-for-response"]},
        "_product_status": False,
        "_mcp_background_launch": True,
        "session_key": "should-not-route",
    }
    before = deepcopy(request)
    response = call(boundary, tool, request)
    assert not response.isError
    assert response.structuredContent["ignored_arguments"] == [
        "_mcp_background_launch",
        "_product_status",
        "extra",
        "session_key",
    ]
    assert dispatcher.calls[0][1] == arguments
    assert dispatcher.calls[0][2]["session_key"] == "default"
    assert request == before
    assert "not-for-response" not in response.content[0].text


def test_allowlist_is_specific_to_the_tool():
    boundary = RuntimeMCPBoundary(Dispatcher())
    ignored = call(
        boundary,
        "java_fast_test",
        {"action": "result", "test_run_id": "id", "tail": 50},
    )
    assert ignored.structuredContent["ignored_arguments"] == ["tail"]
    kept = call(boundary, "java_status", {"action": "logs", "tail": 50})
    assert "ignored_arguments" not in kept.structuredContent


@pytest.mark.parametrize("tool,request_args,unused", [
    ("java_application", {"action": "launch", "main_class": "App", "jdwp_port": 5011}, "host pid hotswap"),
    ("java_application", {"action": "restart", "project_path": ".", "hotswap": False, "ready_port": 8080},
     "host pid launch_name build_system build_java_home maven_home maven_settings"),
    ("java_application", {"action": "attach", "pid": 123, "host": "localhost", "main_class": "App"},
     "java_home app_args project_path timeout ready_port"),
    ("java_application", {"action": "stop"}, "project_path main_class java_home ready_port jdwp_port pid"),
    ("java_application", {"action": "detach"}, "pid host jdwp_port main_class project_path"),
    ("java_fast_test", {"project_path": ".", "tests": ["T"]}, "test_run_id"),
    ("java_fast_test", {"action": "run", "project_path": ".", "tests": ["T"], "test_task": ":test"}, "test_run_id"),
    ("java_fast_test", {"action": "result", "test_run_id": "test_a"}, "project_path tests test_task timeout"),
    ("java_fast_test", {"action": "cancel", "test_run_id": "test_b"}, "tests build_java_home source_files"),
    ("java_status", {"action": "status", "details": True}, "filter full source tail"),
    ("java_status", {"action": "processes", "filter": "App", "full": True}, "details source tail"),
    ("java_status", {"action": "logs", "source": "build", "tail": 1}, "details filter full"),
    ("java_debugger", {"action": "breakpoint", "class_pattern": "A", "line": 1, "include_proxy": True},
     "exception_class request_id expression breakpoint_id"),
    ("java_debugger", {"action": "breakpoint", "bp_action": "remove", "breakpoint_id": "bp_1"},
     "include_proxy include_generated"),
    ("java_debugger", {"action": "breakpoint", "bp_action": "list"}, "class_pattern line breakpoint_id"),
    ("java_debugger", {"action": "exception", "exception_class": "java.lang.Exception", "caught": False},
     "request_id line include_proxy"),
    ("java_debugger", {"action": "exception", "exception_action": "remove", "request_id": 1},
     "caught uncaught allow_broad_caught"),
    ("java_debugger", {"action": "exception", "exception_action": "list"}, "exception_class request_id caught"),
    ("java_debugger", {"action": "wait_event", "timeout": 2, "wait_mode": "arm"}, "line thread_name expression"),
    ("java_debugger", {"action": "threads", "suspension_id": "hit"}, "thread_name timeout expression"),
    ("java_debugger", {"action": "stack", "thread_name": "main", "max_frames": 10}, "frame_index include_this"),
    ("java_debugger", {"action": "variables", "frame_index": 2, "item_limit": 0, "include_this": True},
     "expression max_frames timeout"),
    ("java_debugger", {"action": "evaluate", "expression": "x", "timeout": 2, "map_entry_limit": 5},
     "include_this max_frames"),
    ("java_debugger", {"action": "resume", "suspension_id": "hit"}, "timeout frame_index thread_name"),
    ("java_debugger", {"action": "cleanup_debug_state"}, "suspension_id wait_mode expression"),
])
def test_unused_sibling_fields_never_reach_validation_or_dispatch(tool, request_args, unused, monkeypatch):
    dispatcher = Dispatcher()
    boundary = RuntimeMCPBoundary(dispatcher)

    async def route(name, args, **kwargs):
        return _call_tool_result(dispatcher.dispatch(name, args, **kwargs))

    monkeypatch.setattr(boundary, "_route_wait_event", route)
    extras = {k: {"secret": "unused-value"} for k in unused.split()}
    result = call(boundary, tool, {**request_args, **extras})
    assert not result.isError and result.structuredContent["ignored_arguments"] == sorted(extras)
    assert "unused-value" not in result.content[0].text
    assert len(dispatcher.calls) == 1
    actual = dispatcher.calls[0][1]
    assert {k: v for k, v in actual.items() if not k.startswith("_")} == request_args


@pytest.mark.parametrize(
    "arguments,argument,rule",
    [
        (
            {"project_paht": "/project", "tests": ["ExampleTest"]},
            "project_path",
            "required",
        ),
        (
            {"action": "unknown", "project_path": "/project", "tests": ["ExampleTest"]},
            "action",
            "enum",
        ),
        ({"project_path": "/project", "tests": "ExampleTest"}, "tests", "type"),
        ({"project_path": "/project", "tests": []}, "tests", "minItems"),
        (
            {"project_path": "/project", "tests": ["ExampleTest"], "timeout": -1},
            "timeout",
            "minimum",
        ),
    ],
)
def test_known_argument_errors_still_fail_before_execution(arguments, argument, rule):
    dispatcher = Dispatcher()
    response = call(
        RuntimeMCPBoundary(dispatcher), "java_fast_test", {**arguments, "extra": 1}
    )
    payload = response.structuredContent
    assert response.isError and payload["error_code"] == "INVALID_ARGUMENT"
    assert payload["argument"] == argument and payload["validation_rule"] == rule
    assert "extra" in payload["ignored_arguments"]
    assert dispatcher.calls == []


def test_failure_and_shared_result_are_not_rewritten_or_contaminated():
    original = {
        "ok": False,
        "error_code": "TEST_RUN_NOT_FOUND",
        "error": "not retained",
    }
    dispatcher = Dispatcher(original)
    boundary = RuntimeMCPBoundary(dispatcher)
    arguments = {"action": "result", "test_run_id": "id"}
    annotated = call(boundary, "java_fast_test", {**arguments, "extra": 1})
    assert annotated.isError
    assert annotated.structuredContent == {**original, "ignored_arguments": ["extra"]}
    clean = call(boundary, "java_fast_test", arguments)
    assert clean.isError and clean.structuredContent == original
    assert "ignored_arguments" not in dispatcher.result


def test_nested_http_payload_is_preserved_and_request_id_is_forwarded(monkeypatch):
    boundary = RuntimeMCPBoundary(Dispatcher())
    captured = []

    async def route(name, arguments, *, request_id):
        captured.append((name, arguments, request_id))
        return _call_tool_result({"ok": True, "status": "armed"})

    monkeypatch.setattr(boundary, "_route_wait_event", route)
    arguments = {
        "action": "wait_event",
        "wait_mode": "arm",
        "extra": 1,
        "http_trigger": {
            "method": "POST",
            "url": "http://127.0.0.1:8080/",
            "headers": {"X-Custom": "kept"},
            "json_body": {"extra": "business field", "nested": {"tail": 10}},
        },
    }
    before = deepcopy(arguments)
    response = call(boundary, "java_debugger", arguments)
    assert response.structuredContent == {
        "ok": True,
        "status": "armed",
        "ignored_arguments": ["extra"],
    }
    assert captured[0][1]["http_trigger"] == before["http_trigger"]
    assert captured[0][2] == "request-42"
    assert arguments == before


def test_unknown_nested_configuration_is_not_silently_removed():
    dispatcher = Dispatcher()
    result = call(
        RuntimeMCPBoundary(dispatcher),
        "java_debugger",
        {
            "action": "wait_event",
            "extra": 1,
            "http_trigger": {
                "method": "GET",
                "url": "http://127.0.0.1:8080/",
                "unknown": 1,
            },
        },
    )
    assert result.isError and result.structuredContent["argument"] == "http_trigger"
    assert result.structuredContent["ignored_arguments"] == ["extra"]
    assert dispatcher.calls == []


@pytest.mark.parametrize("closing", [False, True])
def test_early_returns_include_ignored_fields(closing):
    dispatcher = Dispatcher()
    boundary = RuntimeMCPBoundary(dispatcher)
    boundary._closing = closing
    result = call(
        boundary,
        "java_debugger",
        {
            "action": "threads",
            "extra": 1,
            "http_trigger": {"method": "GET", "url": "http://127.0.0.1:8080/"},
        },
    )
    assert result.isError is closing
    if closing:
        assert result.structuredContent["error_code"] == "SERVER_SHUTTING_DOWN"
        assert not dispatcher.calls
    else:
        assert dispatcher.calls[0][1] == {"action": "threads"}
    assert result.structuredContent["ignored_arguments"] == ["extra", "http_trigger"]


def test_unknown_tool_name_is_not_guessed():
    with pytest.raises(ValueError, match="Unknown tool"):
        call(RuntimeMCPBoundary(Dispatcher()), "java_typo", {"action": "status"})


@pytest.mark.parametrize("action", ["result", "cancel"])
@pytest.mark.parametrize("field", sorted(set(JAVA_FAST_TEST_INPUT_SCHEMA["properties"]) - {"action", "test_run_id"}))
def test_control_actions_ignore_every_run_only_field_before_type_validation(action, field):
    dispatcher = Dispatcher()
    request = {"action": action, "test_run_id": "kept", field: {"private": "do-not-echo"}}
    original = deepcopy(request)
    response = call(RuntimeMCPBoundary(dispatcher), "java_fast_test", request)
    assert not response.isError, response
    assert response.structuredContent["ignored_arguments"] == [field]
    assert dispatcher.calls[0][1] == {"action": action, "test_run_id": "kept"}
    assert request == original and "do-not-echo" not in response.content[0].text


@pytest.mark.parametrize("action", ["result", "cancel"])
@pytest.mark.parametrize("identifier", [{}, {"test_run_id": None}, {"test_run_id": 42}, {"test_run_id": []}])
def test_control_actions_still_require_a_valid_identifier(action, identifier):
    dispatcher = Dispatcher()
    response = call(RuntimeMCPBoundary(dispatcher), "java_fast_test", {
        "action": action, **identifier, "project_path": 42, "tests": False, "extra": None,
    })
    assert response.isError and response.structuredContent["argument"] == "test_run_id"
    assert response.structuredContent["ignored_arguments"] == ["extra", "project_path", "tests"]
    assert not dispatcher.calls


@pytest.mark.parametrize("action", [None, [], {}, True, 42, "RESULT"])
def test_invalid_action_is_not_coerced_or_treated_as_control(action):
    dispatcher = Dispatcher()
    response = call(RuntimeMCPBoundary(dispatcher), "java_fast_test", {
        "action": action, "project_path": "/project", "tests": ["Test"], "extra": 1,
    })
    assert response.isError and response.structuredContent["argument"] == "action"
    assert response.structuredContent["ignored_arguments"] == ["extra"]
    assert not dispatcher.calls


@pytest.mark.parametrize("tool,action", [
    (tool.name, action) for tool in get_mcp_tools()
    for action in tool.inputSchema["properties"]["action"]["enum"]
])
def test_unknown_fields_preserve_every_public_action_result(tool, action):
    arguments = {"action": action}
    if tool == "java_fast_test":
        arguments.update({"project_path": "/project", "tests": ["Test"]} if action == "run"
                         else {"test_run_id": "kept"})
    if action == "wait_event":
        arguments.update(wait_mode="await", wait_handle="not-created")
    baseline = call(RuntimeMCPBoundary(Dispatcher()), tool, arguments)
    dispatcher = Dispatcher()
    response = call(RuntimeMCPBoundary(dispatcher), tool, {
        **arguments, "unknown_中文": {"private": [1, None, False]},
        "ignored_arguments": ["spoofed"], "verbose": None,
    })
    assert response.isError is baseline.isError
    assert response.structuredContent == {
        **baseline.structuredContent,
        "ignored_arguments": ["ignored_arguments", "unknown_中文", "verbose"],
    }
    assert all("unknown_中文" not in args and "ignored_arguments" not in args
               for _, args, _ in dispatcher.calls)


def test_concurrent_annotations_are_local_to_each_call():
    original = {"ok": True, "tests": 1}
    dispatcher = Dispatcher(original)
    boundary = RuntimeMCPBoundary(dispatcher)
    results = {}

    async def scenario():
        async def invoke(label, extra):
            results[label] = await boundary.call_tool("java_fast_test", {
                "action": "result", "test_run_id": "same", **extra,
            })
        async with anyio.create_task_group() as group:
            group.start_soon(invoke, "first", {"project_path": "/ignored", "extra": 1})
            group.start_soon(invoke, "second", {"tests": []})
            group.start_soon(invoke, "clean", {})
    anyio.run(scenario)
    assert results["first"].structuredContent == {**original, "ignored_arguments": ["extra", "project_path"]}
    assert results["second"].structuredContent == {**original, "ignored_arguments": ["tests"]}
    assert results["clean"].structuredContent == original == dispatcher.result


@pytest.mark.parametrize("exception", [ValueError("invalid argument"), RuntimeError("execution failed")])
def test_dispatch_exceptions_keep_annotation_without_exposing_ignored_values(exception):
    class BrokenDispatcher:
        def dispatch(self, name, arguments, **kwargs):
            assert "unknown" not in arguments
            raise exception
    clean = call(RuntimeMCPBoundary(BrokenDispatcher()), "java_status", {"action": "status"})
    annotated = call(RuntimeMCPBoundary(BrokenDispatcher()), "java_status", {
        "action": "status", "unknown": "private-value-not-for-response",
    })
    assert annotated.isError and clean.isError
    expected = deepcopy(clean.structuredContent)
    received = deepcopy(annotated.structuredContent)
    if "diagnostic" in expected:
        # Each failed call owns its archive; only the path should differ.
        assert expected["diagnostic"].pop("diagnostic_file") != received["diagnostic"].pop("diagnostic_file")
    assert received == {**expected, "ignored_arguments": ["unknown"]}
    assert "private-value-not-for-response" not in annotated.content[0].text
