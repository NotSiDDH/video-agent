from __future__ import annotations

import asyncio
import pytest

from video_agent.tools.registry import (
    Tool,
    ToolRegistry,
    ToolError,
    validate_value,
    _coerce,
    _type_ok,
)


def test_type_ok_and_coerce():
    assert _type_ok("string", "hello")
    assert not _type_ok("string", 123)

    assert _type_ok("integer", 10)
    assert not _type_ok("integer", 10.5)
    assert not _type_ok("integer", True)  # bool is subclass of int in python, but check prevents it

    assert _type_ok("number", 10.5)
    assert _type_ok("number", 10)

    assert _coerce("integer", "42") == 42
    assert _coerce("number", "3.14") == 3.14
    assert _coerce("boolean", "true") is True
    assert _coerce("array", "[1, 2, 3]") == [1, 2, 3]
    assert _coerce("object", '{"a": 1}') == {"a": 1}


def test_validate_value_schema():
    schema = {
        "type": "object",
        "required": ["name"],
        "properties": {
            "name": {"type": "string"},
            "count": {"type": "integer", "minimum": 1, "maximum": 10},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        },
    }

    errors = []
    val = validate_value(schema, {"name": "test", "count": 5, "tags": ["a", "b"]}, "args", errors)
    assert not errors
    assert val["name"] == "test"
    assert val["count"] == 5

    # Validation errors
    errors2 = []
    validate_value(schema, {"count": 15, "tags": []}, "args", errors2)
    assert len(errors2) > 0


@pytest.mark.anyio
async def test_tool_registry():
    registry = ToolRegistry()

    @registry.tool(
        name="add_numbers",
        description="Add two numbers",
        parameters={
            "type": "object",
            "required": ["a", "b"],
            "properties": {
                "a": {"type": "number"},
                "b": {"type": "number"},
            },
        },
    )
    async def handle_add(ctx, a: float, b: float) -> dict:
        return {"sum": a + b}

    assert "add_numbers" in registry.names()
    tool = registry.get("add_numbers")
    assert tool is not None
    assert tool.description == "Add two numbers"

    class MockCtx:
        current_call_id = "call_1"

    # Execution success
    res = await registry.execute("add_numbers", {"a": 3, "b": 4}, MockCtx())
    assert res.ok
    assert "7" in res.content

    # Execution validation error
    res_err = await registry.execute("add_numbers", {"a": "not-a-number"}, MockCtx())
    assert not res_err.ok

    # Unknown tool
    res_unknown = await registry.execute("unknown_tool", {}, MockCtx())
    assert not res_unknown.ok

    # ToolError
    @registry.tool(
        name="fail_tool",
        description="Fails with ToolError",
        parameters={"type": "object", "properties": {}},
    )
    async def handle_fail(ctx) -> dict:
        raise ToolError("Custom failure", code="custom_fail")

    res_fail = await registry.execute("fail_tool", {}, MockCtx())
    assert not res_fail.ok
    assert "Custom failure" in res_fail.content
