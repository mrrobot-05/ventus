"""Provider-neutral types shared by every LLM backend."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class Role(str, Enum):
    """Conversation participant labels."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass(frozen=True)
class ToolCall:
    """A tool invocation requested by the model."""

    id: str
    name: str
    arguments: dict
    # Provider-specific proof that must be replayed with the call, e.g. Gemini's
    # ``thoughtSignature`` on the part carrying a functionCall.
    signature: str | None = None


@dataclass(frozen=True)
class Message:
    """One message in a conversation."""

    role: Role
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    """A tool definition described by a JSON Schema object."""

    name: str
    description: str
    parameters: dict


@dataclass(frozen=True)
class Usage:
    """Token accounting for a single completion."""

    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        """Return input plus output tokens."""
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class LLMResponse:
    """Normalized output returned by a provider."""

    text: str
    tool_calls: tuple[ToolCall, ...]
    usage: Usage
    stop_reason: str = ""

    @property
    def has_tool_calls(self) -> bool:
        """Report whether the model requested any tool calls."""
        return bool(self.tool_calls)


class LLMError(Exception):
    """Base class for LLM-related failures."""


class ProviderNotConfigured(LLMError):
    """Raised when no API key or provider is available."""


class ProviderAuthError(LLMError):
    """Raised when a provider rejects the supplied credentials."""


class ProviderRateLimitError(LLMError):
    """Raised when a provider rate limit is hit."""


class ProviderTimeoutError(LLMError):
    """Raised when a provider request times out."""


class ProviderResponseError(LLMError):
    """Raised when a provider returns an unusable response."""


class LLMProvider(Protocol):
    """The interface every provider implementation must satisfy."""

    name: str
    model: str

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        *,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        """Send a conversation and return a normalized response."""
        ...
