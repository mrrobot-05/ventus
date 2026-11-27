"""OpenAI Chat Completions API provider."""

from __future__ import annotations

import json
from collections.abc import Sequence

import httpx

from apps.agents.providers.base import BaseHTTPProvider
from apps.agents.types import (
    LLMResponse,
    Message,
    Role,
    ToolCall,
    ToolSpec,
    Usage,
)


class OpenAIProvider(BaseHTTPProvider):
    """Translate neutral messages to/from the OpenAI chat API."""

    name = "openai"

    #: Additional request headers; OpenAI-compatible gateways can override these.
    extra_headers: dict[str, str] = {}

    def _request_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "content-type": "application/json",
            **self.extra_headers,
        }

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
            base_url=base_url or "https://api.openai.com/v1",
            client=client,
            timeout=timeout,
        )

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        *,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        body = {
            "model": self.model,
            "messages": [self._convert_message(m) for m in messages],
            "max_tokens": self._max_tokens(max_output_tokens),
            "temperature": self._temperature(temperature),
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in tools
            ]

        payload = self._post(
            f"{self.base_url.rstrip('/')}/chat/completions",
            headers=self._request_headers(),
            json=body,
        )
        return self._parse(payload)

    @staticmethod
    def _convert_message(message: Message) -> dict:
        if message.role == Role.TOOL:
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id or "",
                "content": message.content,
            }
        converted: dict = {"role": message.role.value, "content": message.content}
        if message.role == Role.ASSISTANT and message.tool_calls:
            converted["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments),
                    },
                }
                for call in message.tool_calls
            ]
        return converted

    @staticmethod
    def _parse(payload: dict) -> LLMResponse:
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        tool_calls: list[ToolCall] = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except (TypeError, ValueError):
                arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            tool_calls.append(
                ToolCall(
                    id=call.get("id", ""),
                    name=function.get("name", ""),
                    arguments=arguments,
                )
            )
        usage = payload.get("usage") or {}
        return LLMResponse(
            text=message.get("content") or "",
            tool_calls=tuple(tool_calls),
            usage=Usage(
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
            ),
            stop_reason=choice.get("finish_reason") or "",
        )
