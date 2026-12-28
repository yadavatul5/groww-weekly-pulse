"""Map logical delivery operations to concrete MCP tool calls."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from mcp.types import Tool

from pulse.config import OPERATIONS, MCPConfig

# Sample arguments used to check that a tool's input schema accepts each operation.
_SAMPLES: dict[str, dict[str, Any]] = {
    "append_doc": {"document": "sampleDocumentId", "content": "sample"},
    "send_email": {"to": ["name@example.com"], "subject": "sample", "body": "sample"},
}


class AdapterError(RuntimeError):
    pass


@dataclass(frozen=True)
class ToolCall:
    operation: str
    server: str
    tool: str
    arguments: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "server": self.server,
            "tool": self.tool,
            "arguments": self.arguments,
        }


class Adapter:
    def __init__(self, config: MCPConfig) -> None:
        self.config = config

    def server_for(self, operation: str) -> str:
        return self.config.operations[operation].server

    def build(self, operation: str, values: Mapping[str, Any]) -> ToolCall:
        op = self.config.operations[operation]
        required = OPERATIONS[operation][0]
        missing = [key for key in required if values.get(key) is None]
        if missing:
            raise AdapterError(f"{operation} is missing {', '.join(missing)}")
        arguments = {
            target: values[key]
            for key, target in op.args_map.items()
            if values.get(key) is not None
        }
        return ToolCall(operation, op.server, op.tool, arguments)

    def check_call(self, call: ToolCall, tools: Mapping[str, Tool]) -> None:
        tool = tools.get(call.tool)
        if tool is None:
            available = ", ".join(sorted(tools)) or "none"
            raise AdapterError(
                f"tool {call.tool!r} for {call.operation} is missing on server "
                f"{call.server!r} (available: {available})"
            )
        schema = tool.input_schema
        properties = schema.get("properties") or {}
        unknown = sorted(set(call.arguments) - set(properties))
        if unknown:
            raise AdapterError(f"tool {call.tool!r} has no input(s) {', '.join(unknown)}")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise AdapterError(f"tool {call.tool!r} has an invalid input schema") from exc
        errors = sorted(Draft202012Validator(schema).iter_errors(call.arguments), key=str)
        if errors:
            details = "; ".join(
                f"{'.'.join(map(str, e.path)) or 'arguments'}: {e.validator} check failed"
                for e in errors
            )
            raise AdapterError(f"arguments do not fit tool {call.tool!r}: {details}")

    def check_operation(self, operation: str, tools: Mapping[str, Tool]) -> None:
        """Check that the mapped tool exists and its schemas match the mapping."""
        op = self.config.operations[operation]
        call = self.build(operation, _SAMPLES[operation])
        self.check_call(call, tools)
        tool = tools[call.tool]
        properties = tool.input_schema.get("properties") or {}
        unknown = sorted(set(op.args_map.values()) - set(properties))
        if unknown:
            raise AdapterError(f"tool {call.tool!r} has no input(s) {', '.join(unknown)}")
        outputs = (tool.output_schema or {}).get("properties")
        if outputs:
            absent = sorted(set(op.result_map.values()) - set(outputs))
            if absent:
                raise AdapterError(f"tool {call.tool!r} has no output(s) {', '.join(absent)}")

    def read_result(self, operation: str, payload: Mapping[str, Any]) -> dict[str, str]:
        op = self.config.operations[operation]
        values: dict[str, str] = {}
        for key, source in op.result_map.items():
            value = payload.get(source)
            if not isinstance(value, str) or not value.strip():
                raise AdapterError(f"tool {op.tool!r} returned no {source}")
            values[key] = value
        return values
