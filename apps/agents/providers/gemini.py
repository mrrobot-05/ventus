"""Google Gemini generateContent API provider."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import uuid4

import httpx

from apps.agents.providers.base import BaseHTTPProvider
from apps.agents.types import (
    LLMResponse,
    Message,
    ProviderResponseError,
    Role,
    ToolCall,
    ToolSpec,
    Usage,
)

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

# Gemini accepts only a subset of JSON Schema in functionDeclarations. Keys such
# as ``additionalProperties`` are rejected outright, so filter every schema down
# to the subset the API documents before sending tools.
SUPPORTED_SCHEMA_KEYS = frozenset(
    {
        "type",
        "description",
        "properties",
        "required",
        "items",
        "enum",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "default",
        "format",
        "nullable",
    }
)


class GeminiProvider(BaseHTTPProvider):
    """Translate neutral messages to/from Gemini's generateContent API."""

    name = "gemini"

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
        tool_names = self._tool_names(messages)
        body = {
            "contents": self._convert_messages(messages, tool_names),
            "generationConfig": {
                "temperature": self._temperature(temperature),
                "maxOutputTokens": self._max_tokens(max_output_tokens),
            },
        }
        system = "\n\n".join(m.content for m in messages if m.role == Role.SYSTEM)
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "parameters": GeminiProvider._sanitize_schema(tool.parameters),
                        }
                        for tool in tools
                    ]
                }
            ]

        payload = self._post(
            f"{self.base_url.rstrip('/')}/models/{self.model}:generateContent",
            headers={
                "content-type": "application/json",
                "x-goog-api-key": self.api_key,
            },
            json=body,
        )
        return self._parse(payload)

    @staticmethod
    def _sanitize_schema(schema):
        """Recursively strip schema keywords Gemini rejects from a tool schema."""
        if isinstance(schema, list):
            return [GeminiProvider._sanitize_schema(item) for item in schema]
        if not isinstance(schema, dict):
            return schema
        cleaned: dict = {}
        for key, value in schema.items():
            if key not in SUPPORTED_SCHEMA_KEYS:
                continue
            if key == "properties" and isinstance(value, dict):
                # Property names are arbitrary field names, not schema keywords.
                cleaned[key] = {
                    name: GeminiProvider._sanitize_schema(child) for name, child in value.items()
                }
            else:
                cleaned[key] = GeminiProvider._sanitize_schema(value)
        return cleaned

    @staticmethod
    def _tool_names(messages: Sequence[Message]) -> dict[str, str]:
        return {
            call.id: call.name
            for message in messages
            if message.role == Role.ASSISTANT
            for call in message.tool_calls
        }

    @staticmethod
    def _convert_messages(messages: Sequence[Message], tool_names: dict[str, str]) -> list[dict]:
        """Convert messages, collapsing consecutive tool results into one turn."""
        converted: list[dict] = []
        parts: list[dict] = []
        for message in messages:
            if message.role == Role.SYSTEM:
                continue
            if message.role == Role.TOOL:
                tool_call_id = message.tool_call_id or ""
                parts.append(
                    {
                        "functionResponse": {
                            "name": tool_names.get(tool_call_id, tool_call_id),
                            "response": {"result": message.content},
                        }
                    }
                )
                continue
            if parts:
                converted.append({"role": "user", "parts": parts})
                parts = []
            converted.append(GeminiProvider._convert_message(message, tool_names))
        if parts:
            converted.append({"role": "user", "parts": parts})
        return converted

    @staticmethod
    def _convert_message(message: Message, tool_names: dict[str, str]) -> dict:
        if message.role == Role.ASSISTANT:
            parts: list[dict] = []
            if message.content:
                parts.append({"text": message.content})
            for call in message.tool_calls:
                part = {"functionCall": {"name": call.name, "args": call.arguments}}
                if call.signature:
                    # Gemini 3.x requires the original signature on every
                    # replayed functionCall part, or the next turn is a 400.
                    part["thoughtSignature"] = call.signature
                parts.append(part)
            return {"role": "model", "parts": parts or [{"text": ""}]}
        if message.role == Role.TOOL:
            tool_call_id = message.tool_call_id or ""
            return {
                "role": "user",
                "parts": [
                    {
                        "functionResponse": {
                            "name": tool_names.get(tool_call_id, tool_call_id),
                            "response": {"result": message.content},
                        }
                    }
                ],
            }
        return {"role": "user", "parts": [{"text": message.content}]}

    @staticmethod
    def _parse(payload: dict) -> LLMResponse:
        candidate = (payload.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        reason = candidate.get("finishReason") or ""
        # Gemini may put the turn's signature on a thought or text part instead
        # of on the functionCall itself. Replay needs it on every call part.
        turn_signature = next(
            (part.get("thoughtSignature") for part in parts if part.get("thoughtSignature")),
            None,
        )
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for part in parts:
            if part.get("thought"):
                # Thinking summaries are internal reasoning, never user-facing text.
                continue
            if "text" in part:
                text_parts.append(part["text"])
            elif "functionCall" in part:
                function = part["functionCall"] or {}
                tool_calls.append(
                    ToolCall(
                        id=f"call_{uuid4().hex[:12]}",
                        name=function.get("name", ""),
                        arguments=function.get("args") or {},
                        signature=part.get("thoughtSignature") or turn_signature,
                    )
                )
        if not text_parts and not tool_calls:
            raise ProviderResponseError(f"gemini returned no text (finishReason={reason}).")
        usage = payload.get("usageMetadata") or {}
        return LLMResponse(
            text="".join(text_parts),
            tool_calls=tuple(tool_calls),
            usage=Usage(
                input_tokens=usage.get("promptTokenCount", 0),
                output_tokens=usage.get("candidatesTokenCount", 0)
                + usage.get("thoughtsTokenCount", 0),
            ),
            stop_reason=reason,
        )
