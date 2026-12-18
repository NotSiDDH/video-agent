"""Provider-agnostic LLM interfaces for the Auteur agent loop."""

from __future__ import annotations

import json
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..cancellation import CancellationToken

DEFAULT_MODELS = [
    {
        "id": "gemini-2.5-flash",
        "label": "Gemini 2.5 Flash",
        "note": "Recommended — fast, strong tool use and video planning",
    },
    {
        "id": "gemini-2.5-pro",
        "label": "Gemini 2.5 Pro",
        "note": "Highest reasoning quality for complex edits (slower, higher cost)",
    },
    {
        "id": "gemini-2.5-flash-lite",
        "label": "Gemini 2.5 Flash-Lite",
        "note": "Lowest cost and latency for simple edits",
    },
    {
        "id": "gemini-2.0-flash",
        "label": "Gemini 2.0 Flash",
        "note": "Previous generation fallback",
    },
]

LOCAL_MODEL_ID = "local-director"
LOCAL_MODEL_LABEL = "Local Director (offline, no API key)"


class LLMError(RuntimeError):
    def __init__(self, message: str, *, code: str = "llm_error", retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: str
    ok: bool = True

    def parsed(self) -> Any:
        try:
            return json.loads(self.content)
        except Exception:
            return self.content

    def to_dict(self) -> dict[str, Any]:
        return {"call_id": self.call_id, "name": self.name, "ok": self.ok, "content": self.content}


@dataclass
class ModelResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None
    raw_messages: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict[str, Any] = field(default_factory=dict)


def new_call_id() -> str:
    return f"call_{uuid.uuid4().hex[:10]}"


class LLMProvider(ABC):
    """Base class for reasoning providers used by the agent loop."""

    name: str = "base"
    model: str = ""
    supports_tools: bool = True
    requires_api_key: bool = False
    is_local: bool = False

    @abstractmethod
    async def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        token: CancellationToken | None = None,
    ) -> ModelResponse:
        """Return the next assistant step for the neutral conversation history."""

    async def test_connection(self) -> dict[str, Any]:
        return {"ok": True, "message": "Ready", "model": self.model}

    async def list_models(self) -> list[dict[str, str]]:
        return []


def truncate_tool_content(content: str, limit: int = 9000) -> str:
    if len(content) <= limit:
        return content
    return content[:limit] + f"\n…[truncated {len(content) - limit} characters]"
