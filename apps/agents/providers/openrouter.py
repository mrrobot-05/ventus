"""OpenRouter Chat Completions provider (OpenAI-compatible gateway)."""

from __future__ import annotations

import httpx

from apps.agents.providers.openai import OpenAIProvider


class OpenRouterProvider(OpenAIProvider):
    """Use OpenRouter's OpenAI-compatible API with its own key and label."""

    name = "openrouter"

    #: OpenRouter appreciates an app identifier on every request.
    extra_headers = {"X-Title": "Ventus Support"}

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        timeout: float | None = None,
    ) -> None:
        super().__init__(
            model=model,
            api_key=api_key,
            base_url=base_url or "https://openrouter.ai/api/v1",
            client=client,
            timeout=timeout,
        )
