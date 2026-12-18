"""Google Gemini provider (google-genai SDK) with native function calling."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from ..cancellation import CancellationToken, OperationCancelled
from ..logging_setup import get_logger
from .base import DEFAULT_MODELS, LLMError, LLMProvider, ModelResponse, ToolCall, new_call_id, truncate_tool_content

log = get_logger("llm.gemini")

GENAI_TYPE_MAP = {
    "object": "OBJECT",
    "array": "ARRAY",
    "string": "STRING",
    "number": "NUMBER",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
}


def _to_gemini_schema(node: dict[str, Any], types_module: Any) -> Any:
    kwargs: dict[str, Any] = {}
    node_type = node.get("type")
    if node_type in GENAI_TYPE_MAP:
        kwargs["type"] = GENAI_TYPE_MAP[node_type]
    if node.get("description"):
        kwargs["description"] = str(node["description"])
    if node.get("enum") and node_type == "string":
        kwargs["enum"] = [str(v) for v in node["enum"]]
    if node.get("minimum") is not None:
        kwargs["minimum"] = float(node["minimum"])
    if node.get("maximum") is not None:
        kwargs["maximum"] = float(node["maximum"])
    if node.get("items") is not None:
        kwargs["items"] = _to_gemini_schema(node["items"], types_module)
    if node.get("properties") is not None:
        kwargs["properties"] = {k: _to_gemini_schema(v, types_module) for k, v in node["properties"].items()}
    if node.get("required"):
        kwargs["required"] = [str(r) for r in node["required"]]
    if node.get("nullable"):
        kwargs["nullable"] = True
    return types_module.Schema(**kwargs)


def _friendly_error(exc: Exception) -> LLMError:
    text = str(exc)
    lowered = text.lower()
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None) or ""
    if any(k in lowered for k in ("api key not valid", "api_key_invalid", "invalid api key", "unauthenticated", "401")):
        return LLMError("Gemini rejected the API key. Check it in Settings → Provider, or create a new key in Google AI Studio.", code="invalid_api_key")
    if "permission denied" in lowered or "403" in lowered or str(code) == "403":
        return LLMError("Gemini denied access (permission or billing). Check that the Generative Language API is enabled for this key.", code="permission_denied")
    if "not found" in lowered and "model" in lowered or str(code) == "404":
        return LLMError("The selected Gemini model is not available for this API key. Pick another model in Settings.", code="model_not_found")
    if "429" in lowered or "resource_exhausted" in lowered or "quota" in lowered or "rate limit" in lowered:
        return LLMError("Gemini rate limit or quota exceeded. Wait a moment or switch models, then try again.", code="rate_limited", retryable=True)
    if "timeout" in lowered or "timed out" in lowered:
        return LLMError("Gemini request timed out. Check your connection and try again.", code="timeout", retryable=True)
    if "connect" in lowered or "network" in lowered or "getaddrinfo" in lowered or "dns" in lowered:
        return LLMError("Could not reach the Gemini API. Check your internet connection.", code="network", retryable=True)
    if "500" in lowered or "503" in lowered or "unavailable" in lowered or "internal" in lowered:
        return LLMError("Gemini is temporarily unavailable. Try again shortly.", code="unavailable", retryable=True)
    snippet = text.replace("\n", " ")[:300]
    return LLMError(f"Gemini request failed: {snippet}", code="llm_error", retryable=False)


class GeminiProvider(LLMProvider):
    name = "gemini"
    requires_api_key = True

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash", *, temperature: float = 0.35, max_output_tokens: int = 8192) -> None:
        if not api_key or not api_key.strip():
            raise LLMError("No Gemini API key configured.", code="missing_api_key")
        self._api_key = api_key.strip()
        self.model = model or "gemini-2.5-flash"
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self._client: Any = None
        self._types: Any = None

    def _get_client(self):
        if self._client is None:
            try:
                from google import genai
                from google.genai import types
            except Exception as exc:  # pragma: no cover - dependency present in requirements
                raise LLMError("google-genai is not installed. Run `pip install -r requirements.txt`.", code="missing_dependency") from exc
            self._client = genai.Client(api_key=self._api_key)
            self._types = types
        return self._client, self._types

    # -- content conversion ---------------------------------------------
    def _tool_declarations(self, tools: list[dict[str, Any]], types: Any) -> list[Any]:
        declarations = []
        for spec in tools:
            try:
                declarations.append(
                    types.FunctionDeclaration(
                        name=spec["name"],
                        description=(spec.get("description") or "")[:1000],
                        parameters=_to_gemini_schema(spec.get("parameters") or {"type": "object", "properties": {}}, types),
                    )
                )
            except Exception as exc:  # pragma: no cover - schema bug guard
                log.warning("Skipping tool %s with invalid schema: %s", spec.get("name"), exc)
        return declarations

    def _to_contents(self, messages: list[dict[str, Any]], types: Any) -> list[Any]:
        contents: list[Any] = []
        tool_names: dict[str, str] = {}
        for msg in messages:
            role = msg.get("role")
            if role == "user":
                text = str(msg.get("content") or "")
                if not text.strip():
                    text = "(empty message)"
                contents.append(types.Content(role="user", parts=[types.Part.from_text(text=text)]))
            elif role == "assistant":
                raw = msg.get("raw")
                if raw is not None:
                    contents.append(raw)
                    for call in msg.get("tool_calls") or []:
                        call_id = call.get("id")
                        if call_id:
                            tool_names[call_id] = call.get("name", "")
                    continue
                parts: list[Any] = []
                text = str(msg.get("content") or "")
                if text:
                    parts.append(types.Part.from_text(text=text))
                for call in msg.get("tool_calls") or []:
                    parts.append(
                        types.Part.from_function_call(name=call["name"], args=call.get("arguments") or {})
                    )
                    if call.get("id"):
                        tool_names[call["id"]] = call["name"]
                if not parts:
                    parts.append(types.Part.from_text(text="(no output)"))
                contents.append(types.Content(role="model", parts=parts))
            elif role == "tool":
                parts = []
                for res in msg.get("results") or []:
                    name = res.name or tool_names.get(res.call_id) or "tool"
                    parsed: Any
                    try:
                        parsed = json.loads(res.content)
                    except Exception:
                        parsed = truncate_tool_content(str(res.content))
                    if not isinstance(parsed, dict):
                        parsed = {"result": parsed}
                    # Function responses must be JSON objects with serialisable values.
                    response = {"result": parsed}
                    try:
                        json.dumps(response)
                    except Exception:
                        response = {"result": str(parsed)[:8000]}
                    parts.append(types.Part.from_function_response(name=name, response=response))
                if parts:
                    contents.append(types.Content(role="user", parts=parts))
        return contents

    # -- main call -------------------------------------------------------
    async def generate(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        token: CancellationToken | None = None,
    ) -> ModelResponse:
        if token and token.cancelled:
            raise OperationCancelled("Cancelled")
        client, types = self._get_client()
        contents = self._to_contents(messages, types)
        declarations = self._tool_declarations(tools, types) if tools else []
        config_kwargs: dict[str, Any] = {
            "system_instruction": system,
            "temperature": self.temperature,
            "max_output_tokens": self.max_output_tokens,
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        if declarations:
            config_kwargs["tools"] = [types.Tool(function_declarations=declarations)]
        config = types.GenerateContentConfig(**config_kwargs)
        started = time.time()
        try:
            call = client.aio.models.generate_content(model=self.model, contents=contents, config=config)
            response = await asyncio.wait_for(call, timeout=240)
        except asyncio.TimeoutError as exc:
            raise LLMError("Gemini request timed out after 240 seconds. Try again or switch to a faster model.", code="timeout", retryable=True) from exc
        except OperationCancelled:
            raise
        except LLMError:
            raise
        except Exception as exc:
            if token and token.cancelled:
                raise OperationCancelled("Cancelled") from exc
            raise _friendly_error(exc) from exc
        if token and token.cancelled:
            raise OperationCancelled("Cancelled")

        text_parts: list[str] = []
        calls: list[ToolCall] = []
        raw_content = None
        finish_reason = ""
        usage: dict[str, Any] = {}
        try:
            candidates = response.candidates or []
            if candidates:
                candidate = candidates[0]
                finish_reason = str(getattr(candidate, "finish_reason", "") or "")
                raw_content = getattr(candidate, "content", None)
                for part in (getattr(raw_content, "parts", None) or []):
                    fc = getattr(part, "function_call", None)
                    if fc is not None:
                        args = getattr(fc, "args", None) or {}
                        if not isinstance(args, dict):
                            try:
                                args = dict(args)
                            except Exception:
                                args = {}
                        call_id = getattr(fc, "id", None) or new_call_id()
                        calls.append(ToolCall(id=str(call_id), name=str(fc.name), arguments=args))
                        continue
                    if getattr(part, "thought", False):
                        continue
                    part_text = getattr(part, "text", None)
                    if part_text:
                        text_parts.append(part_text)
            meta = getattr(response, "usage_metadata", None)
            if meta is not None:
                usage = {
                    "prompt_tokens": getattr(meta, "prompt_token_count", None),
                    "output_tokens": getattr(meta, "candidates_token_count", None),
                    "total_tokens": getattr(meta, "total_token_count", None),
                }
        except Exception as exc:  # pragma: no cover - defensive parsing
            log.warning("Gemini response parsing issue: %s", exc)
        text = "".join(text_parts).strip()
        if not text and not calls:
            reason = finish_reason or "unknown"
            if "SAFETY" in reason.upper() or "BLOCK" in reason.upper():
                raise LLMError("Gemini blocked the response for safety reasons. Rephrase the request.", code="blocked")
            if "MAX_TOKENS" in reason.upper():
                text = "(The model hit the output limit before finishing.)"
            else:
                raise LLMError(f"Gemini returned an empty response (finish reason: {reason}). Try again.", code="empty_response", retryable=True)
        return ModelResponse(
            text=text,
            tool_calls=calls,
            raw=raw_content,
            finish_reason=finish_reason,
            usage={**usage, "latency_ms": int((time.time() - started) * 1000)},
        )

    async def test_connection(self) -> dict[str, Any]:
        client, types = self._get_client()
        started = time.time()
        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=self.model,
                    contents="Reply with the single word OK.",
                    config=types.GenerateContentConfig(max_output_tokens=16, temperature=0),
                ),
                timeout=30,
            )
            reply = ""
            try:
                reply = (response.text or "").strip()
            except Exception:
                reply = ""
            return {
                "ok": True,
                "model": self.model,
                "message": f"Connected to {self.model} in {int((time.time() - started) * 1000)} ms" + (f" — reply: {reply[:40]}" if reply else ""),
                "latency_ms": int((time.time() - started) * 1000),
            }
        except asyncio.TimeoutError:
            return {"ok": False, "model": self.model, "code": "timeout", "message": "Connection timed out after 30 seconds."}
        except Exception as exc:
            err = _friendly_error(exc)
            return {"ok": False, "model": self.model, "code": err.code, "message": str(err)}

    async def list_models(self) -> list[dict[str, str]]:
        client, _ = self._get_client()

        def _fetch() -> list[str]:
            names: list[str] = []
            for model in client.models.list():
                name = str(getattr(model, "name", "") or "").replace("models/", "")
                actions = [str(a).lower() for a in (getattr(model, "supported_actions", None) or [])]
                if not name.startswith("gemini"):
                    continue
                if actions and "generatecontent" not in actions:
                    continue
                lowered = name.lower()
                if any(tag in lowered for tag in ("embedding", "tts", "image", "audio", "live", "native", "learnlm", "computer-use", "robotics")):
                    continue
                if "preview" in lowered and "2.5" not in lowered:
                    continue
                names.append(name)
            return sorted(set(names))

        try:
            remote = await asyncio.to_thread(_fetch)
        except Exception as exc:
            log.debug("model listing failed: %s", exc)
            return list(DEFAULT_MODELS)
        defaults = {m["id"]: m for m in DEFAULT_MODELS}
        result: list[dict[str, str]] = []
        seen: set[str] = set()
        for m in DEFAULT_MODELS:
            if m["id"] in remote or not remote:
                result.append(m)
                seen.add(m["id"])
        for name in remote:
            if name in seen:
                continue
            result.append({"id": name, "label": name.replace("-", " ").title(), "note": "Available for this API key"})
        return result
