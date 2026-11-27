"""Offline tests for the HTTP provider adapters and their factory."""

from __future__ import annotations

import json
from unittest.mock import call as mock_call
from unittest.mock import patch

import httpx
from django.test import SimpleTestCase, override_settings

from apps.agents.providers import (
    AnthropicProvider,
    GeminiProvider,
    OpenAIProvider,
    OpenRouterProvider,
    ScriptedProvider,
    create_provider,
)
from apps.agents.types import (
    LLMResponse,
    Message,
    ProviderAuthError,
    ProviderNotConfigured,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    Role,
    ToolCall,
    ToolSpec,
    Usage,
)

TOOL = ToolSpec(
    name="get_weather",
    description="Look up the weather",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}},
)
CALL = ToolCall(id="tc-1", name="get_weather", arguments={"city": "Pune"})
CONVERSATION = [
    Message(role=Role.SYSTEM, content="Be brief."),
    Message(role=Role.USER, content="Weather?"),
    Message(role=Role.ASSISTANT, content="Checking", tool_calls=(CALL,)),
    Message(role=Role.TOOL, content="Sunny, 30C", tool_call_id=CALL.id),
]
# Gemini rejects an empty response, so request-shape tests need usable text.
TEXT_PAYLOAD = {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}


def mock_client(handler):
    """Build a client whose transport never touches the network."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def json_client(payload, status=200):
    """Build a client that returns one fixed JSON response."""
    return mock_client(lambda request: httpx.Response(status, json=payload))


def as_client(handler_or_client):
    """Allow tests to pass either a mock handler or a ready-made client."""
    if isinstance(handler_or_client, httpx.Client):
        return handler_or_client
    return mock_client(handler_or_client)


class ScriptedProviderTests(SimpleTestCase):
    def test_returns_responses_in_order_and_records_calls(self):
        first = LLMResponse("one", (), Usage(1, 1), "stop")
        second = LLMResponse("two", (), Usage(2, 2), "tool_calls")
        provider = ScriptedProvider([first, second])
        result = provider.complete(CONVERSATION[:1])

        self.assertIs(result, first)
        self.assertEqual(provider.complete(CONVERSATION[1:2], (TOOL,)), second)
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(provider.calls[0], {"messages": [CONVERSATION[0]], "tools": []})
        self.assertEqual(provider.calls[1]["tools"], [TOOL])
        self.assertEqual(provider.name, "scripted")
        self.assertEqual(provider.model, "scripted")

    def test_callable_response_receives_messages_and_tools(self):
        def respond(messages, tools):
            return LLMResponse(f"{len(messages)}:{len(tools)}", (), Usage(), "stop")

        provider = ScriptedProvider([respond])
        self.assertEqual(provider.complete(CONVERSATION, (TOOL,)).text, "4:1")

    def test_exhaustion_raises_response_error(self):
        provider = ScriptedProvider([LLMResponse("only", (), Usage())])
        provider.complete(())
        with self.assertRaises(ProviderResponseError) as caught:
            provider.complete(())
        self.assertEqual(str(caught.exception), "Scripted provider ran out of responses.")

    def test_close_is_a_noop(self):
        provider = ScriptedProvider([])
        self.assertIsNone(provider.close())


@override_settings(LLM_TEMPERATURE=0.4, LLM_MAX_OUTPUT_TOKENS=512, LLM_TIMEOUT_SECONDS=30)
class AnthropicProviderTests(SimpleTestCase):
    def make_provider(self, handler):
        return AnthropicProvider(
            model="claude-test",
            api_key="anthropic-secret",
            client=as_client(handler),
        )

    def test_request_url_headers_and_body_shape(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"content": [], "usage": {}})

        self.make_provider(handler).complete(CONVERSATION, (TOOL,), temperature=0.9)
        request = seen[0]
        self.assertEqual(str(request.url), "https://api.anthropic.com/v1/messages")
        self.assertEqual(request.headers["x-api-key"], "anthropic-secret")
        self.assertEqual(request.headers["anthropic-version"], "2023-06-01")
        self.assertEqual(request.headers["content-type"], "application/json")

        body = json.loads(request.content)
        self.assertEqual(body["model"], "claude-test")
        self.assertEqual(body["max_tokens"], 512)
        self.assertEqual(body["temperature"], 0.9)
        self.assertEqual(body["system"], "Be brief.")
        self.assertEqual(
            body["tools"],
            [
                {
                    "name": "get_weather",
                    "description": "Look up the weather",
                    "input_schema": TOOL.parameters,
                }
            ],
        )
        self.assertEqual(
            body["messages"],
            [
                {"role": "user", "content": "Weather?"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "Checking"},
                        {
                            "type": "tool_use",
                            "id": "tc-1",
                            "name": "get_weather",
                            "input": {"city": "Pune"},
                        },
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tc-1", "content": "Sunny, 30C"}
                    ],
                },
            ],
        )

    def test_consecutive_tool_results_merge_into_one_user_turn(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"content": [], "usage": {}})

        messages = [
            Message(role=Role.USER, content="Weather?"),
            Message(role=Role.TOOL, content="Sunny", tool_call_id="tc-1"),
            Message(role=Role.TOOL, content="30C", tool_call_id="tc-2"),
        ]
        self.make_provider(handler).complete(messages)
        body = json.loads(seen[0].content)
        self.assertEqual(
            body["messages"],
            [
                {"role": "user", "content": "Weather?"},
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tc-1", "content": "Sunny"},
                        {"type": "tool_result", "tool_use_id": "tc-2", "content": "30C"},
                    ],
                },
            ],
        )

    def test_no_system_key_when_system_text_is_empty(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"content": [], "usage": {}})

        self.make_provider(handler).complete((Message(role=Role.USER, content="Hi"),))
        self.assertNotIn("system", json.loads(seen[0].content))

    def test_parse_text_tool_use_and_usage(self):
        provider = self.make_provider(
            json_client(
                {
                    "content": [
                        {"type": "text", "text": "Sure, "},
                        {"type": "text", "text": "here."},
                        {
                            "type": "tool_use",
                            "id": "tc-9",
                            "name": "get_weather",
                            "input": {"city": "Pune"},
                        },
                        {"type": "tool_use", "id": "tc-10", "name": "noop", "input": None},
                    ],
                    "usage": {"input_tokens": 11, "output_tokens": 7},
                    "stop_reason": "tool_use",
                }
            )
        )
        result = provider.complete((Message(role=Role.USER, content="Hi"),))
        self.assertEqual(result.text, "Sure, here.")
        self.assertEqual(
            result.tool_calls,
            (
                ToolCall("tc-9", "get_weather", {"city": "Pune"}),
                ToolCall("tc-10", "noop", {}),
            ),
        )
        self.assertEqual(result.usage, Usage(11, 7))
        self.assertEqual(result.stop_reason, "tool_use")
        self.assertTrue(result.has_tool_calls)

    def test_401_maps_to_auth_error(self):
        provider = self.make_provider(lambda request: httpx.Response(401, text="bad key"))
        with self.assertRaises(ProviderAuthError) as caught:
            provider.complete(())
        self.assertIn("anthropic", str(caught.exception).lower())

    @patch("time.sleep")
    def test_429_maps_to_rate_limit_error(self, sleep):
        provider = self.make_provider(lambda request: httpx.Response(429, text="slow down"))
        with self.assertRaises(ProviderRateLimitError):
            provider.complete(())
        self.assertEqual(sleep.call_args_list, [mock_call(2), mock_call(4)])

    def test_timeout_maps_to_timeout_error(self):
        def raise_timeout(request):
            raise httpx.TimeoutException("slow")

        provider = self.make_provider(mock_client(raise_timeout))
        with self.assertRaises(ProviderTimeoutError):
            provider.complete(())

    def test_server_error_body_is_truncated_and_key_is_redacted(self):
        body = "anthropic-secret" + "x" * 500
        provider = self.make_provider(lambda request: httpx.Response(500, text=body))
        with self.assertRaises(ProviderResponseError) as caught:
            provider.complete(())
        message = str(caught.exception)
        self.assertIn("HTTP 500", message)
        self.assertIn("[redacted]", message)
        self.assertNotIn("anthropic-secret", message)
        self.assertLessEqual(len(message), 350)

    def test_invalid_json_maps_to_response_error(self):
        provider = self.make_provider(lambda request: httpx.Response(200, text="not-json"))
        with self.assertRaises(ProviderResponseError) as caught:
            provider.complete(())
        self.assertIn("invalid JSON", str(caught.exception))


@override_settings(LLM_TEMPERATURE=0.4, LLM_MAX_OUTPUT_TOKENS=512)
class OpenAIProviderTests(SimpleTestCase):
    def make_provider(self, handler):
        return OpenAIProvider(
            model="gpt-test",
            api_key="openai-secret",
            client=as_client(handler),
        )

    def test_request_body_tool_schema_and_tool_conversion(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"choices": [], "usage": {}})

        self.make_provider(handler).complete(CONVERSATION, (TOOL,))
        request = seen[0]
        self.assertEqual(str(request.url), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer openai-secret")

        body = json.loads(request.content)
        self.assertEqual(body["model"], "gpt-test")
        self.assertEqual(body["max_tokens"], 512)
        self.assertEqual(body["temperature"], 0.4)
        self.assertEqual(
            body["tools"],
            [
                {
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "description": "Look up the weather",
                        "parameters": TOOL.parameters,
                    },
                }
            ],
        )
        self.assertEqual(
            body["messages"],
            [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": "Weather?"},
                {
                    "role": "assistant",
                    "content": "Checking",
                    "tool_calls": [
                        {
                            "id": "tc-1",
                            "type": "function",
                            "function": {"name": "get_weather", "arguments": '{"city": "Pune"}'},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "tc-1", "content": "Sunny, 30C"},
            ],
        )

    def test_parse_response_arguments_and_usage(self):
        provider = self.make_provider(
            json_client(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "Done",
                                "tool_calls": [
                                    {
                                        "id": "call-2",
                                        "type": "function",
                                        "function": {"name": "lookup", "arguments": '{"x": 3}'},
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 4},
                }
            )
        )
        result = provider.complete(())
        self.assertEqual(result.text, "Done")
        self.assertEqual(result.tool_calls, (ToolCall("call-2", "lookup", {"x": 3}),))
        self.assertEqual(result.usage, Usage(9, 4))
        self.assertEqual(result.stop_reason, "tool_calls")

    def test_invalid_tool_arguments_become_empty_dict(self):
        provider = self.make_provider(
            json_client(
                {
                    "choices": [
                        {
                            "message": {
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call-3",
                                        "function": {"name": "broken", "arguments": "{oops"},
                                    }
                                ],
                            },
                            "finish_reason": "stop",
                        }
                    ]
                }
            )
        )
        result = provider.complete(())
        self.assertEqual(result.text, "")
        self.assertEqual(result.tool_calls, (ToolCall("call-3", "broken", {}),))
        self.assertEqual(result.usage, Usage())


@override_settings(LLM_TEMPERATURE=0.4, LLM_MAX_OUTPUT_TOKENS=512)
class OpenRouterProviderTests(SimpleTestCase):
    def make_provider(self, handler):
        return OpenRouterProvider(
            model="scaledown/toolcall:free",
            api_key="openrouter-secret",
            client=as_client(handler),
        )

    def test_default_base_url_and_name(self):
        provider = OpenRouterProvider(model="m", api_key="k")
        try:
            self.assertEqual(provider.name, "openrouter")
            self.assertEqual(provider.base_url, "https://openrouter.ai/api/v1")
        finally:
            provider.close()

    def test_request_url_auth_xtitle_and_model(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={"choices": [], "usage": {}})

        self.make_provider(handler).complete(CONVERSATION, (TOOL,))
        request = seen[0]
        self.assertEqual(str(request.url), "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer openrouter-secret")
        self.assertEqual(request.headers["X-Title"], "Ventus Support")
        body = json.loads(request.content)
        self.assertEqual(body["model"], "scaledown/toolcall:free")
        self.assertEqual(body["max_tokens"], 512)
        self.assertEqual(body["temperature"], 0.4)
        self.assertEqual(len(body["tools"]), 1)
        self.assertEqual(body["tools"][0]["function"]["name"], "get_weather")

    def test_content_null_with_tool_calls_is_tolerated(self):
        provider = self.make_provider(
            json_client(
                {
                    "choices": [
                        {
                            "message": {
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call-or-1",
                                        "type": "function",
                                        "function": {
                                            "name": "get_weather",
                                            "arguments": '{"city": "Pune"}',
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 5},
                }
            )
        )
        result = provider.complete(())
        self.assertEqual(result.text, "")
        self.assertEqual(
            result.tool_calls, (ToolCall("call-or-1", "get_weather", {"city": "Pune"}),)
        )
        self.assertEqual(result.usage, Usage(12, 5))
        self.assertEqual(result.stop_reason, "tool_calls")
        self.assertTrue(result.has_tool_calls)

    @patch("time.sleep")
    def test_429_retry_still_applies(self, sleep):
        seen = []
        queue = [
            httpx.Response(
                429,
                json={"error": {"message": "slow down", "code": 429}},
                headers={"Retry-After": "1s"},
            ),
            httpx.Response(
                200,
                json={"choices": [{"message": {"content": "ok"}}], "usage": {}},
            ),
        ]

        def handler(request):
            seen.append(request)
            return queue.pop(0)

        result = self.make_provider(handler).complete((Message(role=Role.USER, content="Hi"),))
        self.assertEqual(result.text, "ok")
        self.assertEqual(len(seen), 2)
        sleep.assert_called_once_with(1)

    def test_unknown_model_error_is_reported_without_leaking_key(self):
        provider = self.make_provider(
            lambda request: httpx.Response(
                400,
                json={
                    "error": {
                        "message": "No endpoints available for model missing/free",
                        "code": 400,
                    }
                },
            )
        )
        with self.assertRaises(ProviderResponseError) as caught:
            provider.complete(())
        message = str(caught.exception)
        self.assertIn("HTTP 400", message)
        self.assertNotIn("openrouter-secret", message)


@override_settings(LLM_TEMPERATURE=0.4, LLM_MAX_OUTPUT_TOKENS=512)
class GeminiProviderTests(SimpleTestCase):
    def make_provider(self, handler):
        return GeminiProvider(
            model="gemini-test",
            api_key="gemini-secret",
            client=as_client(handler),
        )

    def test_request_url_headers_and_body_shape(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=TEXT_PAYLOAD)

        self.make_provider(handler).complete(CONVERSATION, (TOOL,))
        request = seen[0]
        self.assertEqual(
            str(request.url),
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent",
        )
        self.assertNotIn("key=", str(request.url))
        self.assertNotIn("key", request.url.params)
        self.assertEqual(request.headers["x-goog-api-key"], "gemini-secret")
        self.assertEqual(request.headers["content-type"], "application/json")
        self.assertNotIn("Authorization", request.headers)

        body = json.loads(request.content)
        self.assertEqual(body["systemInstruction"], {"parts": [{"text": "Be brief."}]})
        self.assertEqual(body["generationConfig"], {"temperature": 0.4, "maxOutputTokens": 512})
        self.assertEqual(
            body["tools"],
            [
                {
                    "functionDeclarations": [
                        {
                            "name": "get_weather",
                            "description": "Look up the weather",
                            "parameters": TOOL.parameters,
                        }
                    ]
                }
            ],
        )
        self.assertEqual(
            body["contents"],
            [
                {"role": "user", "parts": [{"text": "Weather?"}]},
                {
                    "role": "model",
                    "parts": [
                        {"text": "Checking"},
                        {"functionCall": {"name": "get_weather", "args": {"city": "Pune"}}},
                    ],
                },
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": "get_weather",
                                "response": {"result": "Sunny, 30C"},
                            }
                        }
                    ],
                },
            ],
        )

    def test_tool_schema_is_sanitized_recursively(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=TEXT_PAYLOAD)

        tool = ToolSpec(
            name="lookup",
            description="Look up a record",
            parameters={
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "title": "Lookup",
                "type": "object",
                "additionalProperties": False,
                "examples": [{"id": "1"}],
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "Record id",
                        "const": "1",
                        "minLength": 1,
                    },
                    "tags": {
                        "type": "array",
                        "items": {"type": "string", "title": "Tag", "additionalProperties": False},
                    },
                },
                "required": ["id"],
            },
        )
        self.make_provider(handler).complete((), (tool,))
        parameters = json.loads(seen[0].content)["tools"][0]["functionDeclarations"][0][
            "parameters"
        ]
        self.assertEqual(
            parameters,
            {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Record id", "minLength": 1},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id"],
            },
        )

    def test_request_error_normalizes_without_url_or_api_key(self):
        def raise_connect_error(request):
            raise httpx.ConnectError(
                "connect failed for "
                "https://generativelanguage.googleapis.com/v1beta?key=gemini-secret"
            )

        provider = self.make_provider(mock_client(raise_connect_error))
        with self.assertRaises(ProviderResponseError) as caught:
            provider.complete((Message(role=Role.USER, content="Hi"),))
        message = str(caught.exception)
        self.assertEqual(message, "gemini request failed: ConnectError")
        self.assertNotIn("gemini-secret", message)
        self.assertNotIn("http", message)

    def test_function_response_falls_back_to_tool_call_id(self):
        seen = []
        messages = [Message(role=Role.TOOL, content="orphan result", tool_call_id="unknown-id")]

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=TEXT_PAYLOAD)

        self.make_provider(handler).complete(messages)
        contents = json.loads(seen[0].content)["contents"]
        self.assertEqual(
            contents[0]["parts"][0]["functionResponse"]["name"],
            "unknown-id",
        )

    def test_consecutive_tool_results_merge_into_one_user_turn(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=TEXT_PAYLOAD)

        messages = [
            Message(role=Role.TOOL, content="Sunny", tool_call_id="tc-1"),
            Message(role=Role.TOOL, content="30C", tool_call_id="tc-2"),
        ]
        self.make_provider(handler).complete(messages)
        contents = json.loads(seen[0].content)["contents"]
        self.assertEqual(
            contents,
            [
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": "tc-1",
                                "response": {"result": "Sunny"},
                            }
                        },
                        {
                            "functionResponse": {
                                "name": "tc-2",
                                "response": {"result": "30C"},
                            }
                        },
                    ],
                }
            ],
        )

    def test_parse_function_calls_text_usage_and_finish_reason(self):
        provider = self.make_provider(
            json_client(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "On it, "},
                                    {"text": "calling tools."},
                                    {"functionCall": {"name": "first", "args": {"a": 1}}},
                                    {"functionCall": {"name": "second", "args": None}},
                                ]
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 15, "candidatesTokenCount": 6},
                }
            )
        )
        result = provider.complete(())
        self.assertEqual(result.text, "On it, calling tools.")
        self.assertEqual(len(result.tool_calls), 2)
        self.assertEqual([call.name for call in result.tool_calls], ["first", "second"])
        self.assertEqual([call.arguments for call in result.tool_calls], [{"a": 1}, {}])
        for call in result.tool_calls:
            self.assertRegex(call.id, r"^call_[0-9a-f]{12}$")
        self.assertNotEqual(result.tool_calls[0].id, result.tool_calls[1].id)
        self.assertEqual(result.usage, Usage(15, 6))
        self.assertEqual(result.stop_reason, "STOP")

    def test_thought_parts_are_skipped_and_thinking_tokens_counted(self):
        provider = self.make_provider(
            json_client(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "Internal plan", "thought": True},
                                    {"text": "Here is the answer."},
                                ]
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 10,
                        "candidatesTokenCount": 5,
                        "thoughtsTokenCount": 20,
                    },
                }
            )
        )
        result = provider.complete(())
        self.assertEqual(result.text, "Here is the answer.")
        self.assertEqual(result.usage, Usage(10, 25))

    def test_thought_signature_is_replayed_on_function_call_parts(self):
        payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "functionCall": {"name": "first", "args": {"a": 1}},
                                "thoughtSignature": "sig-abc",
                            }
                        ]
                    }
                }
            ]
        }
        provider = self.make_provider(lambda request: httpx.Response(200, json=TEXT_PAYLOAD))
        parsed = provider._parse(payload)
        self.assertEqual(parsed.tool_calls[0].signature, "sig-abc")
        replay = provider._convert_messages(
            (Message(role=Role.ASSISTANT, content="", tool_calls=parsed.tool_calls),),
            {},
        )
        self.assertEqual(
            replay[0]["parts"][0],
            {
                "functionCall": {"name": "first", "args": {"a": 1}},
                "thoughtSignature": "sig-abc",
            },
        )

    def test_signature_on_another_part_is_replayed_on_function_call(self):
        provider = self.make_provider(lambda request: httpx.Response(200, json=TEXT_PAYLOAD))
        for carrier in (
            {"text": "Planning", "thought": True, "thoughtSignature": "sig-turn"},
            {"text": "Working", "thoughtSignature": "sig-turn"},
        ):
            with self.subTest(carrier=carrier):
                parts = [carrier, {"functionCall": {"name": "first", "args": {"a": 1}}}]
                parsed = provider._parse({"candidates": [{"content": {"parts": parts}}]})
                self.assertEqual(parsed.tool_calls[0].signature, "sig-turn")
                replay = provider._convert_messages(
                    (
                        Message(
                            role=Role.ASSISTANT,
                            content="",
                            tool_calls=parsed.tool_calls,
                        ),
                    ),
                    {},
                )
                self.assertEqual(
                    replay[0]["parts"][0],
                    {
                        "functionCall": {"name": "first", "args": {"a": 1}},
                        "thoughtSignature": "sig-turn",
                    },
                )

        payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "Planning", "thought": True, "thoughtSignature": "sig-turn"},
                            {"text": "Working."},
                            {"functionCall": {"name": "first", "args": {"a": 1}}},
                        ]
                    }
                }
            ]
        }
        self.assertEqual(provider._parse(payload).text, "Working.")

    def test_empty_text_with_finish_reason_raises_response_error(self):
        for reason in ("MISSING_THOUGHT_SIGNATURE", "MAX_TOKENS"):
            with self.subTest(reason=reason):
                provider = self.make_provider(
                    json_client({"candidates": [{"finishReason": reason}]})
                )
                with self.assertRaises(ProviderResponseError) as caught:
                    provider.complete(())
                self.assertEqual(
                    str(caught.exception), f"gemini returned no text (finishReason={reason})."
                )

    def test_tool_call_ids_are_unique_across_responses(self):
        payload = {
            "candidates": [{"content": {"parts": [{"functionCall": {"name": "first"}}]}}],
        }
        provider = self.make_provider(json_client(payload))

        first = provider.complete(())
        second = provider.complete(())

        self.assertRegex(first.tool_calls[0].id, r"^call_[0-9a-f]{12}$")
        self.assertNotEqual(first.tool_calls[0].id, second.tool_calls[0].id)


class ProviderRetryTests(SimpleTestCase):
    def make_provider(self, responses):
        """Serve canned (status, body) pairs and record every request."""
        seen = []
        queue = list(responses)

        def handler(request):
            seen.append(request)
            status, body = queue.pop(0)
            return httpx.Response(status, json=body)

        provider = GeminiProvider(
            model="gemini-test",
            api_key="gemini-secret",
            client=mock_client(handler),
        )
        return provider, seen

    @staticmethod
    def rate_limited(delay="35s", *, quota=True):
        details = []
        if quota:
            details.append(
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "metadata": {"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"},
                }
            )
        if delay:
            details.append(
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}
            )
        return {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": details}}

    @patch("time.sleep")
    def test_429_then_success_waits_the_hinted_seconds(self, sleep):
        provider, seen = self.make_provider([(429, self.rate_limited()), (200, TEXT_PAYLOAD)])
        result = provider.complete((Message(role=Role.USER, content="Hi"),))

        self.assertEqual(result.text, "ok")
        self.assertEqual(len(seen), 2)
        sleep.assert_called_once_with(35)

    @patch("time.sleep")
    def test_503_twice_then_success_uses_fallback_waits(self, sleep):
        provider, seen = self.make_provider([(503, {}), (503, {}), (200, TEXT_PAYLOAD)])
        result = provider.complete(())

        self.assertEqual(result.text, "ok")
        self.assertEqual(len(seen), 3)
        self.assertEqual(sleep.call_args_list, [mock_call(2), mock_call(4)])

    @patch("time.sleep")
    def test_hint_above_clamp_raises_without_sleeping(self, sleep):
        provider, seen = self.make_provider([(429, self.rate_limited("90s"))])

        with self.assertRaises(ProviderRateLimitError) as caught:
            provider.complete(())
        self.assertEqual(len(seen), 1)
        sleep.assert_not_called()
        self.assertIn("~90s", str(caught.exception))

    @patch("time.sleep")
    def test_non_retryable_400_raises_immediately(self, sleep):
        provider, seen = self.make_provider([(400, {"error": "bad request"})])

        with self.assertRaises(ProviderResponseError) as caught:
            provider.complete(())
        self.assertEqual(len(seen), 1)
        sleep.assert_not_called()
        self.assertIn("HTTP 400", str(caught.exception))

    @patch("time.sleep")
    def test_final_429_message_names_quota_tier_and_retry_hint(self, sleep):
        limited = (429, self.rate_limited())
        provider, seen = self.make_provider([limited, limited, limited])

        with self.assertRaises(ProviderRateLimitError) as caught:
            provider.complete(())
        self.assertEqual(len(seen), 3)
        self.assertEqual(
            str(caught.exception),
            "gemini rate limit reached (HTTP 429; free-tier quota, retry in ~35s).",
        )
        self.assertEqual(sleep.call_args_list, [mock_call(35), mock_call(35)])


class CreateProviderTests(SimpleTestCase):
    def test_creates_correct_class_model_and_custom_base_url(self):
        cases = {
            "anthropic": AnthropicProvider,
            "openai": OpenAIProvider,
            "openrouter": OpenRouterProvider,
            "gemini": GeminiProvider,
        }
        for name, expected_class in cases.items():
            with self.subTest(name=name):
                provider = create_provider(
                    f" {name.upper()} ",
                    model=f"model-{name}",
                    api_key="key",
                    base_url="https://example.test/api",
                    timeout=12,
                )
                self.assertIsInstance(provider, expected_class)
                self.assertEqual(provider.name, name)
                self.assertEqual(provider.model, f"model-{name}")
                self.assertEqual(provider.base_url, "https://example.test/api")
                self.assertEqual(provider.timeout, 12)
                provider.close()

    def test_unknown_provider_lists_supported_names(self):
        with self.assertRaises(ProviderNotConfigured) as caught:
            create_provider("mystery", model="m", api_key="k")
        message = str(caught.exception)
        for name in ("anthropic", "openai", "openrouter", "gemini"):
            with self.subTest(name=name):
                self.assertIn(name, message)
