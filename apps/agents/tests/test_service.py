"""Tests for the chat-to-agent application service."""

from __future__ import annotations

from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.agents.loop import AgentBusyError
from apps.agents.prompts import task_prompt
from apps.agents.providers import ScriptedProvider
from apps.agents.service import (
    handle_customer_message,
    maybe_review_refund,
    pending_refund_for,
    run_support_turn,
    run_support_turn_safe,
)
from apps.agents.tests.factories import make_conversation, make_order, make_refund
from apps.agents.types import LLMResponse, ProviderNotConfigured, ToolCall, Usage
from apps.catalog.models import RefundRequest
from apps.conversations.models import AgentEvent, AgentRun
from apps.conversations.models import Message as StoredMessage


def reply(text: str, calls=()) -> LLMResponse:
    """Build a provider response with optional tool calls."""
    return LLMResponse(
        text=text,
        tool_calls=tuple(calls),
        usage=Usage(1, 1),
        stop_reason="tool_calls" if calls else "stop",
    )


class CustomerMessageTests(TestCase):
    def setUp(self):
        self.conversation = make_conversation()

    def test_message_is_trimmed_stored_and_updates_activity(self):
        previous = self.conversation.last_activity_at
        message = handle_customer_message(self.conversation, "  My AC stopped working.  ")

        self.assertEqual(message.content, "My AC stopped working.")
        self.assertEqual(message.role, StoredMessage.Role.CUSTOMER)
        self.assertEqual(self.conversation.messages.get(), message)
        self.conversation.refresh_from_db()
        self.assertGreaterEqual(self.conversation.last_activity_at, previous)

    def test_invalid_lengths_are_rejected_without_creating_messages(self):
        for text in ("", "   \n\t", None, "x" * 2001):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    handle_customer_message(self.conversation, text)
        self.assertFalse(self.conversation.messages.exists())


class RefundServiceTests(TestCase):
    def setUp(self):
        self.order = make_order()
        self.conversation = make_conversation(self.order)

    def test_pending_refund_for_returns_newest_pending_request(self):
        self.assertIsNone(pending_refund_for(self.conversation))
        decided = make_refund(order=self.order, status=RefundRequest.Status.APPROVED)
        pending = make_refund(order=self.order, reason="The appliance is making a loud noise.")
        self.assertEqual(pending_refund_for(self.conversation), pending)
        self.assertNotEqual(pending_refund_for(self.conversation), decided)

    def test_maybe_review_refund_skips_without_pending_or_with_running_manager(self):
        self.assertIsNone(maybe_review_refund(self.conversation, provider=ScriptedProvider([])))

        make_refund(order=self.order)
        AgentRun.objects.create(conversation=self.conversation, kind=AgentRun.Kind.MANAGER)
        self.assertIsNone(maybe_review_refund(self.conversation, provider=ScriptedProvider([])))
        self.assertEqual(
            self.conversation.runs.filter(kind=AgentRun.Kind.MANAGER).count(),
            1,
        )

    def test_maybe_review_refund_returns_none_when_manager_run_is_busy(self):
        make_refund(order=self.order)
        with patch(
            "apps.agents.service.run_agent", side_effect=AgentBusyError("busy")
        ) as run_agent:
            result = maybe_review_refund(self.conversation, provider=ScriptedProvider([]))
        self.assertIsNone(result)
        run_agent.assert_called_once()


class SupportTurnTests(TestCase):
    def setUp(self):
        self.order = make_order()
        self.conversation = make_conversation(self.order)

    def test_final_answer_is_saved_as_a_message_and_trace_event(self):
        provider = ScriptedProvider([reply("Your order is on its way.")])

        result = run_support_turn(self.conversation, provider=provider)

        self.assertEqual(result.text, "Your order is on its way.")
        self.assertEqual(result.run.status, AgentRun.Status.SUCCEEDED)
        agent_message = self.conversation.messages.get(role=StoredMessage.Role.AGENT)
        self.assertEqual(agent_message.content, result.text)
        event = self.conversation.events.get(type=AgentEvent.Type.MESSAGE)
        self.assertEqual(event.run_id, result.run.pk)
        self.assertEqual(
            event.payload,
            {"role": "agent", "content": result.text, "message_id": agent_message.pk},
        )
        self.assertFalse(self.conversation.runs.filter(kind=AgentRun.Kind.MANAGER).exists())

    def test_reaped_run_does_not_get_a_saved_success_answer(self):
        def settle_and_answer(messages, tools):
            run = self.conversation.runs.get(kind=AgentRun.Kind.SUPPORT)
            AgentRun.objects.filter(pk=run.pk).update(
                status=AgentRun.Status.FAILED,
                error="Run timed out or the worker stopped.",
            )
            return reply("Success that must be discarded.")

        result = run_support_turn(self.conversation, provider=ScriptedProvider([settle_and_answer]))

        self.assertEqual(result.run.status, AgentRun.Status.FAILED)
        self.assertFalse(self.conversation.messages.exists())
        self.assertFalse(self.conversation.events.filter(type=AgentEvent.Type.MESSAGE).exists())

    def test_direct_turn_does_not_emit_turn_complete(self):
        result = run_support_turn(
            self.conversation, provider=ScriptedProvider([reply("Hello there.")])
        )

        self.assertEqual(result.run.status, AgentRun.Status.SUCCEEDED)
        self.assertFalse(self.conversation.events.filter(type=AgentEvent.Type.NOTE).exists())

    @override_settings(
        LLM_PROVIDER="gemini",
        GEMINI_API_KEY="",
        GOOGLE_API_KEY="",
        OPENAI_API_KEY="",
        ANTHROPIC_API_KEY="",
    )
    def test_direct_turn_without_provider_does_not_emit_marker(self):
        with self.assertRaises(ProviderNotConfigured):
            run_support_turn(self.conversation)

        self.assertFalse(self.conversation.events.exists())
        self.assertFalse(self.conversation.runs.exists())

    def test_refund_request_is_reviewed_and_approved_by_the_manager(self):
        request_call = ToolCall(
            "tc-1", "request_refund", {"reason": "The unit stopped working after delivery."}
        )
        details_call = ToolCall("tc-2", "get_refund_details", {})
        decision_call = ToolCall(
            "tc-3",
            "record_decision",
            {"decision": "approved", "note": "Inside the appliance refund window."},
        )
        provider = ScriptedProvider(
            [
                reply("", (request_call,)),
                reply("A manager will review your refund request."),
                reply("", (details_call,)),
                reply("", (decision_call,)),
                reply("The refund was approved after review."),
            ]
        )

        result = run_support_turn(self.conversation, provider=provider)

        self.assertEqual(result.run.status, AgentRun.Status.SUCCEEDED)
        self.assertEqual(len(provider.calls), 5)
        refund = RefundRequest.objects.get(order=self.order)
        self.assertEqual(refund.status, RefundRequest.Status.APPROVED)
        self.assertEqual(refund.decision_note, decision_call.arguments["note"])
        runs = {run.kind: run for run in self.conversation.runs.all()}
        self.assertEqual(set(runs), {AgentRun.Kind.SUPPORT, AgentRun.Kind.MANAGER})
        for run in runs.values():
            self.assertEqual(run.status, AgentRun.Status.SUCCEEDED)
        self.assertEqual(
            provider.calls[2]["messages"][1].content,
            task_prompt("manager", refund),
        )


@override_settings(
    LLM_PROVIDER="gemini",
    GEMINI_API_KEY="",
    GOOGLE_API_KEY="",
    OPENAI_API_KEY="",
    ANTHROPIC_API_KEY="",
)
class SafeTurnTests(TestCase):
    def test_successful_safe_turn_ends_with_exactly_one_turn_complete(self):
        conversation = make_conversation()
        provider = ScriptedProvider([reply("Your order is on its way.")])

        with patch("apps.agents.service.get_provider", return_value=provider):
            run_support_turn_safe(conversation.pk)

        events = list(conversation.events.order_by("id"))
        markers = [
            event
            for event in events
            if event.type == AgentEvent.Type.NOTE and event.payload.get("kind") == "turn_complete"
        ]
        self.assertEqual(len(markers), 1)
        self.assertIsNone(markers[0].run_id)
        self.assertEqual(events[-1].pk, markers[0].pk)

    def test_missing_provider_creates_run_failed_event_with_helpful_error(self):
        conversation = make_conversation()

        run_support_turn_safe(conversation.pk)

        events = list(conversation.events.order_by("id"))
        failed = [event for event in events if event.type == AgentEvent.Type.RUN_FAILED]
        self.assertEqual(len(failed), 1)
        self.assertIsNone(failed[0].run_id)
        self.assertIn("GEMINI_API_KEY", failed[0].payload["error"])
        markers = [
            event
            for event in events
            if event.type == AgentEvent.Type.NOTE and event.payload.get("kind") == "turn_complete"
        ]
        self.assertEqual(len(markers), 1)
        self.assertEqual(
            [event.type for event in events],
            [AgentEvent.Type.RUN_FAILED, AgentEvent.Type.NOTE],
        )
        self.assertFalse(conversation.runs.exists())

    def test_unexpected_failure_hides_exception_text(self):
        conversation = make_conversation()
        secret = "a-secret-that-must-not-leak"
        with patch("apps.agents.service.run_support_turn", side_effect=RuntimeError(secret)):
            run_support_turn_safe(conversation.pk)

        failed = conversation.events.get(type=AgentEvent.Type.RUN_FAILED)
        self.assertNotIn(secret, failed.payload["error"])
        self.assertEqual(failed.payload["error"], "Unexpected support turn error: RuntimeError")
        self.assertEqual(
            list(conversation.events.order_by("id").values_list("type", flat=True)),
            [AgentEvent.Type.RUN_FAILED, AgentEvent.Type.NOTE],
        )
