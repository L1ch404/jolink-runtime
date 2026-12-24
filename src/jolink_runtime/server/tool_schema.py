"""V2 is the only MCP surface. Runtime commands stay private."""

from pathlib import Path
import json

import mcp.types as types
from jsonschema import Draft202012Validator


_TOOLS = [
    types.Tool.model_validate(tool)
    for tool in json.loads(Path(__file__).with_name("tools.json").read_text(encoding="utf-8"))["tools"]
]
SCHEMAS = {tool.name: tool.inputSchema for tool in _TOOLS}
VALIDATORS = {name: Draft202012Validator(schema) for name, schema in SCHEMAS.items()}


def get_mcp_tools() -> list[types.Tool]:
    return [tool.model_copy(deep=True) for tool in _TOOLS]
