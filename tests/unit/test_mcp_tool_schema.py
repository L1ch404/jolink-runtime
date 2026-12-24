import json
from pathlib import Path

from jsonschema import Draft202012Validator

from jolink_runtime.adapters.java.tool_schema import JAVA_RUNTIME_SCHEMA
from jolink_runtime.server.tool_schema import SCHEMAS, get_mcp_tools
from jolink_runtime.server.requests import _DEBUG


def test_published_tools_are_the_reviewed_contract():
    path = Path(__file__).resolve().parents[2] / "docs/mcp-interaction-design-v2/tools-v2.json"
    tools = {t.name: t for t in get_mcp_tools()}
    assert not {"java_runtime", "java_application", "java_fast_test"} & tools.keys()
    assert set(tools) == {t["name"] for t in json.loads(path.read_text())["tools"]}
    for tool in json.loads(path.read_text())["tools"]:
        definition = tools[tool["name"]]
        assert definition.inputSchema == tool["inputSchema"]
        assert definition.description == tool["description"]
        Draft202012Validator.check_schema(definition.inputSchema)
        assert definition.inputSchema["properties"]["detail"]["type"] == "boolean"
        assert "JDT" not in definition.description and "Worker" not in definition.description


def test_discovery_is_intent_first():
    assert set(SCHEMAS["java_debugger"]["properties"]["action"]["enum"]) == set(_DEBUG)
    for name, schema in SCHEMAS.items():
        if name != "java_debugger":
            assert "action" not in schema["properties"]
        assert "source_files" not in schema["properties"]
    for name in ("java_stop_app", "java_apply_changes", "java_restart_app"):
        assert not SCHEMAS[name].get("required")
    assert "project_path" in SCHEMAS["java_stop_app"]["properties"]


def test_legacy_lineage_schema_remains_separate_and_unchanged_in_shape() -> None:
    legacy_actions = JAVA_RUNTIME_SCHEMA["parameters"]["properties"]["action"]["enum"]
    mcp_actions = next(tool for tool in get_mcp_tools() if tool.name == "java_debugger").inputSchema[
        "properties"
    ]["action"]["enum"]

    assert "wait_breakpoint" in legacy_actions
    assert "wait_breakpoint" not in mcp_actions
    assert "project_path" not in JAVA_RUNTIME_SCHEMA["parameters"]["properties"]
    assert "launch_name" not in JAVA_RUNTIME_SCHEMA["parameters"]["properties"]
    assert JAVA_RUNTIME_SCHEMA["parameters"]["required"] == ["action"]
