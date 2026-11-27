"""Tests for the bounded agent loop, its trace events and error handling."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.agents.loop import AgentBusyError, reap_stale_runs, run_agent
from apps.agents.prompts import task_prompt
from apps.agents.providers import ScriptedProvider
from apps.agents.tests.factories import make_conversation, make_order, make_refund
from apps.agents.types import (
    LLMResponse,
    ProviderNotConfigured,
    ProviderTimeoutError,
    Role,
    ToolCall,
    Usage,
)
from apps.catalog.models import RefundRequest
from apps.conversations.models import AgentEvent, AgentRun
from apps.conversations.models import Message as StoredMessage


def reply(text: str, tokens=(1, 1), calls=()) -> LLMResponse:
    """Build a provider response with optional tool calls and token usage."""
    return LLMResponse(
        text=text,
        tool_calls=tuple(calls),
        usage=Usage(*tokens),
        stop_reason="tool_calls" if calls else "stop",
    )


class LoopTests(TestCase):
    def setUp(self):
        self.order = make_order()
        self.conversation = make_conversation(self.order)

    def event_types(self):
        return list(self.conversation.events.order_by("id").values_list("type", flat=True))

    def test_final_text_succeeds_with_events_and_token_accounting(self):
        provider = ScriptedProvider([reply("Your order is on the way.", (7, 5))])
        result = run_agent(AgentRun.Kind.SUPPORT, self.conversation, provider=provider)

        self.assertEqual(result.text, "Your order is on the way.")
        run = result.run
        run.refresh_from_db()
        self.assertEqual(run.status, AgentRun.Status.SUCCEEDED)
        self.assertEqual(run.provider, "scripted")
        self.assertEqual(run.model, "scripted")
        self.assertEqual(run.input_tokens, 7)
        self.assertEqual(run.output_tokens, 5)
        self.assertIsNotNone(run.finished_at)
        self.assertEqual(
            self.event_types(),
            [
                AgentEvent.Type.RUN_STARTED,
                AgentEvent.Type.STEP,
                AgentEvent.Type.RUN_FINISHED,
            ],
        )
        step = self.conversation.events.get(type=AgentEvent.Type.STEP)
        self.assertEqual(step.payload["step"], 1)
        self.assertEqual(step.payload["tool_calls"], [])
        self.assertEqual(step.payload["input_tokens"], 7)
        self.assertEqual(step.payload["output_tokens"], 5)
        finished = self.conversation.events.get(type=AgentEvent.Type.RUN_FINISHED)
        self.assertEqual(finished.payload["input_tokens"], 7)
        self.assertEqual(finished.payload["output_tokens"], 5)
        self.assertIsInstance(finished.payload["duration_ms"], int)
        self.assertEqual(
            [spec.name for spec in provider.calls[0]["tools"]],
            ["get_order_details", "search_knowledge", "request_refund"],
        )

    def test_support_messages_map_last_twenty_stored_messages(self):
        for index in range(25):
            StoredMessage.objects.create(
                conversation=self.conversation,
                role=(StoredMessage.Role.CUSTOMER if index % 2 == 0 else StoredMessage.Role.AGENT),
                content=f"msg-{index}",
            )
        provider = ScriptedProvider([reply("Understood.")])
        run_agent(AgentRun.Kind.SUPPORT, self.conversation, provider=provider)

        messages = provider.calls[0]["messages"]
        self.assertEqual(len(messages), 21)
        self.assertEqual(messages[0].role, Role.SYSTEM)
        self.assertEqual(
            [message.content for message in messages[1:]], [f"msg-{i}" for i in range(5, 25)]
        )
        self.assertEqual(
            [message.role for message in messages[1:]],
            [Role.USER if i % 2 == 0 else Role.ASSISTANT for i in range(5, 25)],
        )

    def test_adjacent_customer_messages_are_merged_into_one_user_turn(self):
        for content in ("First question.", "Second question."):
            StoredMessage.objects.create(
                conversation=self.conversation,
                role=StoredMessage.Role.CUSTOMER,
                content=content,
            )
        StoredMessage.objects.create(
            conversation=self.conversation,
            role=StoredMessage.Role.AGENT,
            content="An answer.",
        )
        StoredMessage.objects.create(
            conversation=self.conversation,
            role=StoredMessage.Role.CUSTOMER,
            content="Third question.",
        )

        provider = ScriptedProvider([reply("Done.")])
        run_agent(AgentRun.Kind.SUPPORT, self.conversation, provider=provider)

        messages = provider.calls[0]["messages"]
        self.assertEqual(len(messages), 4)
        self.assertEqual(messages[0].role, Role.SYSTEM)
        self.assertEqual(messages[1].role, Role.USER)
        self.assertEqual(messages[1].content, "First question.\n\nSecond question.")
        self.assertEqual(messages[2].role, Role.ASSISTANT)
        self.assertEqual(messages[2].content, "An answer.")
        self.assertEqual(messages[3].role, Role.USER)
        self.assertEqual(messages[3].content, "Third question.")

    def test_manager_and_risk_runs_use_the_default_task_prompt(self):
        refund = make_refund(order=self.order)
        manager_provider = ScriptedProvider([reply("Decision recorded.")])
        run_agent(
            AgentRun.Kind.MANAGER,
            self.conversation,
            refund=refund,
            provider=manager_provider,
        )
        manager_messages = manager_provider.calls[0]["messages"]
        self.assertEqual(len(manager_messages), 2)
        self.assertEqual(manager_messages[1].role, Role.USER)
        self.assertEqual(manager_messages[1].content, task_prompt("manager", refund))
        self.assertIn(f"#{refund.pk}", manager_messages[1].content)

        risk_provider = ScriptedProvider([reply("low: clean history")])
        run_agent(
            AgentRun.Kind.RISK,
            self.conversation,
            refund=refund,
            provider=risk_provider,
        )
        self.assertEqual(
            risk_provider.calls[0]["messages"][1].content,
            task_prompt("risk", refund),
        )

    def test_tool_call_result_is_fed_back_before_the_final_answer(self):
        call = ToolCall("tc-1", "get_order_details", {})
        provider = ScriptedProvider(
            [
                reply("", (7, 2), (call,)),
                reply("Here are your order details.", (3, 4)),
            ]
        )
        result = run_agent(AgentRun.Kind.SUPPORT, self.conversation, provider=provider)

        self.assertEqual(result.text, "Here are your order details.")
        event_types = self.event_types()
        self.assertIn(AgentEvent.Type.TOOL_CALL, event_types)
        self.assertIn(AgentEvent.Type.TOOL_RESULT, event_types)
        tool_result = self.conversation.events.get(type=AgentEvent.Type.TOOL_RESULT)
        self.assertTrue(tool_result.payload["ok"])
        self.assertEqual(tool_result.payload["name"], "get_order_details")
        self.assertIn(self.order.reference, tool_result.payload["content"])

        second_messages = provider.calls[1]["messages"]
        self.assertEqual(second_messages[-2].role, Role.ASSISTANT)
        self.assertEqual(second_messages[-2].tool_calls, (call,))
        self.assertEqual(second_messages[-1].role, Role.TOOL)
        self.assertEqual(second_messages[-1].tool_call_id, "tc-1")
        self.assertIn(self.order.reference, second_messages[-1].content)

    def test_invalid_tool_and_arguments_are_fed_back_and_loop_continues(self):
        calls = (
            ToolCall("bad-1", "does_not_exist", {}),
            ToolCall("bad-2", "search_knowledge", {"query": "a"}),
        )
        provider = ScriptedProvider(
            [reply("", (1, 1), calls), reply("Could not look that up.", (2, 2))]
        )
        result = run_agent(AgentRun.Kind.SUPPORT, self.conversation, provider=provider)

        self.assertEqual(result.run.status, AgentRun.Status.SUCCEEDED)
        results = {
            event.payload["name"]: event
            for event in self.conversation.events.filter(type=AgentEvent.Type.TOOL_RESULT)
        }
        self.assertEqual(set(results), {"does_not_exist", "search_knowledge"})
        for event in results.values():
            self.assertFalse(event.payload["ok"])
            self.assertTrue(event.payload["content"].startswith("Tool error:"))
        self.assertIn("does_not_exist", results["does_not_exist"].payload["content"])
        self.assertIn("query", results["search_knowledge"].payload["content"])

        tool_messages = [
            message for message in provider.calls[1]["messages"] if message.role == Role.TOOL
        ]
        self.assertEqual(len(tool_messages), 2)
        self.assertEqual([message.tool_call_id for message in tool_messages], ["bad-1", "bad-2"])

    def test_step_budget_exhaustion_fails_the_run(self):
        call = ToolCall("tc", "get_order_details", {})
        provider = ScriptedProvider([reply("", (1, 1), (call,)) for _ in range(5)])
        result = run_agent(
            AgentRun.Kind.SUPPORT,
            self.conversation,
            provider=provider,
            max_steps=2,
        )

        self.assertEqual(result.text, "")
        self.assertEqual(len(provider.calls), 2)
        result.run.refresh_from_db()
        self.assertEqual(result.run.status, AgentRun.Status.FAILED)
        self.assertIn("step budget", result.run.error)
        self.assertFalse(
            self.conversation.events.filter(type=AgentEvent.Type.RUN_FINISHED).exists()
        )
        failed = self.conversation.events.get(type=AgentEvent.Type.RUN_FAILED)
        self.assertEqual(failed.payload["error"], result.run.error)

    def test_zero_second_budget_fails_before_calling_the_provider(self):
        provider = ScriptedProvider([])
        result = run_agent(
            AgentRun.Kind.SUPPORT,
            self.conversation,
            provider=provider,
            max_seconds=0,
        )
        self.assertEqual(result.run.status, AgentRun.Status.FAILED)
        self.assertEqual(result.run.error, "Agent run exceeded its time budget.")
        self.assertEqual(len(provider.calls), 0)

    def test_stale_running_runs_are_reaped_before_a_new_run(self):
        stale = AgentRun.objects.create(
            conversation=self.conversation,
            kind=AgentRun.Kind.SUPPORT,
            status=AgentRun.Status.RUNNING,
            started_at=timezone.now()
            - timedelta(
                seconds=settings.LLM_MAX_RUN_SECONDS
                + (settings.LLM_MAX_RETRIES + 1) * settings.LLM_TIMEOUT_SECONDS
                + 60
            ),
        )
        self.assertTrue(
            AgentRun.objects.filter(
                conversation=self.conversation,
                kind=AgentRun.Kind.SUPPORT,
                status=AgentRun.Status.RUNNING,
            ).exists()
        )

        provider = ScriptedProvider([reply("Fresh run answered.")])
        result = run_agent(AgentRun.Kind.SUPPORT, self.conversation, provider=provider)

        stale.refresh_from_db()
        self.assertEqual(stale.status, AgentRun.Status.FAILED)
        self.assertEqual(stale.error, "Run timed out or the worker stopped.")
        self.assertIsNotNone(stale.finished_at)
        self.assertEqual(result.run.status, AgentRun.Status.SUCCEEDED)
        self.assertEqual(result.text, "Fresh run answered.")
        failed = self.conversation.events.get(type=AgentEvent.Type.RUN_FAILED)
        self.assertEqual(failed.run_id, stale.pk)
        self.assertEqual(failed.payload, {"error": stale.error})

    @override_settings(LLM_MAX_RUN_SECONDS=10, LLM_TIMEOUT_SECONDS=5, LLM_MAX_RETRIES=2)
    def test_reaper_allows_retries_for_a_live_run(self):
        cutoff = timezone.now()
        live = AgentRun.objects.create(
            conversation=self.conversation,
            kind=AgentRun.Kind.SUPPORT,
            started_at=cutoff - timedelta(seconds=50),
        )
        stale = AgentRun.objects.create(
            conversation=self.conversation,
            kind=AgentRun.Kind.MANAGER,
            started_at=cutoff - timedelta(seconds=60),
        )

        reap_stale_runs(self.conversation)

        live.refresh_from_db()
        stale.refresh_from_db()
        self.assertEqual(live.status, AgentRun.Status.RUNNING)
        self.assertIsNone(live.finished_at)
        self.assertEqual(stale.status, AgentRun.Status.FAILED)
        self.assertIsNotNone(stale.finished_at)
        self.assertEqual(
            self.conversation.events.filter(type=AgentEvent.Type.RUN_FAILED).count(), 1
        )

    def test_run_settled_by_another_worker_is_not_overwritten(self):
        error = "Run timed out or the worker stopped."

        def settle_and_answer(messages, tools):
            run = self.conversation.runs.get(
                kind=AgentRun.Kind.SUPPORT, status=AgentRun.Status.RUNNING
            )
            AgentRun.objects.filter(pk=run.pk).update(
                status=AgentRun.Status.FAILED,
                error=error,
                finished_at=timezone.now(),
            )
            AgentEvent.objects.create(
                conversation=self.conversation,
                run=run,
                type=AgentEvent.Type.RUN_FAILED,
                payload={"error": error},
            )
            return reply("Success that must be discarded.")

        result = run_agent(
            AgentRun.Kind.SUPPORT,
            self.conversation,
            provider=ScriptedProvider([settle_and_answer]),
        )

        self.assertEqual(result.text, "")
        result.run.refresh_from_db()
        self.assertEqual(result.run.status, AgentRun.Status.FAILED)
        self.assertEqual(result.run.error, error)
        self.assertEqual(result.run.input_tokens, 0)
        self.assertFalse(
            self.conversation.events.filter(type=AgentEvent.Type.RUN_FINISHED).exists()
        )
        failed = self.conversation.events.filter(type=AgentEvent.Type.RUN_FAILED)
        self.assertEqual(failed.count(), 1)
        self.assertEqual(failed.get().payload, {"error": error})

    def test_unexpected_error_does_not_leak_exception_text(self):
        class BrokenProvider:
            name = "broken"
            model = "broken-model"

            def complete(self, messages, tools=()):
                raise RuntimeError("secret-value-must-not-leak")

        with patch("apps.agents.loop.logger.exception") as log_exception:
            result = run_agent(
                AgentRun.Kind.SUPPORT,
                self.conversation,
                provider=BrokenProvider(),
            )

        self.assertEqual(result.run.status, AgentRun.Status.FAILED)
        self.assertEqual(result.run.error, "Unexpected agent error: RuntimeError")
        failed = self.conversation.events.get(type=AgentEvent.Type.RUN_FAILED)
        self.assertEqual(failed.payload, {"error": "Unexpected agent error: RuntimeError"})
        self.assertNotIn(
            "secret-value", str(list(self.conversation.events.values_list("payload", flat=True)))
        )
        log_exception.assert_called_once()

    def test_provider_error_marks_the_run_failed(self):
        def boom(messages, tools):
            raise ProviderTimeoutError("provider timed out")

        provider = ScriptedProvider([boom])
        result = run_agent(AgentRun.Kind.SUPPORT, self.conversation, provider=provider)

        self.assertEqual(result.text, "")
        result.run.refresh_from_db()
        self.assertEqual(result.run.status, AgentRun.Status.FAILED)
        self.assertEqual(result.run.error, "provider timed out")
        failed = self.conversation.events.get(type=AgentEvent.Type.RUN_FAILED)
        self.assertEqual(failed.payload["error"], "provider timed out")

    def test_manager_assesses_risk_then_records_one_approved_decision(self):
        refund = make_refund(order=self.order)
        assess_call = ToolCall("tc-1", "assess_risk", {})
        decision_call = ToolCall(
            "tc-2",
            "record_decision",
            {
                "decision": "approved",
                "note": "Low risk and inside the appliance window.",
            },
        )
        risk_text = "low: one order, no prior refunds."
        provider = ScriptedProvider(
            [
                reply("", (1, 0), (assess_call,)),
                reply(risk_text, (2, 1)),
                reply("", (1, 0), (decision_call,)),
                reply("Approved. A manager recorded the decision.", (3, 2)),
            ]
        )

        result = run_agent(
            AgentRun.Kind.MANAGER,
            self.conversation,
            refund=refund,
            provider=provider,
        )

        self.assertEqual(result.text, "Approved. A manager recorded the decision.")
        self.assertEqual(result.run.status, AgentRun.Status.SUCCEEDED)
        self.assertEqual(len(provider.calls), 4)
        self.assertEqual(provider.calls[1]["messages"][1].content, task_prompt("risk", refund))
        risk_run = self.conversation.runs.get(kind=AgentRun.Kind.RISK)
        self.assertEqual(risk_run.status, AgentRun.Status.SUCCEEDED)
        results = {
            event.payload["name"]: event
            for event in self.conversation.events.filter(type=AgentEvent.Type.TOOL_RESULT)
        }
        self.assertTrue(results["assess_risk"].payload["ok"])
        self.assertEqual(results["assess_risk"].payload["content"], risk_text)
        self.assertTrue(results["record_decision"].payload["ok"])
        refund.refresh_from_db()
        self.assertEqual(refund.status, RefundRequest.Status.APPROVED)
        self.assertEqual(refund.decision_note, decision_call.arguments["note"])

    def test_empty_final_text_fails_the_run(self):
        result = run_agent(
            AgentRun.Kind.SUPPORT,
            self.conversation,
            provider=ScriptedProvider([reply("")]),
        )
        self.assertEqual(result.text, "")
        result.run.refresh_from_db()
        self.assertEqual(result.run.status, AgentRun.Status.FAILED)
        self.assertEqual(result.run.error, "Model returned no text.")

    def test_busy_run_and_provider_lifecycle(self):
        AgentRun.objects.create(conversation=self.conversation, kind=AgentRun.Kind.SUPPORT)
        with self.assertRaises(AgentBusyError):
            run_agent(
                AgentRun.Kind.SUPPORT,
                self.conversation,
                provider=ScriptedProvider([]),
            )
        self.assertEqual(self.conversation.runs.count(), 1)
        blocker = self.conversation.runs.get()
        blocker.status = AgentRun.Status.SUCCEEDED
        blocker.finished_at = timezone.now()
        blocker.save()

        class SpyProvider:
            name = "spy"
            model = "spy-model"

            def __init__(self):
                self.closed = False

            def complete(self, messages, tools=()):
                return reply("ok")

            def close(self):
                self.closed = True

        spy = SpyProvider()
        with patch("apps.agents.loop.get_provider", return_value=spy):
            run_agent(AgentRun.Kind.SUPPORT, self.conversation)
        self.assertTrue(spy.closed)

        supplied = SpyProvider()
        run_agent(AgentRun.Kind.SUPPORT, self.conversation, provider=supplied)
        self.assertFalse(supplied.closed)

        with override_settings(
            LLM_PROVIDER="auto",
            GEMINI_API_KEY="",
            GOOGLE_API_KEY="",
            OPENAI_API_KEY="",
            OPENROUTER_API_KEY="",
            ANTHROPIC_API_KEY="",
        ):
            with self.assertRaises(ProviderNotConfigured):
                run_agent(AgentRun.Kind.RISK, self.conversation)
        self.assertFalse(self.conversation.runs.filter(kind=AgentRun.Kind.RISK).exists())
