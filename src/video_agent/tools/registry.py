"""Tool registry: JSON-schema validation and execution for agent tools."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ..cancellation import CancellationToken, OperationCancelled
from ..llm.base import ToolResult
from ..logging_setup import get_logger

log = get_logger("tools")

MAX_RESULT_CHARS = 22000


class ToolError(Exception):
    """User-facing tool failure; returned to the model as ``{ok: false, error}``."""

    def __init__(self, message: str, *, code: str = "tool_error", **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.extra = extra


ToolHandler = Callable[..., Awaitable[dict[str, Any]]]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    category: str = "general"
    mutating: bool = False
    long_running: bool = False


def _type_ok(expected: str, value: Any) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _coerce(expected: str, value: Any) -> Any:
    if expected == "number" and isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return value
    if expected == "integer" and isinstance(value, str):
        try:
            return int(float(value.strip()))
        except ValueError:
            return value
    if expected == "integer" and isinstance(value, float) and value.is_integer():
        return int(value)
    if expected == "number" and isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    if expected == "boolean" and isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "yes", "1"}:
            return True
        if lowered in {"false", "no", "0"}:
            return False
    if expected == "array" and isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return parsed
            except Exception:
                pass
    if expected == "object" and isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return value


def validate_value(schema: dict[str, Any], value: Any, path: str, errors: list[str]) -> Any:
    """Validate/coerce a value against a JSON-schema subset. Returns the cleaned value."""
    expected = schema.get("type")
    if expected is None:
        return value
    if value is None:
        if schema.get("nullable"):
            return None
        errors.append(f"{path}: must not be null")
        return value
    value = _coerce(expected, value)
    if not _type_ok(expected, value):
        errors.append(f"{path}: expected {expected}, got {type(value).__name__}")
        return value
    if expected == "object":
        properties: dict[str, Any] = schema.get("properties") or {}
        cleaned: dict[str, Any] = {}
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{path}.{key}: missing required argument")
        for key, item in value.items():
            if key not in properties:
                errors.append(f"{path}.{key}: unknown argument (allowed: {', '.join(sorted(properties)) or 'none'})")
                continue
            cleaned[key] = validate_value(properties[key], item, f"{path}.{key}", errors)
        return cleaned
    if expected == "array":
        items_schema = schema.get("items") or {}
        cleaned_list = []
        for index, item in enumerate(value):
            cleaned_list.append(validate_value(items_schema, item, f"{path}[{index}]", errors))
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if min_items is not None and len(cleaned_list) < min_items:
            errors.append(f"{path}: needs at least {min_items} item(s)")
        if max_items is not None and len(cleaned_list) > max_items:
            errors.append(f"{path}: allows at most {max_items} item(s)")
        return cleaned_list
    if expected == "string":
        enum = schema.get("enum")
        if enum and value not in enum:
            errors.append(f"{path}: must be one of {', '.join(map(str, enum))} (got '{value}')")
        return value
    if expected in {"number", "integer"}:
        if schema.get("minimum") is not None and value < schema["minimum"]:
            errors.append(f"{path}: must be ≥ {schema['minimum']} (got {value})")
        if schema.get("maximum") is not None and value > schema["maximum"]:
            errors.append(f"{path}: must be ≤ {schema['maximum']} (got {value})")
        return value
    return value


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool: {tool.name}")
        self._tools[tool.name] = tool

    def tool(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any],
        *,
        category: str = "general",
        mutating: bool = False,
        long_running: bool = False,
    ):
        def decorator(fn: ToolHandler) -> ToolHandler:
            self.register(
                Tool(
                    name=name,
                    description=description.strip(),
                    parameters=parameters,
                    handler=fn,
                    category=category,
                    mutating=mutating,
                    long_running=long_running,
                )
            )
            return fn

        return decorator

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def specs(self) -> list[dict[str, Any]]:
        return [
            {"name": tool.name, "description": tool.description, "parameters": tool.parameters}
            for tool in self._tools.values()
        ]

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {"name": t.name, "description": t.description, "category": t.category, "mutating": t.mutating}
            for t in self._tools.values()
        ]

    async def execute(self, name: str, arguments: dict[str, Any] | None, ctx: Any) -> ToolResult:
        started = time.time()
        call_id = getattr(ctx, "current_call_id", "") or ""
        tool = self._tools.get(name)
        if tool is None:
            payload = {"ok": False, "error": f"Unknown tool '{name}'. Available tools: {', '.join(sorted(self._tools))}"}
            return ToolResult(call_id=call_id, name=name, content=json.dumps(payload), ok=False)
        arguments = arguments if isinstance(arguments, dict) else {}
        errors: list[str] = []
        cleaned = validate_value(tool.parameters, arguments, "args", errors)
        if errors:
            payload = {"ok": False, "error": "Invalid arguments: " + "; ".join(errors[:6]), "validation_errors": errors[:10]}
            return ToolResult(call_id=call_id, name=name, content=json.dumps(payload, ensure_ascii=False), ok=False)
        try:
            result = await tool.handler(ctx, **(cleaned or {}))
            ok = bool(result.get("ok", True))
            result.setdefault("ok", ok)
            if "elapsed_ms" not in result:
                result["elapsed_ms"] = int((time.time() - started) * 1000)
            content = json.dumps(result, ensure_ascii=False, default=str)
            if len(content) > MAX_RESULT_CHARS:
                content = json.dumps(
                    {
                        "ok": ok,
                        "truncated": True,
                        "note": f"Result exceeded {MAX_RESULT_CHARS} characters and was truncated. Request a narrower slice of data.",
                        "preview": content[: MAX_RESULT_CHARS - 300],
                    },
                    ensure_ascii=False,
                )
            return ToolResult(call_id=call_id, name=name, content=content, ok=ok)
        except OperationCancelled:
            raise
        except asyncio.CancelledError:
            raise
        except ToolError as exc:
            payload = {"ok": False, "error": str(exc), "code": exc.code, **exc.extra}
            return ToolResult(call_id=call_id, name=name, content=json.dumps(payload, ensure_ascii=False, default=str), ok=False)
        except Exception as exc:
            # Known user-facing errors from media/workspace modules carry clean messages.
            module = type(exc).__module__
            if module.startswith("video_agent") and type(exc).__name__ in {
                "WorkspaceError",
                "RenderError",
                "TimelineBuildError",
                "HyperFramesError",
                "DownloadError",
                "TranscriptionError",
                "SkillInstallError",
                "MediaProcessError",
            }:
                payload = {"ok": False, "error": str(exc), "code": type(exc).__name__}
            else:
                log.exception("Tool '%s' crashed", name)
                payload = {"ok": False, "error": f"Internal error in {name}: {type(exc).__name__}: {str(exc)[:300]}", "code": "internal_error"}
            return ToolResult(call_id=call_id, name=name, content=json.dumps(payload, ensure_ascii=False, default=str), ok=False)
