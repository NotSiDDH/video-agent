"""LLM providers: Gemini (primary) and the offline Local Director."""

from .base import DEFAULT_MODELS, LOCAL_MODEL_ID, LOCAL_MODEL_LABEL, LLMError, LLMProvider, ModelResponse, ToolCall, ToolResult


def create_provider(config, secret_store=None):
    """Create the configured provider instance."""
    provider = (getattr(config, "provider", "gemini") or "gemini").lower()
    if provider == "local":
        from .local import LocalProvider

        return LocalProvider()
    from .gemini import GeminiProvider

    api_key = ""
    if secret_store is not None:
        api_key = secret_store.get_gemini_key() or ""
    if not api_key:
        raise LLMError("No Gemini API key configured. Add one in Settings → Provider or switch to the Local Director.", code="missing_api_key")
    return GeminiProvider(api_key=api_key, model=getattr(config, "model", "gemini-2.5-flash") or "gemini-2.5-flash")


__all__ = [
    "LLMProvider",
    "LLMError",
    "ModelResponse",
    "ToolCall",
    "ToolResult",
    "DEFAULT_MODELS",
    "LOCAL_MODEL_ID",
    "LOCAL_MODEL_LABEL",
    "create_provider",
]
