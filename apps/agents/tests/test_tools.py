"""Tests for tool schemas, validation, dispatch and scoped handlers."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.agents.tests.factories import (
    make_conversation,
    make_order,
    make_product,
    make_refund,
    make_user,
)
from apps.agents.tools import (
    AgentContext,
    Tool,
    ToolValidationError,
    execute_tool,
    tool_specs,
    tools_for,
    validate_arguments,
)
from apps.catalog.models import Product, RefundRequest
from apps.conversations.models import AgentEvent, AgentRun
from apps.knowledge.services import SearchHit


def find_tool(kind: str, name: str) -> Tool:
    """Return one tool from a scoped tool set."""
    return next(tool for tool in tools_for(kind) if tool.name == name)


class ValidationTests(SimpleTestCase):
    def test_missing_required_field_names_tool_and_field(self):
        with self.assertRaises(ToolValidationError) as caught:
            validate_arguments(find_tool("support", "search_knowledge"), {})
        message = str(caught.exception)
        self.assertIn("search_knowledge", message)
        self.assertIn("query", message)
        self.assertIn("required", message)

    def test_non_dict_and_unknown_fields_are_rejected(self):
        tool = find_tool("support", "search_knowledge")
        with self.assertRaisesMessage(ToolValidationError, "arguments must be an object"):
            validate_arguments(tool, ["refund window"])
        with self.assertRaises(ToolValidationError) as caught:
            validate_arguments(tool, {"query": "refund window", "extra": 1})
        self.assertIn("search_knowledge", str(caught.exception))
        self.assertIn("extra", str(caught.exception))

    def test_wrong_types_for_every_json_type_are_rejected(self):
        tool = Tool(
            name="mixed",
            description="",
            parameters={
                "type": "object",
                "properties": {
                    "s": {"type": "string"},
                    "i": {"type": "integer"},
                    "n": {"type": "number"},
                    "b": {"type": "boolean"},
                    "o": {"type": "object"},
                    "a": {"type": "array"},
                },
            },
            handler=lambda ctx, args: "",
        )
        for field, value in (
            ("s", 1),
            ("i", 3.5),
            ("i", True),
            ("n", "3"),
            ("b", 1),
            ("o", []),
            ("a", {}),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises(ToolValidationError) as caught:
                    validate_arguments(tool, {field: value})
                self.assertIn(field, str(caught.exception))
        validate_arguments(tool, {"s": "ok", "i": 3, "n": 2.5, "b": True, "o": {}, "a": []})

    def test_enum_bounds_and_lengths_are_enforced(self):
        decision = find_tool("manager", "record_decision")
        with self.assertRaises(ToolValidationError) as caught:
            validate_arguments(decision, {"decision": "maybe", "note": "reason"})
        self.assertIn("decision", str(caught.exception))
        with self.assertRaises(ToolValidationError) as caught:
            validate_arguments(decision, {"decision": "approved", "note": "bad"})
        self.assertIn("note", str(caught.exception))
        self.assertIn("at least 5", str(caught.exception))
        validate_arguments(decision, {"decision": "denied", "note": "Clear reasons."})

        search = find_tool("support", "search_knowledge")
        with self.assertRaises(ToolValidationError) as caught:
            validate_arguments(search, {"query": "a"})
        self.assertIn("query", str(caught.exception))
        with self.assertRaises(ToolValidationError) as caught:
            validate_arguments(search, {"query": "ab", "limit": 6})
        self.assertIn("limit", str(caught.exception))
        validate_arguments(search, {"query": "ab", "limit": 5})


class ToolHandlerTests(TestCase):
    def setUp(self):
        self.order = make_order()
        self.conversation = make_conversation(self.order)
        self.run = AgentRun.objects.create(
            conversation=self.conversation, kind=AgentRun.Kind.SUPPORT
        )
        self.ctx = AgentContext(conversation=self.conversation, run=self.run, order=self.order)

    def manager_context(self, refund):
        run = AgentRun.objects.create(conversation=self.conversation, kind=AgentRun.Kind.MANAGER)
        return AgentContext(
            conversation=self.conversation,
            run=run,
            order=refund.order,
            refund=refund,
        )

    def test_order_details_include_order_fields_and_eligibility(self):
        outcome = execute_tool(tools_for("support"), "get_order_details", {}, self.ctx)
        self.assertTrue(outcome.ok)
        for expected in (
            self.order.reference,
            "appliance",
            "1000.00",
            "delivered",
            "Bluedart",
            "TRACK-123",
            "Refund requests: none.",
            "Eligibility: eligible",
            "30 days",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, outcome.content)

    def test_order_details_explain_outside_window_and_pending_refund(self):
        accessory = make_product(
            category=Product.Category.ACCESSORY,
            name="Test Cable",
            price=Decimal("50.00"),
        )
        old_order = make_order(product=accessory, delivered_at=timezone.now() - timedelta(days=10))
        old_conversation = make_conversation(old_order)
        old_ctx = AgentContext(
            conversation=old_conversation,
            run=AgentRun.objects.create(conversation=old_conversation, kind=AgentRun.Kind.SUPPORT),
            order=old_order,
        )
        outcome = execute_tool(tools_for("support"), "get_order_details", {}, old_ctx)
        self.assertIn("Eligibility: not eligible", outcome.content)
        self.assertIn("Outside the 7-day accessory refund window.", outcome.content)

        pending_order = make_order()
        make_refund(order=pending_order)
        pending_conversation = make_conversation(pending_order)
        pending_ctx = AgentContext(
            conversation=pending_conversation,
            run=AgentRun.objects.create(
                conversation=pending_conversation, kind=AgentRun.Kind.SUPPORT
            ),
            order=pending_order,
        )
        result = execute_tool(tools_for("support"), "get_order_details", {}, pending_ctx)
        self.assertIn("pending", result.content)
        self.assertIn("A refund request is already pending.", result.content)

    def test_search_knowledge_calls_search_then_formats_hits(self):
        hit = SearchHit(
            chunk_id=1,
            title="Refund policy",
            heading="Refund window",
            snippet="Appliances have 30 days.",
            rank=1.0,
        )
        with patch("apps.agents.tools.search", return_value=[hit]) as mocked:
            outcome = execute_tool(
                tools_for("support"),
                "search_knowledge",
                {"query": "refund window"},
                self.ctx,
            )
        mocked.assert_called_once_with("refund window", 3)
        self.assertTrue(outcome.ok)
        self.assertIn("[1] Refund policy — Refund window", outcome.content)
        self.assertIn("Appliances have 30 days.", outcome.content)

    def test_request_refund_creates_pending_agent_sourced_request(self):
        outcome = execute_tool(
            tools_for("support"),
            "request_refund",
            {"reason": "The compressor failed after two days."},
            self.ctx,
        )
        self.assertTrue(outcome.ok)
        refund = RefundRequest.objects.get(order=self.order)
        self.assertEqual(refund.status, RefundRequest.Status.PENDING)
        self.assertEqual(refund.source, RefundRequest.Source.AGENT)
        self.assertEqual(self.ctx.refund, refund)
        self.assertIn("pending", outcome.content)
        self.assertIn("manager", outcome.content.lower())
        self.assertIn("not guaranteed", outcome.content)

    def test_ineligible_request_refund_becomes_execution_error(self):
        order = make_order(delivered_at=timezone.now() - timedelta(days=40))
        conversation = make_conversation(order)
        ctx = AgentContext(
            conversation=conversation,
            run=AgentRun.objects.create(conversation=conversation, kind=AgentRun.Kind.SUPPORT),
            order=order,
        )
        outcome = execute_tool(
            tools_for("support"),
            "request_refund",
            {"reason": "I changed my mind about the appliance."},
            ctx,
        )
        self.assertFalse(outcome.ok)
        self.assertTrue(outcome.content.startswith("Tool error:"))
        self.assertIn("Outside the 30-day appliance refund window.", outcome.content)
        self.assertFalse(RefundRequest.objects.filter(order=order).exists())

    def test_refund_details_and_customer_history_counts(self):
        customer = make_user()
        product = make_product()
        first = make_order(customer=customer, product=product)
        second = make_order(customer=customer, product=product)
        refund = make_refund(order=first)
        make_refund(order=second, status=RefundRequest.Status.APPROVED)
        make_refund(order=second, status=RefundRequest.Status.DENIED)
        ctx = self.manager_context(refund)

        details = execute_tool(tools_for("manager"), "get_refund_details", {}, ctx)
        self.assertTrue(details.ok)
        self.assertIn(f"Refund #{refund.pk}: status pending", details.content)
        self.assertIn(refund.reason, details.content)
        self.assertIn(first.reference, details.content)
        self.assertIn("1 pending, 1 approved, 1 denied (3 total)", details.content)

        history = execute_tool(tools_for("risk"), "get_customer_history", {}, ctx)
        self.assertTrue(history.ok)
        self.assertIn("Orders: 2", history.content)
        self.assertIn("Total spend: 2000.00", history.content)
        self.assertIn("1 pending, 1 approved, 1 denied (3 total)", history.content)
        self.assertIn("Latest refunds:", history.content)
        self.assertEqual(history.content.count(first.reference), 1)

    def test_record_decision_emits_a_manager_decision_event(self):
        refund = make_refund(order=self.order)
        ctx = self.manager_context(refund)
        args = {"decision": "approved", "note": "Within the appliance window and low risk."}

        outcome = execute_tool(tools_for("manager"), "record_decision", args, ctx)

        self.assertTrue(outcome.ok)
        event = self.conversation.events.get(type=AgentEvent.Type.DECISION)
        self.assertEqual(event.run_id, ctx.run.pk)
        self.assertEqual(
            event.payload,
            {
                "refund_id": refund.pk,
                "decision": "approved",
                "note": args["note"],
                "source": "manager",
            },
        )

    def test_record_decision_updates_refund_and_rejects_a_second_decision(self):
        refund = make_refund(order=self.order)
        ctx = self.manager_context(refund)
        args = {"decision": "approved", "note": "Within the appliance window and low risk."}

        first = execute_tool(tools_for("manager"), "record_decision", args, ctx)
        self.assertTrue(first.ok)
        self.assertTrue(ctx.decision_recorded)
        refund.refresh_from_db()
        self.assertEqual(refund.status, RefundRequest.Status.APPROVED)
        self.assertIsNotNone(refund.decided_at)
        self.assertEqual(refund.decision_note, args["note"])

        second = execute_tool(tools_for("manager"), "record_decision", args, ctx)
        self.assertFalse(second.ok)
        self.assertIn("Only pending refund requests can be decided.", second.content)

    def test_unknown_tool_and_tool_specs(self):
        outcome = execute_tool(tools_for("support"), "nope", {}, self.ctx)
        self.assertFalse(outcome.ok)
        self.assertTrue(outcome.content.startswith("Tool error:"))
        self.assertIn("nope", outcome.content)
        self.assertEqual(
            [spec.name for spec in tool_specs(tools_for("support"))],
            ["get_order_details", "search_knowledge", "request_refund"],
        )
