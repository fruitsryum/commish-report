"""Maps the configured provider name to a concrete LLMProvider."""

from __future__ import annotations

from commish.config import Settings
from commish.llm.anthropic_provider import AnthropicProvider
from commish.llm.base import LLMProvider

SUPPORTED_PROVIDERS = ("anthropic",)


def get_provider(settings: Settings, model: str | None = None) -> LLMProvider:
    name = settings.llm_provider.strip().lower()
    if name == "anthropic":
        return AnthropicProvider(model=model or settings.llm_model, effort=settings.llm_effort, api_key=settings.anthropic_api_key)
    raise ValueError(
        f"unknown LLM provider {settings.llm_provider!r}; set LLM_PROVIDER to one of: {', '.join(SUPPORTED_PROVIDERS)}"
    )
