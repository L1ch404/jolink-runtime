"""MCP argument tolerance is per action, shallow, and local to one response."""

import json
from copy import deepcopy

import anyio
import pytest

from jolink_runtime.server.mcp_server import RuntimeMCPBoundary, _call_tool_result
from jolink_runtime.server.tool_schema import SCHEMAS
from jolink_runtime.server.requests import _DEBUG, _REQUIRED, Request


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


@pytest.mark.parametrize("name", SCHEMAS)
def test_ignored_arguments_local_to_each_call(name):
    dispatcher = Dispatcher()
    boundary = RuntimeMCPBoundary(dispatcher)
    fields = {"extra": "private-marker", "maxOutputLength": 8000}
    original = deepcopy(fields)
    annotated = call(boundary, name, fields)
    assert fields == original
    assert annotated.structuredContent["ignored_arguments"] == sorted(fields)
    assert "private-marker" not in annotated.content[0].text
    assert "ignored_arguments" not in call(boundary, name, {}).structuredContent
    for _, args, _ in dispatcher.calls:
        assert not fields.keys() & args.keys()


@pytest.mark.parametrize("action", _DEBUG)
def test_every_sibling_debug_field_is_ignored_before_validation(action):
    fields = SCHEMAS["java_debugger"]["properties"]
    unused = fields.keys() - {"action", "detail", *_DEBUG[action]}
    request = Request("java_debugger", {"action": action, **dict.fromkeys(unused, [])})
    assert request.ignored == sorted(unused)
    assert {i["field"] for i in request.issues} == set(_REQUIRED.get(action, ()))
    assert request.args == {"action": action}


@pytest.mark.parametrize("name", ["java_application", "java_fast_test", "java_runtime", "nothing"])
def test_no_legacy_or_guessed_tool_name(name):
    with pytest.raises(ValueError, match="Unknown tool"):
        call(RuntimeMCPBoundary(Dispatcher()), name, {})


@pytest.mark.parametrize("name", ["java_cancel_tests", "java_status"])
def test_repeated_run_arguments_do_not_leak_to_control(name):
    extra = {k: object() for k in SCHEMAS["java_run_tests"]["properties"] if k not in SCHEMAS[name]["properties"]}
    dispatcher = Dispatcher()
    result = call(RuntimeMCPBoundary(dispatcher), name, {"test_run_id": "test_a", **extra})
    assert result.structuredContent["ignored_arguments"] == sorted(extra)
    for _, args, _ in dispatcher.calls:
        assert not extra.keys() & args.keys()


@pytest.mark.parametrize("value", [None, "", 5, {}])
def test_invalid_control_id_never_silently_selects_latest(value):
    dispatcher = Dispatcher()
    for name in ("java_logs", "java_status", "java_cancel_tests"):
        result = call(RuntimeMCPBoundary(dispatcher), name, {"test_run_id": value, "source": "test"})
        assert result.isError and result.structuredContent["argument"] == "test_run_id"
    assert not dispatcher.calls


def test_nested_http_payload_preserved_and_request_id_forwarded(monkeypatch):
    boundary = RuntimeMCPBoundary(Dispatcher())
    trigger = {
        "method": "POST",
        "url": "http://127.0.0.1:8090/",
        "json_body": {"action": "abc", "private": {"custom": 1}},
    }

    async def route(name, args, *, request_id):
        assert request_id == "request-42" and args["http_trigger"] == trigger
        return _call_tool_result({"ok": True})

    monkeypatch.setattr(boundary, "_route_wait_event", route)
    fields = {"action": "wait_event", "http_trigger": trigger, "tests": []}
    assert call(boundary, "java_debugger", fields).structuredContent["ignored_arguments"] == ["tests"]
    trigger["unsafe_option"] = "secret"
    response = call(boundary, "java_debugger", fields)
    assert response.isError and "secret" not in response.content[0].text


def test_concurrent_annotations_are_independent():
    dispatcher = Dispatcher()
    boundary = RuntimeMCPBoundary(dispatcher)

    async def scenario():
        async def query(label):
            result = await boundary.call_tool("java_status", {label: True})
            assert result.structuredContent["ignored_arguments"] == [label]

        async with anyio.create_task_group() as group:
            for label in ("first", "second", "third"):
                group.start_soon(query, label)

    anyio.run(scenario)
    assert "ignored_arguments" not in dispatcher.result


@pytest.mark.parametrize("exception", [ValueError("invalid argument"), RuntimeError("execution failed")])
def test_dispatch_exceptions_keep_annotation_without_exposing_ignored_values(exception):
    class BrokenDispatcher:
        def dispatch(self, name, arguments, **kwargs):
            assert "unknown" not in arguments
            raise exception

    clean = call(RuntimeMCPBoundary(BrokenDispatcher()), "java_status", {})
    annotated = call(
        RuntimeMCPBoundary(BrokenDispatcher()),
        "java_status",
        {
            "unknown": "private-value-not-for-response",
        },
    )
    assert annotated.isError and clean.isError
    expected = deepcopy(clean.structuredContent)
    received = deepcopy(annotated.structuredContent)
    if "diagnostic" in expected:
        # Each failed call owns its archive; only the path should differ.
        assert expected["diagnostic"].pop("diagnostic_file") != received["diagnostic"].pop(
            "diagnostic_file"
        )
    assert received == {**expected, "ignored_arguments": ["unknown"]}
    assert "private-value-not-for-response" not in annotated.content[0].text


def test_missing_breakpoint_inputs_are_reported_in_public_v2_names():
    dispatcher = Dispatcher()
    result = call(RuntimeMCPBoundary(dispatcher), "java_debugger", {"action": "set_breakpoint"})
    assert result.isError
    assert {issue["field"] for issue in result.structuredContent["issues"]} == {"class_name", "line"}
    assert "class_pattern" not in result.content[0].text
    assert dispatcher.calls == []
