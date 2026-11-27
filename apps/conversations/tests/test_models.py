"""Model tests for conversations, messages and AI trace records."""

import datetime as dt
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.catalog.models import Order, Product
from apps.conversations.models import AgentEvent, AgentRun, Conversation, Message


class ConversationModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.user = user_model.objects.create_user(username="owner", password="test-password-123")
        cls.other = user_model.objects.create_user(username="other", password="test-password-123")
        cls.product = Product.objects.create(
            sku="CONV-TEST-1",
            name="Conversation Test AC",
            category=Product.Category.APPLIANCE,
            price=Decimal("25000.00"),
        )

    def make_order(self, customer=None):
        return Order.objects.create(
            customer=customer or self.user,
            product=self.product,
            unit_price=self.product.price,
            shipping_address="5 Test Lane, Chennai",
        )

    def make_conversation(self, order=None, customer=None):
        return Conversation.objects.create(
            order=order or self.make_order(), customer=customer or self.user
        )

    def test_clean_rejects_mismatched_customer(self):
        conversation = Conversation(order=self.make_order(), customer=self.other)
        with self.assertRaisesMessage(
            ValidationError, "Conversation customer must match the order customer."
        ):
            conversation.clean()

    def test_clean_accepts_matching_customer(self):
        conversation = Conversation(order=self.make_order(), customer=self.user)
        conversation.clean()

    def test_one_conversation_per_order(self):
        order = self.make_order()
        self.make_conversation(order=order)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_conversation(order=order)

    def test_one_running_run_per_kind(self):
        conversation = self.make_conversation()
        AgentRun.objects.create(conversation=conversation, kind=AgentRun.Kind.SUPPORT)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AgentRun.objects.create(conversation=conversation, kind=AgentRun.Kind.SUPPORT)

    def test_different_run_kinds_can_run_together(self):
        conversation = self.make_conversation()
        support = AgentRun.objects.create(conversation=conversation, kind=AgentRun.Kind.SUPPORT)
        manager = AgentRun.objects.create(conversation=conversation, kind=AgentRun.Kind.MANAGER)
        self.assertEqual(conversation.runs.count(), 2)
        self.assertEqual({support.kind, manager.kind}, {"support", "manager"})

    def test_finished_run_frees_the_running_slot(self):
        conversation = self.make_conversation()
        run = AgentRun.objects.create(conversation=conversation, kind=AgentRun.Kind.SUPPORT)
        run.status = AgentRun.Status.SUCCEEDED
        run.finished_at = timezone.now()
        run.save()

        retry = AgentRun.objects.create(conversation=conversation, kind=AgentRun.Kind.SUPPORT)
        self.assertEqual(retry.status, AgentRun.Status.RUNNING)
        self.assertEqual(conversation.runs.count(), 2)

    def test_duration_ms_none_while_running_and_positive_after_finish(self):
        run = AgentRun.objects.create(
            conversation=self.make_conversation(),
            kind=AgentRun.Kind.RISK,
            started_at=timezone.now() - dt.timedelta(seconds=2),
        )
        self.assertIsNone(run.duration_ms)

        run.finished_at = timezone.now()
        run.save()
        self.assertGreater(run.duration_ms, 0)

    def test_messages_belong_to_a_conversation(self):
        conversation = self.make_conversation()
        message = Message.objects.create(
            conversation=conversation, role=Message.Role.CUSTOMER, content="My AC is broken"
        )
        self.assertEqual(conversation.messages.count(), 1)
        self.assertEqual(message.role, "customer")

    def test_agent_events_ordered_by_id_and_json_payload_round_trip(self):
        conversation = self.make_conversation()
        first = AgentEvent.objects.create(
            conversation=conversation,
            type=AgentEvent.Type.RUN_STARTED,
            payload={"step": 1, "detail": {"model": "demo"}, "tags": ["a", "b"]},
        )
        second = AgentEvent.objects.create(
            conversation=conversation,
            type=AgentEvent.Type.NOTE,
            payload={"step": 2, "ok": True, "empty": None},
        )

        events = list(conversation.events.all())
        self.assertEqual([event.id for event in events], [first.id, second.id])
        first.refresh_from_db()
        self.assertEqual(
            first.payload,
            {"step": 1, "detail": {"model": "demo"}, "tags": ["a", "b"]},
        )
        second.refresh_from_db()
        self.assertEqual(second.payload, {"step": 2, "ok": True, "empty": None})
