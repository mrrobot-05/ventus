"""View tests for the customer order workspace."""

from __future__ import annotations

import json
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.agents.tests.factories import make_order, make_product, make_refund
from apps.catalog.models import Order, RefundRequest
from apps.conversations.models import Conversation


class OrderViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.owner = user_model.objects.create_user(username="order-owner", password="test-pass-123")
        cls.other = user_model.objects.create_user(
            username="order-other", password="test-pass-123", first_name="Other", last_name="Buyer"
        )
        cls.staff = user_model.objects.create_user(
            username="order-staff", password="test-pass-123", is_staff=True
        )
        cls.product = make_product(sku="VIEW-AC-1", name="Test Split AC")
        cls.owner_order = make_order(customer=cls.owner, product=cls.product, reference="VN-VIEW-1")
        cls.other_order = make_order(
            customer=cls.other,
            product=cls.product,
            reference="VN-VIEW-2",
            status=Order.Status.DISPATCHED,
            delivered_at=None,
        )
        cls.list_url = reverse("order_list")
        cls.owner_detail_url = reverse(
            "order_detail", kwargs={"reference": cls.owner_order.reference}
        )

    def test_anonymous_list_redirects_to_login(self):
        response = self.client.get(self.list_url)
        self.assertRedirects(
            response,
            reverse("login") + "?next=" + quote(self.list_url),
            fetch_redirect_response=False,
        )

    def test_anonymous_detail_redirects_to_login(self):
        response = self.client.get(self.owner_detail_url)
        self.assertRedirects(
            response,
            reverse("login") + "?next=" + quote(self.owner_detail_url),
            fetch_redirect_response=False,
        )

    def test_customer_list_shows_only_their_orders(self):
        self.client.force_login(self.owner)

        response = self.client.get(self.list_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "catalog/order_list.html")
        self.assertEqual(list(response.context["orders"]), [self.owner_order])
        self.assertContains(response, self.owner_order.reference)
        self.assertNotContains(response, self.other_order.reference)

    def test_staff_list_shows_all_orders_and_customers(self):
        self.client.force_login(self.staff)

        response = self.client.get(self.list_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {order.reference for order in response.context["orders"]},
            {self.owner_order.reference, self.other_order.reference},
        )
        self.assertContains(response, "Other Buyer")

    def test_status_filter_restricts_orders(self):
        self.client.force_login(self.staff)

        response = self.client.get(self.list_url, {"status": Order.Status.DISPATCHED})

        self.assertEqual(list(response.context["orders"]), [self.other_order])
        self.assertEqual(response.context["status_filter"], Order.Status.DISPATCHED)
        self.assertContains(response, self.other_order.reference)
        self.assertNotContains(response, self.owner_order.reference)

        response = self.client.get(self.list_url, {"status": "not-a-status"})
        self.assertEqual(response.context["status_filter"], "")
        self.assertEqual(
            {order.reference for order in response.context["orders"]},
            {self.owner_order.reference, self.other_order.reference},
        )

    def test_owner_can_view_order_detail(self):
        self.client.force_login(self.owner)

        response = self.client.get(self.owner_detail_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "catalog/order_detail.html")
        self.assertEqual(response.context["order"].pk, self.owner_order.pk)
        self.assertEqual(list(response.context["refunds"]), [])
        self.assertIsNone(response.context["conversation"])
        self.assertTrue(response.context["eligibility"].eligible)
        self.assertContains(response, self.owner_order.reference)
        self.assertContains(response, "Open support chat")
        self.assertContains(response, self.list_url)
        self.assertContains(
            response,
            reverse("conversation", kwargs={"reference": self.owner_order.reference}),
        )

    def test_other_customer_gets_404_for_order_detail(self):
        self.client.force_login(self.other)

        response = self.client.get(self.owner_detail_url)

        self.assertEqual(response.status_code, 404)

    def test_staff_can_view_any_order_detail(self):
        self.client.force_login(self.staff)

        response = self.client.get(self.owner_detail_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["order"].pk, self.owner_order.pk)
        self.assertContains(response, "order-owner")

    def test_detail_renders_eligibility_reasons_and_window(self):
        self.client.force_login(self.owner)

        response = self.client.get(self.owner_detail_url)

        self.assertContains(response, "30-day appliance")
        self.assertContains(response, "Refund window: 30 days")
        self.assertContains(response, "Days since delivery: 0")

        dispatched_url = reverse("order_detail", kwargs={"reference": self.other_order.reference})
        self.client.force_login(self.other)
        response = self.client.get(dispatched_url)
        self.assertContains(response, "Not eligible for a refund")
        self.assertContains(response, "Order has not been delivered.")

    def test_refund_requests_and_decision_notes_are_rendered(self):
        refund = make_refund(
            order=self.owner_order,
            status=RefundRequest.Status.APPROVED,
            reason="Compressor failed after delivery",
            decision_note="Inspection confirmed the fault",
            decided_by=self.staff,
        )
        self.client.force_login(self.owner)

        detail = self.client.get(self.owner_detail_url)
        listing = self.client.get(self.list_url)

        self.assertEqual(list(detail.context["refunds"]), [refund])
        self.assertContains(detail, "Compressor failed after delivery")
        self.assertContains(detail, "Inspection confirmed the fault")
        self.assertContains(detail, "Approved")
        self.assertContains(listing, "Approved")

    @patch("apps.conversations.views.start_support_turn_async")
    def test_chat_urls_lazily_create_one_conversation(self, start_async):
        chat_detail_url = reverse("conversation", kwargs={"reference": self.owner_order.reference})
        chat_events_url = reverse(
            "conversation_events", kwargs={"reference": self.owner_order.reference}
        )
        chat_messages_url = reverse(
            "conversation_message", kwargs={"reference": self.owner_order.reference}
        )
        self.client.force_login(self.owner)

        self.assertEqual(self.client.get(self.owner_detail_url).status_code, 200)
        self.assertFalse(Conversation.objects.exists())

        self.assertEqual(self.client.get(chat_detail_url).status_code, 200)
        conversation = Conversation.objects.get()
        self.assertEqual(conversation.order, self.owner_order)
        self.assertEqual(conversation.customer, self.owner)

        self.assertEqual(self.client.get(chat_events_url).status_code, 200)
        response = self.client.post(
            chat_messages_url,
            data=json.dumps({"message": "Can you help with my AC?"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(Conversation.objects.count(), 1)
        start_async.assert_called_once_with(conversation.pk)

    def test_staff_chat_creates_conversation_for_order_customer(self):
        chat_detail_url = reverse("conversation", kwargs={"reference": self.owner_order.reference})
        self.client.force_login(self.staff)

        response = self.client.get(chat_detail_url)

        self.assertEqual(response.status_code, 200)
        conversation = Conversation.objects.get()
        self.assertEqual(conversation.customer, self.owner_order.customer)
