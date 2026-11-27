"""Anthropic Messages API provider."""

from __future__ import annotations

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

DEFAULT_BASE_URL = "https://api.anthropic.com/v1"


class AnthropicProvider(BaseHTTPProvider):
    """Translate neutral messages to/from Anthropic's Messages API."""

    name = "anthropic"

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
            base_url=base_url or DEFAULT_BASE_URL,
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
        system = "\n\n".join(m.content for m in messages if m.role == Role.SYSTEM)
        body = {
            "model": self.model,
            "max_tokens": self._max_tokens(max_output_tokens),
            "temperature": self._temperature(temperature),
            "messages": self._convert_messages(messages),
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.parameters,
                }
                for tool in tools
            ]

        payload = self._post(
            f"{self.base_url.rstrip('/')}/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=body,
        )
        return self._parse(payload)

    @staticmethod
    def _convert_messages(messages: Sequence[Message]) -> list[dict]:
        """Convert messages, collapsing consecutive tool results into one turn."""
        converted: list[dict] = []
        results: list[dict] = []
        for message in messages:
            if message.role == Role.SYSTEM:
                continue
            if message.role == Role.TOOL:
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": message.tool_call_id or "",
                        "content": message.content,
                    }
                )
                continue
            if results:
                converted.append({"role": "user", "content": results})
                results = []
            converted.append(AnthropicProvider._convert_message(message))
        if results:
            converted.append({"role": "user", "content": results})
        return converted

    @staticmethod
    def _convert_message(message: Message) -> dict:
        if message.role == Role.TOOL:
            return {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": message.tool_call_id or "",
                        "content": message.content,
                    }
                ],
            }
        if message.role == Role.ASSISTANT:
            blocks: list[dict] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            blocks.extend(
                {
                    "type": "tool_use",
                    "id": call.id,
                    "name": call.name,
                    "input": call.arguments,
                }
                for call in message.tool_calls
            )
            return {"role": "assistant", "content": blocks or ""}
        return {"role": "user", "content": message.content}

    @staticmethod
    def _parse(payload: dict) -> LLMResponse:
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in payload.get("content", []):
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=block.get("id", ""),
                        name=block.get("name", ""),
                        arguments=block.get("input") or {},
                    )
                )
        usage = payload.get("usage") or {}
        return LLMResponse(
            text="".join(text_parts),
            tool_calls=tuple(tool_calls),
            usage=Usage(
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
            ),
            stop_reason=payload.get("stop_reason") or "",
        )
