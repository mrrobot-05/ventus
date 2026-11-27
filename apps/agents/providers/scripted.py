"""Deterministic in-memory provider for tests and offline development."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from apps.agents.types import (
    LLMResponse,
    Message,
    ProviderResponseError,
    ToolSpec,
)

ScriptedResponse = LLMResponse | Callable[[Sequence[Message], Sequence[ToolSpec]], LLMResponse]


class ScriptedProvider:
    """Return pre-built responses in order and record every call."""

    def __init__(
        self,
        responses: Sequence[ScriptedResponse],
        name: str = "scripted",
        model: str = "scripted",
    ) -> None:
        self.name = name
        self.model = model
        self.responses = list(responses)
        self.calls: list[dict] = []
        self._index = 0

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        *,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        if self._index >= len(self.responses):
            raise ProviderResponseError("Scripted provider ran out of responses.")
        response = self.responses[self._index]
        self._index += 1
        self.calls.append({"messages": list(messages), "tools": list(tools)})
        if callable(response):
            return response(messages, tools)
        return response

    def close(self) -> None:
        """No-op: there are no resources to release."""
