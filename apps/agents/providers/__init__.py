"""LLM provider implementations and the provider factory."""

from __future__ import annotations

import httpx

from apps.agents.providers.anthropic import AnthropicProvider
from apps.agents.providers.base import BaseHTTPProvider
from apps.agents.providers.gemini import GeminiProvider
from apps.agents.providers.openai import OpenAIProvider
from apps.agents.providers.openrouter import OpenRouterProvider
from apps.agents.providers.scripted import ScriptedProvider
from apps.agents.types import ProviderNotConfigured

__all__ = [
    "AnthropicProvider",
    "BaseHTTPProvider",
    "GeminiProvider",
    "OpenAIProvider",
    "OpenRouterProvider",
    "ProviderNotConfigured",
    "ScriptedProvider",
    "create_provider",
]

_PROVIDERS = {
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "openrouter": OpenRouterProvider,
    "gemini": GeminiProvider,
}


def create_provider(
    name: str,
    *,
    model: str,
    api_key: str,
    base_url: str | None = None,
    client: httpx.Client | None = None,
    timeout: float | None = None,
) -> AnthropicProvider | OpenAIProvider | OpenRouterProvider | GeminiProvider:
    """Build a named HTTP provider; reject unknown names with a helpful error."""
    normalized = str(name).strip().lower()
    provider_class = _PROVIDERS.get(normalized)
    if provider_class is None:
        supported = ", ".join(sorted(_PROVIDERS))
        raise ProviderNotConfigured(
            f"Unknown LLM provider {name!r}. Supported providers: {supported}."
        )
    return provider_class(
        model=model,
        api_key=api_key,
        base_url=base_url,
        client=client,
        timeout=timeout,
    )
