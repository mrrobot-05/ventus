"""Shared HTTP plumbing for the built-in LLM providers."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence

import httpx
from django.conf import settings

from apps.agents.types import (
    LLMResponse,
    Message,
    ProviderAuthError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolSpec,
)

MAX_ERROR_BODY_CHARS = 300
RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
FALLBACK_RETRY_WAITS = (2, 4)
RETRY_DELAY_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*s?\s*$", re.IGNORECASE)


class BaseHTTPProvider:
    """Common client, error mapping, and defaults for HTTP-based providers."""

    name: str = "base"

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
        client: httpx.Client | None = None,
        timeout: float | None = None,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = settings.LLM_TIMEOUT_SECONDS if timeout is None else timeout
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> httpx.Client:
        """Return the injected client or create one on first use."""
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout)
        return self._client

    def close(self) -> None:
        """Close a client owned by this provider; leave injected clients alone."""
        if self._owns_client and self._client is not None:
            self._client.close()
        self._client = None

    def _post(
        self,
        url: str,
        *,
        headers: dict | None = None,
        json: dict | None = None,
        params: dict | None = None,
    ) -> dict:
        """POST JSON and return the parsed object, mapping errors to LLM errors.

        Rate limits and transient server errors get a bounded number of extra
        attempts; auth failures, other client errors, and timeouts never retry.
        """
        attempts = max(1, int(settings.LLM_MAX_RETRIES) + 1)
        for attempt in range(attempts):
            try:
                response = self.client.post(
                    url,
                    headers=headers,
                    json=json,
                    params=params,
                )
            except httpx.TimeoutException as exc:
                raise ProviderTimeoutError(f"{self.name} request timed out.") from exc
            except httpx.RequestError as exc:
                # Some providers put credentials in the request URL, so never echo
                # the URL or the raw exception text to callers or the trace.
                raise ProviderResponseError(
                    f"{self.name} request failed: {type(exc).__name__}"
                ) from exc

            if response.status_code not in RETRYABLE_STATUSES or attempt == attempts - 1:
                break
            wait = self._retry_wait(response, attempt)
            if wait is None:
                break
            time.sleep(wait)

        status = response.status_code
        if status in (401, 403):
            raise ProviderAuthError(f"{self.name} rejected the API key (HTTP {status}).")
        if status == 429:
            raise ProviderRateLimitError(self._rate_limit_message(response))
        if status >= 400:
            detail = self._safe_body(response.text)
            message = f"{self.name} request failed (HTTP {status})"
            raise ProviderResponseError(f"{message}: {detail}" if detail else message)

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderResponseError(f"{self.name} returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise ProviderResponseError(f"{self.name} returned a non-object JSON response.")
        return payload

    @staticmethod
    def _parse_seconds(value) -> float | None:
        """Read a numeric seconds hint such as ``35`` or ``"35s"``."""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value) if value >= 0 else None
        if isinstance(value, str):
            match = RETRY_DELAY_RE.match(value)
            if match:
                return float(match.group(1))
        return None

    def _retry_hint(self, response) -> float | None:
        """Prefer Retry-After, then Gemini's error.details[].retryDelay."""
        hint = self._parse_seconds(response.headers.get("Retry-After"))
        if hint is not None:
            return hint
        try:
            body = response.json()
        except (ValueError, TypeError):
            return None
        error = body.get("error") if isinstance(body, dict) else None
        for detail in (error or {}).get("details") or []:
            if isinstance(detail, dict):
                hint = self._parse_seconds(detail.get("retryDelay"))
                if hint is not None:
                    return hint
        return None

    def _retry_wait(self, response, attempt: int) -> float | None:
        """Return the wait before the next attempt, or None to fail immediately."""
        max_wait = settings.LLM_RETRY_MAX_WAIT_SECONDS
        hint = self._retry_hint(response)
        if hint is not None and hint > max_wait:
            # We cannot honor the provider's hint within our budget: wait less
            # would hammer it, wait more would break the caller's time budget.
            return None
        if hint is None:
            wait = FALLBACK_RETRY_WAITS[min(attempt, len(FALLBACK_RETRY_WAITS) - 1)]
        else:
            wait = hint
        return min(wait, max_wait)

    def _rate_limit_message(self, response) -> str:
        """Build a short, actionable 429 error without echoing the raw body."""
        parts = []
        if self._has_free_tier_quota(response):
            parts.append("free-tier quota")
        hint = self._retry_hint(response)
        if hint is not None:
            parts.append(f"retry in ~{hint:g}s")
        suffix = f"; {', '.join(parts)}" if parts else ""
        return f"{self.name} rate limit reached (HTTP 429{suffix})."

    @staticmethod
    def _has_free_tier_quota(response) -> bool:
        try:
            body = response.json()
        except (ValueError, TypeError):
            return False

        def find(node) -> bool:
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == "quotaId" and isinstance(value, str) and "freetier" in value.lower():
                        return True
                    if find(value):
                        return True
            elif isinstance(node, list):
                return any(find(item) for item in node)
            return False

        return find(body)

    def _safe_body(self, body: str) -> str:
        """Truncate an error body and never echo the API key back to callers."""
        if self.api_key and self.api_key in body:
            body = body.replace(self.api_key, "[redacted]")
        return body.strip()[:MAX_ERROR_BODY_CHARS]

    def _temperature(self, temperature: float | None) -> float:
        return settings.LLM_TEMPERATURE if temperature is None else temperature

    def _max_tokens(self, max_output_tokens: int | None) -> int:
        return settings.LLM_MAX_OUTPUT_TOKENS if max_output_tokens is None else max_output_tokens

    def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        *,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        """Send a conversation and return a normalized response."""
        raise NotImplementedError
